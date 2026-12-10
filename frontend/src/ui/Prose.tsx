import { createContext, memo, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { Image as ImageIcon } from 'lucide-react'
import ReactMarkdown, { type Components } from 'react-markdown'
import remarkGfm from 'remark-gfm'
import remarkMath from 'remark-math'
import rehypeHighlight from 'rehype-highlight'
import rehypeKatex from 'rehype-katex'
import 'katex/dist/katex.min.css'
import { cx } from './controls'
import { toast } from './toast'
import { classifyVisualBlock, extractCodeLanguage, RichVisualBlock } from './RichVisualBlock'
import { extractMaterialIdFromImageUrl, FigureExplainBlock } from './FigureExplainBlock'
import { ImageLightbox } from './ImageLightbox'
import { normalizeModelMarkdown } from './proseSanitize'
import s from './prose.module.css'

const FIGURE_EXPLAIN_LANGS = new Set(['figure-explain', 'image-breakdown'])

function CodeBlock({
  children,
  streaming,
  resolveImageSrc,
  onOpenMaterial,
  onSaveMindmap,
}: {
  children: ReactNode
  streaming?: boolean
  resolveImageSrc?: (src: string) => string
  onOpenMaterial?: (materialId: number) => void
  onSaveMindmap?: (nextSource: string) => Promise<void>
}) {
  const [copied, setCopied] = useState(false)
  const [expanded, setExpanded] = useState(false)
  const copyTimerRef = useRef<number | null>(null)
  const mountedRef = useRef(true)
  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current)
        copyTimerRef.current = null
      }
    }
  }, [])
  const text = extractText(children)
  const lang = extractCodeLanguage(children)
  if (FIGURE_EXPLAIN_LANGS.has(lang)) {
    return (
      <div data-no-recall-hotkeys="">
        <FigureExplainBlock
          code={text}
          streaming={streaming}
          resolveImageSrc={resolveImageSrc}
          onOpenMaterial={onOpenMaterial}
        />
      </div>
    )
  }
  const visual = classifyVisualBlock(lang, text)
  if (visual) {
    return (
      <RichVisualBlock
        lang={lang}
        code={text}
        kind={visual.kind}
        autoPreview={visual.autoPreview}
        streaming={streaming}
        resolveImageSrc={resolveImageSrc}
        onOpenMaterial={onOpenMaterial}
        onSaveMindmap={onSaveMindmap}
      >
        {children}
      </RichVisualBlock>
    )
  }
  const lineCount = text.trimEnd().split('\n').length
  return (
    <div className={s.editorialCode} data-no-recall-hotkeys="">
      <header className={s.editorialCodeBar}><span>{lang || 'code'}</span>
      <button
        type="button"
        className={s.codeCopy}
        onClick={() => {
          const writeText = navigator.clipboard?.writeText
          if (!writeText) {
            toast.error('复制失败，请手动选中代码复制')
            return
          }
          void writeText.call(navigator.clipboard, text).then(() => {
            if (!mountedRef.current) return
            setCopied(true)
            if (copyTimerRef.current !== null) {
              window.clearTimeout(copyTimerRef.current)
            }
            copyTimerRef.current = window.setTimeout(() => {
              copyTimerRef.current = null
              if (mountedRef.current) setCopied(false)
            }, 1400)
          }).catch(() => {
            toast.error('复制失败，请手动选中代码复制')
          })
        }}
      >
        {copied ? '已复制' : '复制'}
      </button>
      </header>
      <div className={s.editorialCodeScroll} data-collapsed={lineCount > 16 && !expanded && !streaming || undefined}>
        <span className={s.editorialLineNumbers} aria-hidden>{Array.from({ length: lineCount }, (_, i) => i + 1).join('\n')}</span>
        <pre>{children}</pre>
      </div>
      {lineCount > 16 && !streaming && <button type="button" className={s.editorialCodeMore} onClick={() => setExpanded(v => !v)} aria-expanded={expanded}>{expanded ? '收起代码' : `展开全部 ${lineCount} 行`}</button>}
    </div>
  )
}

function extractText(node: ReactNode): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(extractText).join('')
  if (node && typeof node === 'object' && 'props' in node) {
    return extractText((node as { props: { children?: ReactNode } }).props.children)
  }
  return ''
}

/**
 * Safe markdown renderer (raw HTML skipped) with GFM, math and code
 * highlighting. Links always open outside the app.
 */
