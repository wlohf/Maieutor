import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from 'react'
import { BookmarkPlus, Check, Code2, Copy, Download, Eye, GripVertical, Loader2, Maximize2, Minimize2, NotebookPen, Pencil, RotateCcw, Save, ZoomIn, ZoomOut } from 'lucide-react'
import DOMPurify from 'dompurify'
import { tr } from '../i18n'
import { clearChatBlockDragState, requestInsertBlockToNotes, writeChatBlockDragData, type ChatDraggableBlock } from '../lib/chatBlockDrag'
import { appendToQuickNote } from '../app/shell/RightUtilityRail'
import { navigateApp } from '../app/appNavigation'
import { createNote } from '../services/noteApi'
import { adoptServerNote } from '../sync/adoptServerNote'
import { toast } from './toast'
import {
  MindmapCanvas,
  buildMindmapSvgString,
  isMindmapSource,
  looksLikeAsciiTree,
  normalizeAsciiTreeToMindmap,
  parseMermaidMindmapWithMeta,
  type MindmapLayoutMode,
  type MindmapNode,
  type MindmapRelation,
} from './MindmapCanvas'
import { serializeMindmapToMermaid } from './mindmapTree'
import s from './richVisual.module.css'

export type VisualKind = 'mermaid' | 'html'

const MERMAID_LANGS = new Set(['mermaid', 'mindmap', 'mmd'])
const ALWAYS_PREVIEW_HTML_LANGS = new Set(['visual-html', 'html-preview', 'svg'])
const OPTIONAL_HTML_LANGS = new Set(['html', 'htm'])

export function extractCodeLanguage(node: ReactNode): string {
  if (node && typeof node === 'object' && 'props' in node) {
    const props = (node as { props?: { className?: string; children?: ReactNode } }).props
    const match = /\blanguage-([a-z0-9_-]+)\b/i.exec(props?.className ?? '')
    if (match) return match[1].toLowerCase()
    if (props?.children) return extractCodeLanguage(props.children)
  }
  if (Array.isArray(node)) {
    for (const item of node) {
      const lang = extractCodeLanguage(item)
      if (lang) return lang
    }
  }
  return ''
}

const MERMAID_FALLBACK_LANGS = new Set(['', 'text', 'txt', 'plaintext', 'markdown', 'md'])
const MERMAID_HEADER_RE = /^\s*(?:mindmap|flowchart|graph|sequenceDiagram|stateDiagram(?:-v2)?|classDiagram|erDiagram)\b/i

export function classifyVisualBlock(lang: string, code: string): { kind: VisualKind; autoPreview: boolean } | null {
  const normalized = lang.toLowerCase()
  if (MERMAID_LANGS.has(normalized)) return { kind: 'mermaid', autoPreview: true }
  if (ALWAYS_PREVIEW_HTML_LANGS.has(normalized)) return { kind: 'html', autoPreview: true }
  if (OPTIONAL_HTML_LANGS.has(normalized)) {
    const trimmed = code.trim()
    const looksVisual =
      /^<!doctype\s+html/i.test(trimmed)
      || /<(?:html|svg|canvas|style)\b/i.test(trimmed)
      || (/<div\b[^>]*style=/i.test(trimmed) && trimmed.length >= 80)
    return { kind: 'html', autoPreview: looksVisual }
  }
  if (MERMAID_FALLBACK_LANGS.has(normalized)) {
    const trimmed = code.trim()
    if (MERMAID_HEADER_RE.test(trimmed) || looksLikeAsciiTree(trimmed)) {
      return { kind: 'mermaid', autoPreview: true }
    }
  }
  return null
}

function normalizeMermaidSource(lang: string, code: string): string {
  const trimmed = code.replace(/^\uFEFF/, '').trim()
  if (looksLikeAsciiTree(trimmed) && !/^mindmap\b/i.test(trimmed)) {
    return normalizeAsciiTreeToMindmap(trimmed)
  }
  if (lang === 'mindmap' && !/^mindmap\b/i.test(trimmed)) {
    return `mindmap\n${trimmed}`
  }
  return trimmed
}

