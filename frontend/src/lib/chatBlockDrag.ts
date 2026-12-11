import { appendToQuickNote } from '../app/shell/RightUtilityRail'
import { tr, trf } from '../i18n'
import { toast } from '../ui/toast'

export const CHAT_BLOCK_DRAG_MIME = 'application/x-maieutor-block'
export const COACH_NOTE_INSERT_EVENT = 'mx:coach-note-insert'

export type ChatDraggableBlockKind =
  | 'mindmap'
  | 'mermaid'
  | 'html'
  | 'figure-explain'
  | 'table'
  | 'callout'
  | 'image'
  | 'question-set'
  | 'code'

export interface ChatDraggableBlock {
  kind: ChatDraggableBlockKind
  markdown: string
  title?: string
  label?: string
}

export const CHAT_BLOCK_LABELS: Record<ChatDraggableBlockKind, string> = {
  mindmap: '思维导图',
  mermaid: '流程图',
  html: '可视化卡片',
  'figure-explain': '图片拆解',
  table: '表格',
  callout: '重点卡片',
  image: '图片',
  'question-set': '自测题卡',
  code: '代码块',
}

export function blockDisplayLabel(block: Pick<ChatDraggableBlock, 'kind' | 'label'>): string {
  return block.label || tr(CHAT_BLOCK_LABELS[block.kind] ?? '内容块')
}

export function writeChatBlockDragData(dt: DataTransfer, block: ChatDraggableBlock): void {
  const payload: ChatDraggableBlock = {
    kind: block.kind,
    markdown: block.markdown.trim(),
    title: block.title?.trim() || undefined,
    label: blockDisplayLabel(block),
  }
  dt.effectAllowed = 'copy'
  try {
    dt.setData(CHAT_BLOCK_DRAG_MIME, JSON.stringify(payload))
  } catch {
    // Some restricted environments may disallow custom MIME types
  }
  dt.setData('text/plain', payload.markdown)
  if (typeof document !== 'undefined') {
    document.body.dataset.mxDraggingBlock = 'true'
  }
}

export function clearChatBlockDragState(): void {
  if (typeof document !== 'undefined') {
    delete document.body.dataset.mxDraggingBlock
  }
}

export function hasChatBlockDragData(dt: DataTransfer | null | undefined): boolean {
  if (!dt || !dt.types) return false
  return Array.from(dt.types).includes(CHAT_BLOCK_DRAG_MIME)
}

export function readChatBlockDragData(dt: DataTransfer | null | undefined): ChatDraggableBlock | null {
  if (!dt) return null
  try {
    const raw = dt.getData(CHAT_BLOCK_DRAG_MIME)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<ChatDraggableBlock>
    if (!parsed || typeof parsed.markdown !== 'string' || !parsed.markdown.trim()) return null
    const kind = (parsed.kind && parsed.kind in CHAT_BLOCK_LABELS ? parsed.kind : 'code') as ChatDraggableBlockKind
    return {
      kind,
      markdown: parsed.markdown.trim(),
      title: typeof parsed.title === 'string' && parsed.title.trim() ? parsed.title.trim() : undefined,
      label: typeof parsed.label === 'string' && parsed.label.trim() ? parsed.label.trim() : tr(CHAT_BLOCK_LABELS[kind]),
    }
  } catch {
    return null
  }
}

/**
 * Insert a rich block into the active Coach two-column notes panel (auto-opening it if closed).
 * When called outside CoachPage, falls back cleanly to the global Quick Note drawer.
 */
export function requestInsertBlockToNotes(block: ChatDraggableBlock): boolean {
  const markdown = block.markdown.trim()
  if (!markdown || typeof window === 'undefined') return false
  const payload: ChatDraggableBlock = {
    ...block,
    markdown,
    label: blockDisplayLabel(block),
  }
  const event = new CustomEvent<ChatDraggableBlock>(COACH_NOTE_INSERT_EVENT, {
    detail: payload,
    cancelable: true,
  })
  const notHandled = window.dispatchEvent(event)
  if (notHandled) {
    appendToQuickNote(payload.markdown, payload.title)
    toast.success(trf('已将「{0}」加入随手笔记', [payload.label || '']))
    return false
  }
  return true
}

export interface QuestionSetLike {
  title?: string
  intro?: string | null
  questions: Array<{
    prompt: string
    hint?: string | null
    options?: string[]
  }>
}

const LETTERS = ['A', 'B', 'C', 'D', 'E', 'F']

export function formatQuestionSetAsMarkdown(block: QuestionSetLike): string {
  const lines: string[] = []
  const heading = (block.title || '自测题卡').trim()
  lines.push(`> [!NOTE] ${heading}`)
  if (block.intro?.trim()) {
    lines.push(`> ${block.intro.trim()}`)
  }
  lines.push('')
  block.questions.forEach((q, idx) => {
    lines.push(`${idx + 1}. ${q.prompt.trim()}`)
    if (q.hint?.trim()) {
      lines.push(`   - 提示：${q.hint.trim()}`)
    }
    if (Array.isArray(q.options) && q.options.length > 0) {
      q.options.forEach((opt, oi) => {
        const prefix = LETTERS[oi] ? `${LETTERS[oi]}. ` : '- '
        lines.push(`   - ${prefix}${opt.trim()}`)
      })
    }
  })
  return lines.join('\n').trim()
}
