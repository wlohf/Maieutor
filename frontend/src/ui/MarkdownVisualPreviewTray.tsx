import { useMemo, useState } from 'react'
import { ChevronDown, ChevronRight, GitBranch } from 'lucide-react'
import { extractVisualMarkdownBlocks, replaceMindmapBlockInMarkdown } from '../lib/markdownVisuals'
import { RichVisualBlock } from './RichVisualBlock'
import s from './readingChrome.module.css'

/**
 * Interactive Mermaid / Mindmap live preview tray for Markdown editing surfaces
 * (ToastUI WYSIWYG editor does not natively render Mermaid diagrams).
 * Supports two-way graphical mindmap editing back into the Markdown draft.
 */
export function MarkdownVisualPreviewTray({
  markdown,
  onUpdateMarkdown,
  resolveImageSrc,
}: {
  markdown: string
  onUpdateMarkdown?: (nextMarkdown: string) => void
  resolveImageSrc?: (src: string) => string
}) {
  const blocks = useMemo(() => extractVisualMarkdownBlocks(markdown), [markdown])
  const [open, setOpen] = useState(true)

  if (blocks.length === 0) return null

  return (
    <section className={s.visualTray} aria-label="文档内 Mermaid 与思维导图预览">
      <button
        type="button"
        className={s.visualTrayHead}
        aria-expanded={open}
        onClick={() => setOpen(v => !v)}
      >
        <span className={s.visualTrayHeadLeft}>
          {open ? <ChevronDown size={14} strokeWidth={1.6} aria-hidden /> : <ChevronRight size={14} strokeWidth={1.6} aria-hidden />}
          <GitBranch size={14} strokeWidth={1.6} aria-hidden />
          <span>文档内图表与思维导图实时预览</span>
          <span className={s.visualTrayBadge}>{blocks.length}</span>
        </span>
        <span style={{ color: 'var(--mx-text-3)', fontWeight: 450 }}>
          {open ? '收起' : '展开'}
        </span>
      </button>
      {open && (
        <div className={s.visualTrayBody}>
          <p className={s.visualTrayHint}>
            编辑态下自动渲染 Mermaid 与思维导图；双击思维导图节点即可图形化修改并同步回正文。
          </p>
          {blocks.map(block => (
            <RichVisualBlock
              key={`${block.index}-${block.lang}`}
              lang={block.lang}
              code={block.code}
              kind="mermaid"
              autoPreview
              resolveImageSrc={resolveImageSrc}
              saveMindmapLabel="同步回正文"
              onSaveMindmap={
                onUpdateMarkdown
                  ? async (nextSource: string) => {
                      const replaced = replaceMindmapBlockInMarkdown(markdown, nextSource, block.code)
                      if (replaced !== null) onUpdateMarkdown(replaced)
                    }
                  : undefined
              }
            >
              <pre>{block.code}</pre>
            </RichVisualBlock>
          ))}
        </div>
      )}
    </section>
  )
}