function detectMermaidBadge(lang: string, code: string, hasMindmap: boolean): string {
  if (hasMindmap || isMindmapSource(lang, code)) return tr('思维导图')
  const head = code.replace(/^\uFEFF/, '').trimStart()
  if (/^(?:flowchart|graph)\b/i.test(head)) return tr('流程图')
  if (/^sequenceDiagram\b/i.test(head)) return tr('时序图')
  if (/^stateDiagram(?:-v2)?\b/i.test(head)) return tr('状态图')
  if (/^erDiagram\b/i.test(head)) return tr('关系图')
  if (/^classDiagram\b/i.test(head)) return tr('类图')
  return tr('图表渲染')
}

function isDarkMode(): boolean {
  if (typeof document === 'undefined') return false
  return document.documentElement.dataset.mxTheme === 'dark'
    || document.documentElement.dataset.theme === 'dark'
    || document.documentElement.classList.contains('dark')
}

let mermaidLoader: Promise<typeof import('mermaid')> | null = null
function loadMermaid() {
  if (!mermaidLoader) mermaidLoader = import('mermaid')
  return mermaidLoader
}

export function buildSandboxedHtml(code: string, lang: string, frameId: string, dark: boolean): string {
  const trimmed = code.trim()
  const csp = "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data: blob:; font-src data:;"
  const baseCss = `
    :root { color-scheme: ${dark ? 'dark' : 'light'}; }
    * { box-sizing: border-box; }
    html, body {
      margin: 0; padding: 14px;
      background: ${dark ? '#18191d' : '#fcfcfd'};
      color: ${dark ? '#eceef2' : '#1e2028'};
      font-family: -apple-system, BlinkMacSystemFont, 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', sans-serif;
      line-height: 1.6;
      overflow-x: auto;
    }
    svg { max-width: 100%; height: auto; display: block; margin: 0 auto; }
  `
  const heightScript = `<script>
    (function(){
      var id = ${JSON.stringify(frameId)};
      function send(){
        try {
          var h = Math.max(
            document.body ? document.body.scrollHeight : 0,
            document.documentElement ? document.documentElement.scrollHeight : 0
          );
          if (h > 0) window.parent.postMessage({ type: 'mx-visual-height', id: id, height: h }, '*');
        } catch(e) {}
      }
      window.addEventListener('load', send);
      if (typeof ResizeObserver !== 'undefined' && document.body) {
        new ResizeObserver(send).observe(document.body);
      }
      setTimeout(send, 60);
      setTimeout(send, 300);
    })();
  </script>`

  if (/^<!doctype\s+html/i.test(trimmed) || /<html[\s>]/i.test(trimmed)) {
    const injectHead = `<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${csp}">`
    let doc = trimmed
    if (/<head[\s>]/i.test(doc)) {
      doc = doc.replace(/<head([^>]*)>/i, `<head$1>${injectHead}`)
    } else {
      doc = doc.replace(/<html([^>]*)>/i, `<html$1><head>${injectHead}</head>`)
    }
    if (/<\/body>/i.test(doc)) {
      return doc.replace(/<\/body>/i, `${heightScript}</body>`)
    }
    return `${doc}${heightScript}`
  }

  const bodyContent = lang === 'svg' && !trimmed.startsWith('<svg')
    ? `<svg xmlns="http://www.w3.org/2000/svg">${trimmed}</svg>`
    : trimmed

  return `<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${csp}"><style>${baseCss}</style></head><body>${bodyContent}${heightScript}</body></html>`
}

export function sanitizeSvg(rawSvg: string): string {
  return DOMPurify.sanitize(rawSvg, {
    USE_PROFILES: { svg: true, svgFilters: true, html: true },
    HTML_INTEGRATION_POINTS: { foreignobject: true },
    ADD_TAGS: ['foreignObject'],
    ADD_ATTR: ['xmlns', 'dominant-baseline', 'text-anchor', 'marker-end', 'marker-start', 'viewBox', 'preserveAspectRatio'],
    FORBID_TAGS: ['script', 'iframe', 'object', 'embed', 'form'],
    FORBID_ATTR: ['onerror', 'onload', 'onclick', 'onmouseover', 'onfocus'],
  })
}

