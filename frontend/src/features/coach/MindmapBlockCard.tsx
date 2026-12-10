import { useEffect, useRef, useState } from 'react'
import {
  Check,
  Code2,
  Copy,
  Download,
  Eye,
  Loader2,
  Maximize2,
  Minimize2,
  NotebookPen,
  RotateCcw,
  Save,
  ZoomIn,
  ZoomOut,
} from 'lucide-react'
import {
  MindmapCanvas,
  buildMindmapSvgString,
  type MindmapCanvasHandle,
  type MindmapLayoutMode,
  type MindmapNode,
  type MindmapRelation,
} from '../../ui/MindmapCanvas'
import { toast } from '../../ui/toast'
import { createNote } from '../../services/noteApi'
import { tr } from '../../i18n'
import s from '../../ui/richVisual.module.css'

export interface MindmapBlockPayload {
  kind: 'mindmap'
  block_id: string
  title: string
  root: MindmapNode
  relations: MindmapRelation[]
  mermaid_source: string
  material_id?: number | null
  chapter_id?: number | null
  max_depth?: number
  node_count?: number
}

const isRecord = (v: unknown): v is Record<string, unknown> =>
  typeof v === 'object' && v !== null && !Array.isArray(v)

function isMindmapNode(v: unknown): v is MindmapNode {
  return (
    isRecord(v)
    && typeof v.id === 'string'
    && typeof v.label === 'string'
    && typeof v.depth === 'number'
    && typeof v.branchIndex === 'number'
    && Array.isArray(v.children)
  )
}

function isMindmapBlock(v: unknown): v is MindmapBlockPayload {
  return (
    isRecord(v)
    && v.kind === 'mindmap'
    && typeof v.block_id === 'string'
    && typeof v.title === 'string'
    && typeof v.mermaid_source === 'string'
    && isMindmapNode(v.root)
  )
}

export function readMindmapBlocks(raw: unknown): MindmapBlockPayload[] {
  if (!Array.isArray(raw)) return []
  return raw
    .slice(0, 4)
    .filter(isMindmapBlock)
    .map(item => ({
      ...item,
      relations: Array.isArray(item.relations) ? item.relations : [],
    }))
}

function isDarkMode(): boolean {
  if (typeof document === 'undefined') return false
  return document.documentElement.dataset.mxTheme === 'dark'
    || document.documentElement.dataset.theme === 'dark'
    || document.documentElement.classList.contains('dark')
}