interface MdastNode {
  type: string
  value?: string
  children?: MdastNode[]
}

const LEFTOVER_BOLD_RE = /\*\*([^*\r\n]+?)\*\*/g

/**
 * CommonMark rejects closing `**` when preceded by CJK/ASCII punctuation (e.g. `）`)
 * and immediately followed by a CJK character (e.g. `**马尔可夫决策过程（MDP）**用状态`).
 * Convert any leftover `**...**` spans inside plain text AST nodes into real `strong` nodes.
 */
function remarkCjkStrong() {
  const walk = (node: MdastNode) => {
    if (!node.children || node.type === 'code' || node.type === 'inlineCode' || node.type === 'math' || node.type === 'inlineMath') {
      return
    }
    const nextChildren: MdastNode[] = []
    for (const child of node.children) {
      if (child.type === 'text' && child.value && child.value.includes('**')) {
        const text = child.value
        let last = 0
        let matched = false
        LEFTOVER_BOLD_RE.lastIndex = 0
        let m: RegExpExecArray | null
        while ((m = LEFTOVER_BOLD_RE.exec(text)) !== null) {
          const inner = m[1]
          if (!inner.trim()) continue
          matched = true
          if (m.index > last) {
            nextChildren.push({ type: 'text', value: text.slice(last, m.index) })
          }
          nextChildren.push({ type: 'strong', children: [{ type: 'text', value: inner }] })
          last = m.index + m[0].length
        }
        if (matched) {
          if (last < text.length) {
            nextChildren.push({ type: 'text', value: text.slice(last) })
          }
          continue
        }
      }
      walk(child)
      nextChildren.push(child)
    }
    node.children = nextChildren
  }
  return (tree: MdastNode) => walk(tree)
}

const WIKI_IMAGE_RE = /!\[\[([^\]|\r\n]+?\.(?:png|jpe?g|gif|webp|svg))(?:\|([^\]\r\n]*))?\]\]/gi