export function RichVisualBlock({
  lang,
  code,
  kind,
  autoPreview,
  streaming,
  resolveImageSrc,
  onOpenMaterial,
  onSaveMindmap,
  saveMindmapLabel,
  externalEditing,
  onRequestExternalEdit,
  onRequestSourceEdit,
  embeddedInEditor,
  onDraftCodeChange,
  children,
}: {
  lang: string
  code: string
  kind: VisualKind
  autoPreview: boolean
  streaming?: boolean
  resolveImageSrc?: (src: string) => string
  onOpenMaterial?: (materialId: number) => void
  onSaveMindmap?: (nextSource: string) => Promise<void>
  saveMindmapLabel?: string
  externalEditing?: boolean
  onRequestExternalEdit?: () => void
  onRequestSourceEdit?: () => void
  embeddedInEditor?: boolean
  onDraftCodeChange?: (nextCode: string) => void
  children: ReactNode
}) {
  const uid = useId().replace(/[^a-zA-Z0-9_-]/g, '')
  const [mode, setMode] = useState<'preview' | 'code'>(autoPreview ? 'preview' : 'code')
  const [copied, setCopied] = useState(false)
  const [expanded, setExpanded] = useState(false)
  const [zoom, setZoom] = useState(1)
  const [svg, setSvg] = useState<string>('')
  const [collapsedIds, setCollapsedIds] = useState<Set<string>>(() => new Set())
  const [mindmapMode, setMindmapMode] = useState<MindmapLayoutMode>('balanced')
  const [editingMindmap, setEditingMindmap] = useState(false)
  const [editTab, setEditTab] = useState<'visual' | 'code'>('visual')
  const [editedCode, setEditedCode] = useState(code)
  const [editPast, setEditPast] = useState<string[]>([])
  const [editFuture, setEditFuture] = useState<string[]>([])
  const [savingChapterMindmap, setSavingChapterMindmap] = useState(false)
  const [savedChapterMindmap, setSavedChapterMindmap] = useState(false)
  const [savingNote, setSavingNote] = useState(false)
  const [savedNote, setSavedNote] = useState(false)
  const [renderError, setRenderError] = useState<string>('')
  const [frameHeight, setFrameHeight] = useState(320)
  const [dark, setDark] = useState(isDarkMode)
  const copyTimer = useRef<number | null>(null)
  const lastEmittedCodeRef = useRef<string | null>(null)
  useEffect(() => {
    if (lastEmittedCodeRef.current !== null && code === lastEmittedCodeRef.current) {
      lastEmittedCodeRef.current = null
      return
    }
    setEditedCode(code)
    setEditPast([])
    setEditFuture([])
    setSavedChapterMindmap(false)
  }, [code])
  const effectiveCode = editingMindmap || externalEditing || editedCode !== code ? editedCode : code
  const parsedMindmapGraph = useMemo(
    () => (kind === 'mermaid' && !streaming && isMindmapSource(lang, effectiveCode) ? parseMermaidMindmapWithMeta(effectiveCode) : null),
    [kind, lang, effectiveCode, streaming],
  )
  const parsedMindmap = parsedMindmapGraph?.root ?? null
  const parsedMindmapRelations = parsedMindmapGraph?.relations ?? []
  const isVisualCanvasEditable = Boolean(
    parsedMindmap && (externalEditing || (editingMindmap && editTab === 'visual')),
  )

  const handleVisualGraphChange = (nextRoot: MindmapNode, nextRelations: MindmapRelation[]) => {
    const nextCode = serializeMindmapToMermaid(nextRoot, nextRelations)
    setEditPast(prev => [...prev.slice(-39), effectiveCode])
    setEditFuture([])
    setEditedCode(nextCode)
    setSavedChapterMindmap(false)
    setSavedNote(false)
    lastEmittedCodeRef.current = nextCode
    onDraftCodeChange?.(nextCode)
  }

  const handleVisualUndo = () => {
    if (editPast.length === 0) return
    const prevCode = editPast[editPast.length - 1]
    setEditPast(p => p.slice(0, -1))
    setEditFuture(f => [effectiveCode, ...f.slice(0, 39)])
    setEditedCode(prevCode)
    setSavedChapterMindmap(false)
    lastEmittedCodeRef.current = prevCode
    onDraftCodeChange?.(prevCode)
  }

  const handleVisualRedo = () => {
    if (editFuture.length === 0) return
    const [nextCode, ...rest] = editFuture
    setEditFuture(rest)
    setEditPast(p => [...p.slice(-39), effectiveCode])
    setEditedCode(nextCode)
    setSavedChapterMindmap(false)
    lastEmittedCodeRef.current = nextCode
    onDraftCodeChange?.(nextCode)
  }
  const toggleCollapse = (id: string) => {
    setCollapsedIds(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }
  const hasCollapsed = collapsedIds.size > 0
  const toggleAllBranches = () => {
    if (!parsedMindmap) return
    if (collapsedIds.size > 0) {
      setCollapsedIds(new Set())
    } else {
      setCollapsedIds(new Set(parsedMindmap.children.filter(c => c.children.length > 0).map(c => c.id)))
    }
  }

  useEffect(() => {
    if (typeof MutationObserver === 'undefined' || typeof document === 'undefined') return
    const obs = new MutationObserver(() => setDark(isDarkMode()))
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ['data-mx-theme', 'data-theme', 'class'] })
    return () => obs.disconnect()
  }, [])

  useEffect(() => () => {
    if (copyTimer.current) window.clearTimeout(copyTimer.current)
  }, [])

  // Mermaid rendering effect (skipped when rendered natively by MindmapCanvas)
  useEffect(() => {
    if (kind !== 'mermaid' || mode !== 'preview' || streaming || parsedMindmap) return
    let cancelled = false
    const source = normalizeMermaidSource(lang, code)
    if (!source) return
    setRenderError('')
    void loadMermaid().then(async mod => {
      if (cancelled) return
      const mermaid = mod.default
      mermaid.initialize({
        startOnLoad: false,
        securityLevel: 'strict',
        theme: 'base',
        themeVariables: dark
          ? {
              darkMode: true,
              background: '#1C1A17',
              primaryColor: '#2A2621',
              primaryTextColor: '#EEEAE2',
              primaryBorderColor: '#4A453D',
              secondaryColor: '#233228',
              secondaryTextColor: '#DCE8DF',
              secondaryBorderColor: '#4E7A5B',
              tertiaryColor: '#342A1E',
              tertiaryTextColor: '#F2E5D0',
              tertiaryBorderColor: '#98610F',
              lineColor: '#8A857C',
              textColor: '#EEEAE2',
              mainBkg: '#25231F',
              nodeBorder: '#524D45',
              cScale0: '#2E2B26',
              cScale1: '#233429',
              cScale2: '#362A1D',
              cScale3: '#27303C',
              cScale4: '#35252A',
              cScale5: '#2E2A36',
              cScaleLabel0: '#EEEAE2',
              cScaleLabel1: '#DCECE0',
              cScaleLabel2: '#F5E6CE',
              cScaleLabel3: '#DCE7F4',
              cScaleLabel4: '#F3DDE2',
              cScaleLabel5: '#E8E2F4',
            }
          : {
              darkMode: false,
              background: '#FBFAF6',
              primaryColor: '#EEEAE2',
              primaryTextColor: '#171614',
              primaryBorderColor: '#C9C3B8',
              secondaryColor: '#E5EDE6',
              secondaryTextColor: '#1D3324',
              secondaryBorderColor: '#95BA9B',
              tertiaryColor: '#F5ECDC',
              tertiaryTextColor: '#4D3208',
              tertiaryBorderColor: '#D4B07A',
              lineColor: '#8C867B',
              textColor: '#171614',
              mainBkg: '#FBFAF6',
              nodeBorder: '#C9C3B8',
              cScale0: '#EEEAE2',
              cScale1: '#E5EDE6',
              cScale2: '#F5ECDC',
              cScale3: '#E7EEF4',
              cScale4: '#F3E6E4',
              cScale5: '#ECE8F3',
              cScaleLabel0: '#171614',
              cScaleLabel1: '#1D3324',
              cScaleLabel2: '#4D3208',
              cScaleLabel3: '#1B344B',
              cScaleLabel4: '#512026',
              cScaleLabel5: '#32264A',
            },
        fontFamily: 'Inter Variable, Inter, -apple-system, PingFang SC, Microsoft YaHei, sans-serif',
      })
      const renderId = `mx-mmd-${uid}-${Math.random().toString(36).slice(2, 7)}`
      const result = await mermaid.render(renderId, source)
      if (cancelled) return
      setSvg(sanitizeSvg(result.svg))
      setRenderError('')
    }).catch(() => {
      if (cancelled) return
      setSvg('')
      setRenderError(tr('图表语法未能解析，已显示源码'))
    })
    return () => { cancelled = true }
  }, [kind, lang, code, mode, streaming, dark, uid, parsedMindmap])

  // HTML sandbox blob URL + height listener
  const blobUrl = useMemo(() => {
    if (kind !== 'html' || mode !== 'preview' || streaming) return ''
    if (typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') return ''
    const html = buildSandboxedHtml(code, lang, uid, dark)
    return URL.createObjectURL(new Blob([html], { type: 'text/html;charset=utf-8' }))
  }, [kind, mode, streaming, code, lang, uid, dark])

  useEffect(() => () => {
    if (blobUrl && typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(blobUrl)
  }, [blobUrl])

  useEffect(() => {
    if (kind !== 'html' || mode !== 'preview') return
    const onMessage = (event: MessageEvent) => {
      const data = event.data as { type?: string; id?: string; height?: number } | null
      if (data?.type === 'mx-visual-height' && data.id === uid && typeof data.height === 'number' && Number.isFinite(data.height)) {
        setFrameHeight(Math.max(180, Math.min(760, Math.ceil(data.height) + 12)))
      }
    }
    window.addEventListener('message', onMessage)
    return () => window.removeEventListener('message', onMessage)
  }, [kind, mode, uid])

  useEffect(() => {
    if (!expanded) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setExpanded(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [expanded])

  const copySource = () => {
    void navigator.clipboard?.writeText(effectiveCode).then(() => {
      setCopied(true)
      if (copyTimer.current) window.clearTimeout(copyTimer.current)
      copyTimer.current = window.setTimeout(() => setCopied(false), 1400)
    })
  }

  const saveMindmapBack = async () => {
    if (!onSaveMindmap || savingChapterMindmap || !parsedMindmap) return
    setSavingChapterMindmap(true)
    try {
      const normalized = normalizeMermaidSource(lang, effectiveCode)
      await onSaveMindmap(normalized)
      setSavedChapterMindmap(true)
      toast.success(saveMindmapLabel ? tr('已保存思维导图修改') : tr('已保存回本章导图，全书总导图已同步更新'))
    } catch (err) {
      toast.error(err instanceof Error ? err.message : tr('保存导图失败，请稍后重试'))
    } finally {
      setSavingChapterMindmap(false)
    }
  }

  const saveToNote = async () => {
    if (savingNote || !parsedMindmap) return
    setSavingNote(true)
    try {
      const normalized = normalizeMermaidSource(lang, effectiveCode)
      const created = await createNote({
        title: `思维导图：${parsedMindmap.label}`.slice(0, 120),
        content: `\`\`\`mindmap\n${normalized}\n\`\`\`\n`,
        note_type: 'summary',
        tags: ['思维导图'],
      })
      if (created) {
        await adoptServerNote(created)
        setSavedNote(true)
        toast.success(tr('已保存到笔记'), {
          description: created.title,
          actions: [
            {
              label: tr('打开笔记'),
              onClick: () => navigateApp(`/notes?noteId=${created.id}`),
              variant: 'secondary',
            },
          ],
        })
      } else {
        toast.error('保存到笔记失败，请稍后重试')
      }
    } finally {
      setSavingNote(false)
    }
  }

  const downloadSvg = () => {
    const output = parsedMindmap
      ? buildMindmapSvgString(parsedMindmap, collapsedIds, dark, mindmapMode, parsedMindmapRelations)
      : svg
    if (!output) return
    const url = URL.createObjectURL(new Blob([output], { type: 'image/svg+xml;charset=utf-8' }))
    const a = document.createElement('a')
    a.href = url
    a.download = parsedMindmap ? `maieutor-mindmap-${uid}.svg` : `maieutor-diagram-${lang || 'chart'}.svg`
    a.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  const badgeLabel = kind === 'mermaid'
    ? detectMermaidBadge(lang, effectiveCode, Boolean(parsedMindmap))
    : (lang === 'svg' ? tr('SVG 图形') : tr('HTML 图卡'))

  const showVisual = mode === 'preview' && !streaming && !renderError

  return (
    <>
      {expanded && (
        <div
          className={s.expandedScrim}
          aria-hidden
          onClick={() => setExpanded(false)}
        />
      )}
      <div className={expanded ? `${s.card} ${s.expanded}` : s.card} data-no-recall-hotkeys="">
      <div className={s.toolbar}>
        <span className={s.badge}>{badgeLabel}</span>
        {streaming && (
          <span className={s.status}>
            <Loader2 size={12} className={s.spinner} aria-hidden />
            {tr('生成中…')}
          </span>
        )}
        {renderError && <span className={s.error}>{renderError}</span>}
        <div className={s.actions}>
          {onRequestSourceEdit ? (
            <button
              type="button"
              className={s.toolBtn}
              onClick={onRequestSourceEdit}
              title={tr('编辑源码')}
            >
              <Code2 size={12} aria-hidden />
              <span>{tr('源码')}</span>
            </button>
          ) : (
            <div className={s.tabs} role="tablist" aria-label={tr('切换视图')}>
              <button
                type="button"
                role="tab"
                aria-selected={mode === 'preview'}
                className={mode === 'preview' ? `${s.tab} ${s.tabActive}` : s.tab}
                onClick={() => setMode('preview')}
              >
                <Eye size={13} aria-hidden />
                <span>{tr('预览')}</span>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={mode === 'code'}
                className={mode === 'code' ? `${s.tab} ${s.tabActive}` : s.tab}
                onClick={() => setMode('code')}
              >
                <Code2 size={13} aria-hidden />
                <span>{tr('源码')}</span>
              </button>
            </div>
          )}
          {kind === 'mermaid' && showVisual && (parsedMindmap || svg) && (
            <>
              {parsedMindmap && (
                <>
                  {parsedMindmap.children.length >= 2 && (
                    <button
                      type="button"
                      className={s.toolBtn}
                      onClick={() => setMindmapMode(m => (m === 'balanced' ? 'right' : 'balanced'))}
                      title={tr('切换思维导图布局方向')}
                    >
                      {mindmapMode === 'balanced' ? tr('左右分布') : tr('右侧展开')}
                    </button>
                  )}
                  <button
                    type="button"
                    className={s.toolBtn}
                    onClick={toggleAllBranches}
                  >
                    {hasCollapsed ? tr('展开全部') : tr('仅看主干')}
                  </button>
                  {!externalEditing && (
                    <button
                      type="button"
                      className={s.toolBtn}
                      data-active={editingMindmap || undefined}
                      onClick={() => setEditingMindmap(v => !v)}
                      title={tr('图形化编辑思维导图节点与分支')}
                    >
                      <Pencil size={12} aria-hidden />
                      <span>{editingMindmap ? tr('收起编辑') : tr('编辑导图')}</span>
                    </button>
                  )}
                  {onSaveMindmap && (
                    <button
                      type="button"
                      className={s.mindmapSaveBtn}
                      disabled={savingChapterMindmap}
                      onClick={() => void saveMindmapBack()}
                      title={saveMindmapLabel || tr('保存为本章定稿导图，自动合并进全书总导图')}
                    >
                      {savedChapterMindmap ? <Check size={12} aria-hidden /> : <Save size={12} aria-hidden />}
                      <span>{savedChapterMindmap ? tr('已保存') : (saveMindmapLabel || tr('存为本章导图'))}</span>
                    </button>
                  )}
                  {!embeddedInEditor && (
                    <>
                      <button
                        type="button"
                        className={s.toolBtn}
                        disabled={savingNote}
                        onClick={() => void saveToNote()}
                        title={tr('将这张思维导图保存到笔记')}
                      >
                        {savedNote ? <Check size={12} aria-hidden /> : <BookmarkPlus size={12} aria-hidden />}
                        <span>{savedNote ? tr('已存笔记') : tr('存到笔记')}</span>
                      </button>
                      <button
                        type="button"
                        className={s.iconBtn}
                        onClick={() => {
                          const normalized = normalizeMermaidSource(lang, effectiveCode)
                          appendToQuickNote(`\`\`\`mindmap\n${normalized}\n\`\`\``, `思维导图：${parsedMindmap.label}`.slice(0, 120))
                          toast.success(tr('已追加到侧边栏随手笔记'))
                        }}
                        title={tr('插入侧边栏随手笔记')}
                        aria-label={tr('插入侧边栏随手笔记')}
                      >
                        <NotebookPen size={13} aria-hidden />
                      </button>
                    </>
                  )}
                </>
              )}
              {!parsedMindmap && (
                <>
                  <button type="button" className={s.iconBtn} title={tr('缩小')} aria-label={tr('缩小')}
                    onClick={() => setZoom(z => Math.max(0.6, +(z - 0.15).toFixed(2)))}>
                    <ZoomOut size={13} aria-hidden />
                  </button>
                  <button type="button" className={s.iconBtn} title={tr('放大')} aria-label={tr('放大')}
                    onClick={() => setZoom(z => Math.min(2.2, +(z + 0.15).toFixed(2)))}>
                    <ZoomIn size={13} aria-hidden />
                  </button>
                </>
              )}
              <span className={s.actionSep} aria-hidden />
              <button type="button" className={s.iconBtn} title={tr('导出 SVG')} aria-label={tr('导出 SVG')}
                onClick={downloadSvg}>
                <Download size={13} aria-hidden />
              </button>
            </>
          )}
          {!embeddedInEditor && !streaming && (() => {
            const dragBlock: ChatDraggableBlock = parsedMindmap
              ? {
                  kind: 'mindmap',
                  markdown: `\`\`\`mindmap\n${normalizeMermaidSource(lang, effectiveCode)}\n\`\`\``,
                  title: parsedMindmap.label,
                }
              : kind === 'mermaid'
                ? {
                    kind: 'mermaid',
                    markdown: `\`\`\`mermaid\n${normalizeMermaidSource(lang, effectiveCode)}\n\`\`\``,
                  }
                : {
                    kind: 'html',
                    markdown: `\`\`\`${lang || 'visual-html'}\n${effectiveCode.trim()}\n\`\`\``,
                  }
            return (
              <>
                <span
                  className={s.dragHandle}
                  draggable
                  title={tr('拖拽到笔记')}
                  aria-label={tr('拖拽图表到笔记')}
                  onDragStart={e => writeChatBlockDragData(e.dataTransfer, dragBlock)}
                  onDragEnd={clearChatBlockDragState}
                >
                  <GripVertical size={13} aria-hidden />
                </span>
                <button
                  type="button"
                  className={s.toolBtn}
                  onClick={() => requestInsertBlockToNotes(dragBlock)}
                  title={tr('移入右侧笔记并可继续微调')}
                >
                  <NotebookPen size={12} aria-hidden />
                  <span>{tr('移入笔记')}</span>
                </button>
              </>
            )
          })()}
          <button type="button" className={s.iconBtn} title={copied ? tr('已复制') : tr('复制源码')}
            aria-label={copied ? tr('已复制') : tr('复制源码')} onClick={copySource}>
            {copied ? <Check size={13} aria-hidden /> : <Copy size={13} aria-hidden />}
          </button>
          <button type="button" className={s.iconBtn} title={expanded ? tr('退出全屏') : tr('全屏查看')}
            aria-label={expanded ? tr('退出全屏') : tr('全屏查看')} onClick={() => setExpanded(v => !v)}>
            {expanded ? <Minimize2 size={13} aria-hidden /> : <Maximize2 size={13} aria-hidden />}
          </button>
        </div>
      </div>

      {editingMindmap && !externalEditing && kind === 'mermaid' && !streaming && (
        <div className={s.mindmapEditor}>
          <div className={s.mindmapEditorHead}>
            <div className={s.mindmapEditorLeft}>
              <div className={s.editSegment} role="tablist" aria-label={tr('思维导图编辑模式')}>
                <button
                  type="button"
                  role="tab"
                  aria-selected={editTab === 'visual'}
                  data-active={editTab === 'visual' || undefined}
                  className={s.editSegmentBtn}
                  onClick={() => setEditTab('visual')}
                >
                  {tr('图形编辑')}
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={editTab === 'code'}
                  data-active={editTab === 'code' || undefined}
                  className={s.editSegmentBtn}
                  onClick={() => setEditTab('code')}
                >
                  {tr('源码编辑')}
                </button>
              </div>
              {editTab === 'code' && (
                <span>{tr('使用 2 空格缩进调整节点层级，下方思维导图实时预览')}</span>
              )}
            </div>
            <div className={s.mindmapEditorActions}>
              {editedCode !== code && (
                <button
                  type="button"
                  className={s.toolBtn}
                  onClick={() => {
                    setEditedCode(code)
                    setEditPast([])
                    setEditFuture([])
                    setSavedChapterMindmap(false)
                  }}
                >
                  <RotateCcw size={12} aria-hidden />
                  <span>{tr('恢复原文')}</span>
                </button>
              )}
              {onSaveMindmap && (
                <button
                  type="button"
                  className={s.mindmapSaveBtn}
                  disabled={savingChapterMindmap || !parsedMindmap}
                  onClick={() => void saveMindmapBack()}
                >
                  <Save size={12} aria-hidden />
                  <span>{saveMindmapLabel || tr('保存回本章导图')}</span>
                </button>
              )}
            </div>
          </div>
          {editTab === 'code' && (
            <textarea
              className={s.mindmapTextarea}
              aria-label={tr('思维导图源码编辑')}
              value={editedCode}
              onChange={e => {
                setEditedCode(e.target.value)
                setSavedChapterMindmap(false)
                setSavedNote(false)
                onDraftCodeChange?.(e.target.value)
              }}
              spellCheck={false}
            />
          )}
        </div>
      )}

      {showVisual ? (
        kind === 'mermaid' ? (
          parsedMindmap ? (
            <MindmapCanvas
              root={parsedMindmap}
              relations={parsedMindmapRelations}
              dark={dark}
              mode={mindmapMode}
              expanded={expanded}
              collapsedIds={collapsedIds}
              onToggleCollapse={toggleCollapse}
              resolveImageSrc={resolveImageSrc}
              onOpenMaterial={onOpenMaterial}
              editable={isVisualCanvasEditable}
              onRequestEdit={() => {
                if (onRequestExternalEdit) {
                  onRequestExternalEdit()
                } else {
                  setEditTab('visual')
                  setEditingMindmap(true)
                }
              }}
              onChangeGraph={handleVisualGraphChange}
              canUndo={editPast.length > 0}
              canRedo={editFuture.length > 0}
              onUndo={handleVisualUndo}
              onRedo={handleVisualRedo}
            />
          ) : (
            <div className={s.canvas}>
              {svg ? (
                <div
                  className={s.mermaidInner}
                  style={{ width: zoom === 1 ? '100%' : `${Math.round(zoom * 100)}%` }}
                  dangerouslySetInnerHTML={{ __html: svg }}
                />
              ) : (
                <div className={s.loading}>
                  <Loader2 size={15} className={s.spinner} aria-hidden />
                  <span>{tr('正在渲染图表…')}</span>
                </div>
              )}
            </div>
          )
        ) : (
          <div className={s.frameWrap}>
            {blobUrl ? (
              <iframe
                title={tr('图文预览')}
                src={blobUrl}
                sandbox="allow-scripts"
                referrerPolicy="no-referrer"
                className={s.iframe}
                style={{ height: expanded ? 'calc(100vh - 76px)' : `${frameHeight}px` }}
              />
            ) : (
              <div className={s.loading}>{tr('当前环境不支持沙箱预览，请切换到源码查看')}</div>
            )}
          </div>
        )
      ) : (
        <pre className={s.codePre}>{children}</pre>
      )}
    </div>
    </>
  )
}