export function MindmapBlockCard({
  block,
  resolveImageSrc,
  onOpenMaterial,
  onSaveMindmap,
}: {
  block: MindmapBlockPayload
  resolveImageSrc?: (src: string) => string
  onOpenMaterial?: (materialId: number) => void
  onSaveMindmap?: (nextSource: string) => Promise<void>
}) {
  const [mode, setMode] = useState<'preview' | 'code'>('preview')
  const [layoutMode, setLayoutMode] = useState<MindmapLayoutMode>('balanced')
  const [collapsedIds, setCollapsedIds] = useState<Set<string>>(() => new Set())
  const [expanded, setExpanded] = useState(false)
  const [copied, setCopied] = useState(false)
  const [savingChapter, setSavingChapter] = useState(false)
  const [savedChapter, setSavedChapter] = useState(false)
  const [savingNote, setSavingNote] = useState(false)
  const [savedNote, setSavedNote] = useState(false)
  const [dark, setDark] = useState(isDarkMode)
  const canvasRef = useRef<MindmapCanvasHandle | null>(null)
  const copyTimer = useRef<number | null>(null)

  useEffect(() => {
    if (typeof MutationObserver === 'undefined' || typeof document === 'undefined') return
    const obs = new MutationObserver(() => setDark(isDarkMode()))
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ['data-mx-theme', 'data-theme', 'class'] })
    return () => obs.disconnect()
  }, [])

  useEffect(() => {
    if (!expanded) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setExpanded(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [expanded])

  useEffect(() => () => {
    if (copyTimer.current) window.clearTimeout(copyTimer.current)
  }, [])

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
    if (collapsedIds.size > 0) {
      setCollapsedIds(new Set())
    } else {
      setCollapsedIds(new Set(block.root.children.filter(c => c.children.length > 0).map(c => c.id)))
    }
  }

  const copySource = () => {
    void navigator.clipboard?.writeText(block.mermaid_source).then(() => {
      setCopied(true)
      if (copyTimer.current) window.clearTimeout(copyTimer.current)
      copyTimer.current = window.setTimeout(() => setCopied(false), 1400)
    })
  }

  const downloadSvg = () => {
    const svg = buildMindmapSvgString(block.root, collapsedIds, dark, layoutMode, block.relations)
    const url = URL.createObjectURL(new Blob([svg], { type: 'image/svg+xml;charset=utf-8' }))
    const a = document.createElement('a')
    a.href = url
    a.download = `maieutor-mindmap-${block.block_id.slice(0, 8)}.svg`
    a.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  const saveToChapter = async () => {
    if (!onSaveMindmap || savingChapter) return
    setSavingChapter(true)
    try {
      await onSaveMindmap(block.mermaid_source)
      setSavedChapter(true)
      toast.success('已保存到本章导图')
    } catch {
      toast.error('保存本章导图失败，请稍后重试')
    } finally {
      setSavingChapter(false)
    }
  }

  const saveToNote = async () => {
    if (savingNote) return
    setSavingNote(true)
    try {
      const created = await createNote({
        title: `思维导图：${block.title}`.slice(0, 80),
        content: `\`\`\`mermaid\n${block.mermaid_source.trim()}\n\`\`\`\n`,
        note_type: 'summary',
        tags: ['思维导图'],
      })
      if (created) {
        setSavedNote(true)
        toast.success('已保存到笔记', { description: created.title })
      } else {
        toast.error('保存到笔记失败，请稍后重试')
      }
    } finally {
      setSavingNote(false)
    }
  }

  return (
    <div className={expanded ? `${s.card} ${s.expanded}` : s.card} data-no-recall-hotkeys="" data-mindmap-block="true">
      <div className={s.toolbar}>
        <div className={s.badgeGroup}>
          <span className={s.badge}>{tr('思维导图')}</span>
          <span className={s.lang}>{block.title}</span>
          {block.relations.length > 0 && (
            <span className={s.lang}>· {block.relations.length} 条关联</span>
          )}
        </div>
        <div className={s.actions}>
          {mode === 'preview' && (
            <>
              <button
                type="button"
                className={s.btn}
                onClick={() => setLayoutMode(m => (m === 'balanced' ? 'right' : 'balanced'))}
                title={layoutMode === 'balanced' ? '切换为单侧向右展开' : '切换为左右均衡布局'}
              >
                <span>{layoutMode === 'balanced' ? '左右分布' : '向右展开'}</span>
              </button>
              <button
                type="button"
                className={s.btn}
                onClick={toggleAllBranches}
                title={hasCollapsed ? '展开全部分支' : '折叠一级分支'}
              >
                <span>{hasCollapsed ? '全部展开' : '一键折叠'}</span>
              </button>
              <button type="button" className={s.btn} onClick={() => canvasRef.current?.zoomBy(0.85)} aria-label="缩小">
                <ZoomOut size={13} />
              </button>
              <button type="button" className={s.btn} onClick={() => canvasRef.current?.zoomBy(1.18)} aria-label="放大">
                <ZoomIn size={13} />
              </button>
              <button type="button" className={s.btn} onClick={() => canvasRef.current?.fitView()} aria-label="适应画布" title="适应画布">
                <RotateCcw size={13} />
              </button>
            </>
          )}
          <button
            type="button"
            className={s.btn}
            onClick={() => setMode(m => (m === 'preview' ? 'code' : 'preview'))}
            title={mode === 'preview' ? '查看 Mermaid 源码' : '返回导图预览'}
          >
            {mode === 'preview' ? <Code2 size={13} /> : <Eye size={13} />}
            <span>{mode === 'preview' ? '源码' : '导图'}</span>
          </button>
          {onSaveMindmap && (
            <button
              type="button"
              className={s.btn}
              onClick={() => void saveToChapter()}
              disabled={savingChapter}
              title="保存到当前章节思维导图"
            >
              {savingChapter ? <Loader2 size={13} className={s.spinner} /> : savedChapter ? <Check size={13} /> : <Save size={13} />}
              <span>{savedChapter ? '已存本章' : '存为本章导图'}</span>
            </button>
          )}
          <button
            type="button"
            className={s.btn}
            onClick={() => void saveToNote()}
            disabled={savingNote}
            title="保存到笔记"
          >
            {savingNote ? <Loader2 size={13} className={s.spinner} /> : savedNote ? <Check size={13} /> : <NotebookPen size={13} />}
            <span>{savedNote ? '已存笔记' : '存为笔记'}</span>
          </button>
          <button type="button" className={s.btn} onClick={downloadSvg} title="下载 SVG">
            <Download size={13} />
          </button>
          <button type="button" className={s.btn} onClick={copySource} title="复制 Mermaid 源码">
            {copied ? <Check size={13} /> : <Copy size={13} />}
          </button>
          <button
            type="button"
            className={s.btn}
            onClick={() => setExpanded(v => !v)}
            aria-label={expanded ? '退出全屏' : '全屏查看'}
            title={expanded ? '退出全屏' : '全屏查看'}
          >
            {expanded ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
          </button>
        </div>
      </div>

      {mode === 'preview' ? (
        <MindmapCanvas
          ref={canvasRef}
          root={block.root}
          relations={block.relations}
          dark={dark}
          mode={layoutMode}
          expanded={expanded}
          collapsedIds={collapsedIds}
          onToggleCollapse={toggleCollapse}
          resolveImageSrc={resolveImageSrc}
          onOpenMaterial={onOpenMaterial}
        />
      ) : (
        <pre className={s.codePre}>
          <code>{block.mermaid_source}</code>
        </pre>
      )}
    </div>
  )
}