function normalizeWikiImages(markdown: string): string {
  if (!markdown.includes('![[')) return markdown
  const lines = markdown.split('\n')
  let inFence = false
  return lines
    .map(line => {
      if (/^\s*```/.test(line)) {
        inFence = !inFence
        return line
      }
      if (inFence) return line
      return line.replace(WIKI_IMAGE_RE, (_full, target: string, alt?: string) => {
        const cleanTarget = target.trim()
        const cleanAlt = (alt ?? '').trim() || cleanTarget.split(/[\\/]/).pop() || ''
        return `![${cleanAlt}](<${cleanTarget}>)`
      })
    })
    .join('\n')
}

const IMAGE_ASSET_HREF_RE = /\.(?:svg|png|jpe?g|gif|webp)(?:[?#].*)?$/i
const EXTERNAL_OR_SPECIAL_HREF_RE = /^(?:https?:|mailto:|tel:|#|data:|blob:)/i

function ProseLink({
  href,
  children,
  resolveImageSrc,
  onOpenMaterial,
}: {
  href?: string
  children?: ReactNode
  resolveImageSrc?: (src: string) => string
  onOpenMaterial?: (materialId: number) => void
}) {
  const [lightboxOpen, setLightboxOpen] = useState(false)
  const [hoverPos, setHoverPos] = useState<{ left: number; top: number; placement: 'top' | 'bottom' } | null>(null)
  const linkRef = useRef<HTMLAnchorElement | null>(null)
  const hideTimerRef = useRef<number | null>(null)
  useEffect(() => () => {
    if (hideTimerRef.current !== null) window.clearTimeout(hideTimerRef.current)
  }, [])
  const rawHref = (href ?? '').trim()
  const isImageExt = Boolean(rawHref && IMAGE_ASSET_HREF_RE.test(rawHref))
  const isRelativeAsset = Boolean(
    rawHref && isImageExt && !EXTERNAL_OR_SPECIAL_HREF_RE.test(rawHref) && !rawHref.startsWith('/api/'),
  )
  const resolvedHref = isRelativeAsset && resolveImageSrc ? resolveImageSrc(rawHref) : rawHref
  const isLocalApiImage = Boolean(
    resolvedHref &&
      (resolvedHref.startsWith('/api/materials/') || resolvedHref.startsWith('/api/uploads/')) &&
      (isImageExt || /\/api\/materials\/\d+\/file(?:[?#].*)?$/i.test(resolvedHref)),
  )

  if (!isLocalApiImage) {
    return (
      <a href={resolvedHref || href} target="_blank" rel="noreferrer noopener">
        {children}
      </a>
    )
  }

  const label = extractText(children).trim() || '原图预览'
  const materialId = extractMaterialIdFromImageUrl(resolvedHref)

  const showHoverPreview = () => {
    if (hideTimerRef.current !== null) {
      window.clearTimeout(hideTimerRef.current)
      hideTimerRef.current = null
    }
    const el = linkRef.current
    if (!el || typeof window === 'undefined') return
    const rect = el.getBoundingClientRect()
    const cardWidth = 320
    const cardHeight = 230
    const margin = 12
    const left = Math.max(
      margin + cardWidth / 2,
      Math.min(window.innerWidth - margin - cardWidth / 2, rect.left + rect.width / 2),
    )
    const canPlaceAbove = rect.top >= cardHeight + margin + 8
    const placement: 'top' | 'bottom' = canPlaceAbove ? 'top' : 'bottom'
    const top = canPlaceAbove ? rect.top - 8 : rect.bottom + 8
    setHoverPos({ left, top, placement })
  }

  const scheduleHidePreview = () => {
    if (hideTimerRef.current !== null) window.clearTimeout(hideTimerRef.current)
    hideTimerRef.current = window.setTimeout(() => {
      hideTimerRef.current = null
      setHoverPos(null)
    }, 120)
  }

  return (
    <>
      <a
        ref={linkRef}
        href={resolvedHref}
        className={s.figureRefLink}
        target="_blank"
        rel="noreferrer noopener"
        onMouseEnter={showHoverPreview}
        onMouseLeave={scheduleHidePreview}
        onFocus={showHoverPreview}
        onBlur={scheduleHidePreview}
        onClick={event => {
          if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) {
            return
          }
          event.preventDefault()
          setHoverPos(null)
          setLightboxOpen(true)
        }}
      >
        <ImageIcon size={12} className={s.figureRefIcon} aria-hidden />
        <span>{children}</span>
      </a>
      {hoverPos && typeof document !== 'undefined' && createPortal(
        <div
          className={s.figureHoverCard}
          data-placement={hoverPos.placement}
          style={{ left: hoverPos.left, top: hoverPos.top }}
          role="button"
          tabIndex={0}
          aria-label={`查看大图：${label}`}
          onMouseEnter={showHoverPreview}
          onMouseLeave={scheduleHidePreview}
          onClick={() => {
            setHoverPos(null)
            setLightboxOpen(true)
          }}
          onKeyDown={e => {
            if (e.key === 'Enter' || e.key === ' ') {
              e.preventDefault()
              setHoverPos(null)
              setLightboxOpen(true)
            }
          }}
        >
          <img src={resolvedHref} alt={label} className={s.figureHoverImg} />
          <div className={s.figureHoverFoot}>
            <span className={s.figureHoverLabel}>{label}</span>
            <span className={s.figureHoverHint}>点击查看大图</span>
          </div>
        </div>,
        document.body,
      )}
      <ImageLightbox
        open={lightboxOpen}
        src={resolvedHref}
        alt={label}
        caption={label}
        materialId={materialId}
        onOpenMaterial={onOpenMaterial}
        onClose={() => setLightboxOpen(false)}
      />
    </>
  )
}

function isMeaningfulCaption(alt?: string): boolean {
  const clean = (alt ?? '').trim()
  if (!clean || clean.length > 140) return false
  if (/^(?:image|img|screenshot|pasted image|微信图片|图片)[\s_-]*\d*(?:\.[a-z0-9]+)?$/i.test(clean)) return false
  if (/\.(?:png|jpe?g|gif|webp|svg)$/i.test(clean) && !clean.includes(' ')) return false
  return true
}

function ProseImage({
  src,
  alt,
  resolveImageSrc,
  onOpenMaterial,
}: {
  src?: string
  alt?: string
  resolveImageSrc?: (src: string) => string
  onOpenMaterial?: (materialId: number) => void
}) {
  const resolved = src ? (resolveImageSrc ? resolveImageSrc(src) : src) : ''
  const [failed, setFailed] = useState(false)
  const [lightboxOpen, setLightboxOpen] = useState(false)
  useEffect(() => {
    setFailed(false)
    setLightboxOpen(false)
  }, [resolved])
  if (!resolved || failed) {
    return (
      <span className={s.imgFallback}>
        {alt || '图片未随文档一并上传'}
      </span>
    )
  }
  const materialId = extractMaterialIdFromImageUrl(resolved)
  const showCaption = isMeaningfulCaption(alt)
  return (
    <span className={s.imgWrap}>
      <img
        src={resolved}
        alt={alt ?? ''}
        loading="lazy"
        className={s.imgInteractive}
        title="点击放大查看原图"
        onClick={() => setLightboxOpen(true)}
        onError={() => setFailed(true)}
      />
      {showCaption && <span className={s.imgCaption}>{alt}</span>}
      <ImageLightbox
        open={lightboxOpen}
        src={resolved}
        alt={alt}
        caption={showCaption ? alt : undefined}
        materialId={materialId}
        onOpenMaterial={onOpenMaterial}
        onClose={() => setLightboxOpen(false)}
      />
    </span>
  )
}

const REMARK_PLUGINS = [remarkGfm, remarkMath, remarkCjkStrong]
const REHYPE_PLUGINS_FULL = [rehypeHighlight, rehypeKatex]
const REHYPE_PLUGINS_STREAMING = [rehypeKatex]

interface ProseContextValue {
  streaming?: boolean
  resolveImageSrc?: (src: string) => string
  onOpenMaterial?: (materialId: number) => void
  onSaveMindmap?: (nextSource: string) => Promise<void>
}

const ProseContext = createContext<ProseContextValue>({})

function ProseLinkSlot({ href, children }: { href?: string; children?: ReactNode }) {
  const { resolveImageSrc, onOpenMaterial } = useContext(ProseContext)
  return (
    <ProseLink
      href={href}
      resolveImageSrc={resolveImageSrc}
      onOpenMaterial={onOpenMaterial}
    >
      {children}
    </ProseLink>
  )
}

function ProseImageSlot({ src, alt }: { src?: string; alt?: string }) {
  const { resolveImageSrc, onOpenMaterial } = useContext(ProseContext)
  return (
    <ProseImage
      src={src}
      alt={alt}
      resolveImageSrc={resolveImageSrc}
      onOpenMaterial={onOpenMaterial}
    />
  )
}

function ProsePreSlot({ children }: { children?: ReactNode }) {
  const { streaming, resolveImageSrc, onOpenMaterial, onSaveMindmap } = useContext(ProseContext)
  return (
    <CodeBlock
      streaming={streaming}
      resolveImageSrc={resolveImageSrc}
      onOpenMaterial={onOpenMaterial}
      onSaveMindmap={onSaveMindmap}
    >
      {children}
    </CodeBlock>
  )
}

function ProseTableSlot({ children, ...rest }: { children?: ReactNode }) {
  return (
    <div className={s.tableWrap}>
      <table {...rest}>{children}</table>
    </div>
  )
}

// Stable module-level component map so streaming updates or parent callback churn never
// change component identities and unmount/remount heavy children like MindmapCanvas.
const PROSE_COMPONENTS: Components = {
  a: ProseLinkSlot,
  img: ProseImageSlot,
  pre: ProsePreSlot,
  table: ProseTableSlot,
}

export const Prose = memo(function Prose({
  children,
  streaming,
  className,
  resolveImageSrc,
  onOpenMaterial,
  onSaveMindmap,
}: {
  children: string
  streaming?: boolean
  className?: string
  resolveImageSrc?: (src: string) => string
  onOpenMaterial?: (materialId: number) => void
  onSaveMindmap?: (nextSource: string) => Promise<void>
}) {
  const normalized = useMemo(
    () => normalizeModelMarkdown(resolveImageSrc ? normalizeWikiImages(children) : children),
    [children, resolveImageSrc],
  )
  const proseCtx = useMemo(
    () => ({ streaming, resolveImageSrc, onOpenMaterial, onSaveMindmap }),
    [onOpenMaterial, onSaveMindmap, resolveImageSrc, streaming],
  )
  return (
    <div className={cx(s.prose, className)}>
      <ProseContext.Provider value={proseCtx}>
        <ReactMarkdown
          remarkPlugins={REMARK_PLUGINS}
          rehypePlugins={streaming ? REHYPE_PLUGINS_STREAMING : REHYPE_PLUGINS_FULL}
          skipHtml
          components={PROSE_COMPONENTS}
        >
          {normalized}
        </ReactMarkdown>
      </ProseContext.Provider>
      {streaming && <span className={s.caret} aria-hidden />}
    </div>
  )
})
