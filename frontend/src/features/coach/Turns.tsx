import { memo, useCallback, useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from 'react'
import { useShell } from '../../app/shell/shellStore'
import { tr, trf } from '../../i18n'
import { useNavigate } from 'react-router-dom'
import { Brain, Check, Copy, FileInput, FileText, GitBranch, Globe, Library, Loader2, MessageCircleQuestion, MoreHorizontal, NotebookPen, Pencil, RefreshCw, Sparkles, X } from 'lucide-react'
import { ActionStrip, BrandMark, Button, IconButton, Menu, Textarea, toast, type MenuEntry } from '../../ui'
import { Prose } from '../../ui/Prose'
import { materialAssetUrl } from '../../services/materialApi'
import type { ChatMessage } from '../../services/chatApi'
import type { TurnContext } from './useChatController'
import s from './coach.module.css'
import timelineStyles from './executionTimeline.module.css'
import { ThinkingStep, TurnProcess } from './TurnProcess'
import { MemoryChips } from './MemoryChips'
import { QuestionSetCard, readQuestionSets } from './QuestionSetCard'
import { MindmapBlockCard, readMindmapBlocks } from './MindmapBlockCard'
import { appendToQuickNote } from '../../app/shell/RightUtilityRail'
import { ActionDraftCards } from './ActionDraftCards'
import { PracticeFeedback, type CoachPracticeFeedback } from './PracticeFeedback'
import type { SelectionTarget } from './SelectionPopover'
import type { MemoryEvent, ChatActionDraft } from '../../services/chatApi'
import { getStoredChatModelSelection } from './chatModelOptions'

export interface CoachSelectionTarget extends SelectionTarget {
  turnIndex?: number
}

function closestCoachProseBody(node: Node | null, root: HTMLElement): HTMLElement | null {
  const el = node instanceof HTMLElement ? node : node?.parentElement ?? null
  const found = el?.closest<HTMLElement>('[data-coach-prose-body="true"]') ?? null
  return found && root.contains(found) ? found : null
}

/**
 * Single-instance document selection listener scoped to a coach message list container.
 * Avoids O(N) per-turn global listeners and computes viewport-fixed coordinates for the
 * portaled SelectionPopover.
 */
export function useCoachTurnSelection(
  containerRef: RefObject<HTMLElement | null>,
  enabled: boolean,
): { target: CoachSelectionTarget | null; dismiss: () => void } {
  const [target, setTarget] = useState<CoachSelectionTarget | null>(null)
  const dismiss = useCallback(() => setTarget(null), [])

  useEffect(() => {
    if (!enabled) {
      setTarget(null)
      return
    }
    let raf = 0
    const evaluate = () => {
      const container = containerRef.current
      if (!container) return
      const sel = window.getSelection()
      if (!sel || sel.isCollapsed || sel.rangeCount === 0) {
        setTarget(null)
        return
      }
      const rawRange = sel.getRangeAt(0)
      const startBody = closestCoachProseBody(rawRange.startContainer, container)
      const endBody = closestCoachProseBody(rawRange.endContainer, container)
      const body = startBody ?? endBody
      if (!body) {
        setTarget(null)
        return
      }
      const startIn = body.contains(rawRange.startContainer)
      const endIn = body.contains(rawRange.endContainer)
      let targetRange = rawRange
      if (!startIn || !endIn) {
        const clamped = rawRange.cloneRange()
        if (!startIn && body.firstChild) clamped.setStartBefore(body.firstChild)
        if (!endIn && body.lastChild) clamped.setEndAfter(body.lastChild)
        targetRange = clamped
      }
      const raw = targetRange.toString().replace(/\s+/g, ' ').trim()
      if (raw.length < 2 || raw.length > 1500) {
        setTarget(null)
        return
      }
      let rangeRect = targetRange.getBoundingClientRect()
      if (rangeRect.width === 0 && rangeRect.height === 0) {
        const rects = targetRange.getClientRects()
        if (!rects.length) return
        rangeRect = rects[0]
      }

      const scroller = container.closest('[class*="scroller"]')
      const minVisibleTop = scroller ? Math.max(8, scroller.getBoundingClientRect().top + 10) : 64
      const capsuleHeight = 44
      const gap = 10
      const canPlaceAbove = rangeRect.top - minVisibleTop >= capsuleHeight + gap
      const placement: 'top' | 'bottom' = canPlaceAbove ? 'top' : 'bottom'
      const top = canPlaceAbove
        ? rangeRect.top - capsuleHeight - gap
        : rangeRect.bottom + gap
      const left = rangeRect.left + rangeRect.width / 2
      const term = raw.length <= 36 ? raw : `${raw.slice(0, 36)}…`
      const rawIndex = body.dataset.turnIndex
      const parsedIndex = rawIndex !== undefined ? Number(rawIndex) : NaN
      const turnIndex = Number.isInteger(parsedIndex) ? parsedIndex : undefined
      setTarget({ text: raw, term, top, left, placement, turnIndex })
    }

    const schedule = (event: Event) => {
      const node = event.target as HTMLElement | null
      if (node?.closest?.('[data-side-pick-popover]')) return
      if (event.type === 'keyup') {
        const key = (event as KeyboardEvent).key
        if (key === 'Escape') return
        if (node && ['INPUT', 'TEXTAREA'].includes(node.tagName)) return
      }
      window.cancelAnimationFrame(raf)
      raf = window.requestAnimationFrame(evaluate)
    }

    document.addEventListener('mouseup', schedule)
    document.addEventListener('touchend', schedule)
    document.addEventListener('keyup', schedule)
    return () => {
      window.cancelAnimationFrame(raf)
      document.removeEventListener('mouseup', schedule)
      document.removeEventListener('touchend', schedule)
      document.removeEventListener('keyup', schedule)
    }
  }, [containerRef, enabled])

  return { target, dismiss }
}

function imageSrc(img: string) {
  return img.startsWith('data:') ? img : `data:image/png;base64,${img}`
}

interface UserSegment {
  kind: 'quote' | 'text'
  text: string
}

/** Parse leading `> ` Markdown quote blocks paired with user follow-up comments. */
function parseUserSegments(content: string): UserSegment[] | null {
  if (!content.includes('> ')) return null
  const lines = content.split('\n')
  const segments: UserSegment[] = []
  let hasQuote = false
  let i = 0
  while (i < lines.length) {
    if (lines[i].startsWith('> ') || lines[i] === '>') {
      hasQuote = true
      const quoted: string[] = []
      while (i < lines.length && (lines[i].startsWith('> ') || lines[i] === '>')) {
        quoted.push(lines[i].startsWith('> ') ? lines[i].slice(2) : '')
        i += 1
      }
      const text = quoted.join('\n').trim()
      if (text) segments.push({ kind: 'quote', text })
      while (i < lines.length && lines[i].trim() === '') i += 1
    } else {
      const plain: string[] = []
      while (i < lines.length && !lines[i].startsWith('> ') && lines[i] !== '>') {
        plain.push(lines[i])
        i += 1
      }
      const text = plain.join('\n').trim()
      if (text) segments.push({ kind: 'text', text })
    }
  }
  return hasQuote && segments.length > 0 ? segments : null
}

export const UserTurn = memo(function UserTurn({
  message,
  onEdit,
  disabled,
  highlighted,
}: {
  message: ChatMessage
  onEdit?: (next: string) => void
  disabled?: boolean
  highlighted?: boolean
}) {
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState(message.content)
  const segments = useMemo(() => parseUserSegments(message.content), [message.content])
  const submit = () => {
    const next = draft.trim()
    setEditing(false)
    if (next && next !== message.content) onEdit?.(next)
  }
  if (editing) {
    return (
      <div className={s.turnUser}>
        <div className={s.editBox}>
          <Textarea
            autoGrow
            autoFocus
            value={draft}
            onChange={e => setDraft(e.target.value)}
            aria-label="编辑消息"
            onKeyDown={e => {
              if (e.key === 'Escape') {
                e.preventDefault()
                setDraft(message.content)
                setEditing(false)
              }
              if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) submit()
            }}
          />
          <div className={s.editActions}>
            <Button size="sm" variant="ghost" onClick={() => setEditing(false)}>
              取消
            </Button>
            <Button size="sm" variant="primary" onClick={submit}>
              从这里重新提问
            </Button>
          </div>
        </div>
      </div>
    )
  }
  return (
    <div
      className={s.turnUser}
      data-message-id={message.id ?? undefined}
      data-highlighted={highlighted ? 'true' : undefined}
    >
      <div className={s.userCard}>
        {message.image_data && message.image_data.length > 0 && (
          <div className={s.userImages}>
            {message.image_data.map((img, i) => (
              <img key={i} src={imageSrc(img)} alt={`附图 ${i + 1}`} />
            ))}
          </div>
        )}
        {segments ? (
          <div className={s.userSegments}>
            {segments.map((seg, idx) =>
              seg.kind === 'quote' ? (
                <blockquote key={idx} className={s.userQuoteBlock}>
                  {seg.text}
                </blockquote>
              ) : (
                <p key={idx} className={s.userCommentBlock}>
                  {seg.text}
                </p>
              ),
            )}
          </div>
        ) : (
          message.content
        )}
        {onEdit && !disabled && (
          <span className={s.userTools}>
            <IconButton
              label="编辑并从这里重新提问"
              size="sm"
              onClick={() => {
                setDraft(message.content)
                setEditing(true)
              }}
            >
              <Pencil />
            </IconButton>
          </span>
        )}
      </div>
    </div>
  )
})

export const CoachTurn = memo(function CoachTurn({
  content,
  streaming,
  status,
  runId,
  conversationId,
  messageId,
  highlighted,
  turnIndex,
  last,
  context,
  memoryEvents,
  practiceFeedback,
  drafts,
  failure,
  failureProvider,
  failureModel,
  onRegenerate,
  onBranch,
  onQuote,
  onSideAsk,
  onOpenMaterial,
  onImportRoadmap,
  onOpenRoadmapDraft,
  onConnectAI,
  onResumed,
  onSaveMindmap,
  onSettleSession,
  settlingSession,
  unsettledCount,
  questionSets,
}: {
  content: string
  streaming?: boolean
  status?: ChatMessage['status']
  failure?: string
  failureProvider?: string
  failureModel?: string
  runId?: string
  conversationId?: number | null
  messageId?: number | null
  highlighted?: boolean
  turnIndex?: number
  last?: boolean
  context?: TurnContext
  memoryEvents?: MemoryEvent[]
  practiceFeedback?: CoachPracticeFeedback[]
  drafts?: ChatActionDraft[]
  onRegenerate?: () => void
  onBranch?: () => void
  onQuote?: () => void
  onComment?: (term: string, sourceExcerpt: string) => void
  onAddToNote?: (selectedText: string) => void
  onSideAsk?: (term: string, sourceExcerpt: string) => void
  onOpenMaterial?: (materialId: number, page?: number) => void
  onImportRoadmap?: () => void
  onOpenRoadmapDraft?: (path: string) => void
  onConnectAI?: () => void
  onResumed?: () => void | Promise<void>
  onSaveMindmap?: (nextSource: string) => Promise<void>
  onSettleSession?: () => void
  settlingSession?: boolean
  unsettledCount?: number
  questionSets?: { userId: number; messageId: number; blocks: unknown; onAppend: (text: string, source: string) => boolean }
}) {
  const [copied, setCopied] = useState(false)
  const copyTimerRef = useRef<number | null>(null)
  useEffect(() => () => {
    if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current)
  }, [])
  const draftPreviewPath = content.match(/\/roadmap\?goal_id=\d+&draft=\d+/)?.[0] ?? null
  const needsAI = status === 'needs_ai'
  const showImportRoadmap = Boolean(
    onImportRoadmap && /(?:["']stages["']\s*:|^#{1,2}\s*(?:阶段|S\d|Stage))/im.test(content),
  )
  const overflowItems = useMemo<MenuEntry[]>(() => {
    const items: MenuEntry[] = []
    if (onSettleSession) {
      items.push({
        key: 'settleSession',
        label: settlingSession
          ? tr('正在整理本节小结…')
          : unsettledCount && unsettledCount > 0
            ? trf('本节学完了 · 生成小结（{0} 条待整理）', [unsettledCount])
            : tr('本节学完了 · 生成小结'),
        icon: <Sparkles aria-hidden />,
        disabled: Boolean(settlingSession),
        onSelect: onSettleSession,
      })
      items.push({ key: 'settleSessionSep', type: 'separator' })
    }
    if (onSideAsk) {
      items.push({
        key: 'sideAsk',
        label: tr('整段临时追问'),
        icon: <MessageCircleQuestion aria-hidden />,
        onSelect: () => {
          const firstLine = content.split(/\r?\n/).map(l => l.replace(/^[#*\-\s>`]+/, '').trim()).find(Boolean) || tr('概念追问')
          onSideAsk(firstLine.slice(0, 40), content.slice(0, 900))
        },
      })
    }
    if (content.trim()) {
      items.push({
        key: 'quickNote',
        label: tr('追加到随手笔记'),
        icon: <NotebookPen aria-hidden />,
        onSelect: () => appendToQuickNote(content),
      })
    }
    if (onBranch) {
      items.push({
        key: 'branch',
        label: tr('从这里新开分支'),
        icon: <GitBranch aria-hidden />,
        onSelect: onBranch,
      })
    }
    if (showImportRoadmap && onImportRoadmap) {
      items.push({
        key: 'importRoadmap',
        label: tr('导入路线画布'),
        icon: <FileInput aria-hidden />,
        onSelect: onImportRoadmap,
      })
    }
    return items
  }, [content, onBranch, onImportRoadmap, onSettleSession, onSideAsk, settlingSession, showImportRoadmap, unsettledCount])
  const timeline = context?.timeline?.length ? context.timeline : null
  const hasInterleavedTimeline = Boolean(timeline && timeline.some(item => item.type === 'tools' || item.type === 'thinking'))
  const blocks = !streaming && questionSets && conversationId ? readQuestionSets(questionSets.blocks) : []
  const mindmapBlocks = !streaming && questionSets ? readMindmapBlocks(questionSets.blocks) : []
  const standaloneQuestionSet = blocks.length > 0 && !runId && !hasInterleavedTimeline && blocks.every(b => b.source_refs.length > 0)
  const incomplete = !streaming && !needsAI && (status === 'interrupted' || status === 'streaming')
  const lastToolsIdx = timeline ? timeline.map(item => item.type).lastIndexOf('tools') : -1
  const lastTimelineItem = timeline ? timeline[timeline.length - 1] : null
  const waitingAfterTools = Boolean(
    streaming
    && lastTimelineItem?.type === 'tools'
    && lastTimelineItem.steps.length > 0
    && lastTimelineItem.steps.every(step => step.status && !['running', 'started'].includes(step.status)),
  )
  const hasLegacyProcess = Boolean(
    !hasInterleavedTimeline
    && context
    && ((context.process?.length ?? 0) > 0 || !!context.stopReason || !!context.execution?.needsConfirmation
      || (!!streaming && context.execution?.phase === 'tool_execution')),
  )
  const singleMaterialId = context?.materials?.length === 1 ? context.materials[0].id : null
  const resolveCoachImageSrc = useMemo(
    () => (singleMaterialId != null ? (src: string) => materialAssetUrl(singleMaterialId, src) : undefined),
    [singleMaterialId],
  )
  const openCitedMaterial = useCallback(
    (materialId: number) => {
      onOpenMaterial?.(materialId)
    },
    [onOpenMaterial],
  )
  return (
    <div
      className={s.turnCoach}
      data-last={last || undefined}
      data-message-id={messageId ?? undefined}
      data-highlighted={highlighted ? 'true' : undefined}
    >
      <span className={s.seal} aria-hidden>
        <BrandMark size={15} />
      </span>
      <div className={s.coachBody}>
        {needsAI ? (
          <div role="alert" style={{ display: 'grid', gap: 8, padding: 12 }}>
            <strong>需要先连接 AI</strong>
            <p>教练需要你自己的 API Key。连接后可以重新发送这条问题。</p>
            <div><Button size="sm" onClick={onConnectAI}>粘贴 Key 连接</Button></div>
          </div>
        ) : standaloneQuestionSet && questionSets && conversationId ? (
          blocks.map(block => (
            <QuestionSetCard key={`${questionSets.userId}:${conversationId}:${questionSets.messageId}:${block.block_id}`}
              block={block} userId={questionSets.userId} conversationId={conversationId}
              messageId={questionSets.messageId} onAppend={questionSets.onAppend} />
          ))
        ) : hasInterleavedTimeline && timeline ? (
          <div className={s.proseWrap}>
            <div data-coach-prose-body={!streaming ? 'true' : undefined} data-turn-index={turnIndex}>
              {timeline.map((item, idx) => {
                const prev = idx > 0 ? timeline[idx - 1] : null
                if (item.type === 'thinking') {
                  return (
                    <ThinkingStep
                      key={item.id}
                      text={item.text}
                      active={!!streaming && item.status === 'running'}
                    />
                  )
                }
                if (item.type === 'tools') {
                  const isLastTools = idx === lastToolsIdx
                  return (
                    <TurnProcess
                      key={item.id}
                      compact
                      steps={item.steps}
                      stopReason={isLastTools ? context?.stopReason : undefined}
                      active={!!streaming}
                      execution={isLastTools ? context?.execution : undefined}
                      status={status}
                      runId={isLastTools ? runId : undefined}
                      conversationId={isLastTools ? conversationId : undefined}
                      onResumed={isLastTools ? onResumed : undefined}
                    />
                  )
                }
                return (
                  <div key={item.id}>
                    {prev && (prev.type === 'tools' || prev.type === 'thinking') && (
                      <div className={timelineStyles.segmentDivider} aria-hidden />
                    )}
                    <Prose
                      streaming={!!streaming && idx === timeline.length - 1}
                      resolveImageSrc={resolveCoachImageSrc}
                      onOpenMaterial={onOpenMaterial ? openCitedMaterial : undefined}
                      onSaveMindmap={onSaveMindmap}
                    >
                      {item.text}
                    </Prose>
                  </div>
                )
              })}
              {waitingAfterTools && (
                <span className={s.thinking} role="status">
                  <Loader2 size={14} className={s.spinIcon} aria-hidden />
                  正在整理回复…
                </span>
              )}
            </div>
          </div>
        ) : (
          <>
            {hasLegacyProcess && context && (
              <TurnProcess
                steps={context.process || []}
                stopReason={context.stopReason}
                active={!!streaming}
                execution={context.execution}
                status={status}
                runId={runId}
                conversationId={conversationId}
                onResumed={onResumed}
              />
            )}
            {content ? (
              <div className={s.proseWrap}>
                <div data-coach-prose-body={!streaming ? 'true' : undefined} data-turn-index={turnIndex}>
                  <Prose
                    streaming={streaming}
                    resolveImageSrc={resolveCoachImageSrc}
                    onOpenMaterial={onOpenMaterial ? openCitedMaterial : undefined}
                    onSaveMindmap={onSaveMindmap}
                  >
                    {content}
                  </Prose>
                </div>
              </div>
            ) : incomplete ? <p>这次回复未能生成正文。</p> : !hasLegacyProcess ? (
              <span className={s.thinking} role="status">
                <Loader2 size={14} className={s.spinIcon} aria-hidden />
                正在思考…
              </span>
            ) : null}
          </>
        )}
        {incomplete && failure && (
          <div className={s.failure}>
            <p role="alert">
              {failure}
              {failureModel && <span className={s.failureModel}> · {failureModel}</span>}
            </p>
            <div className={s.failureActions}>
              <Button size="sm" variant="soft" onClick={() => {
                const currentSelection = getStoredChatModelSelection()
                useShell.getState().openAISettings({
                  providerName: failureProvider ?? currentSelection.providerName ?? null,
                  model: failureModel ?? currentSelection.model ?? null,
                  scenario: 'chat_main',
                  title: tr('教练对话'),
                })
              }}>{tr('检查模型设置')}</Button>
              {onRegenerate && <Button size="sm" variant="ghost" onClick={onRegenerate}>{tr('重新尝试')}</Button>}
            </div>
          </div>
        )}
        {incomplete && (!failure || content) && <p className={s.incomplete} role="status">未完成的回复 · 已保留收到的内容，可以重新生成。</p>}
        {streaming && !!(context?.pendingSteers?.length || context?.appliedSteers?.length) && (
          <div className={s.steerNotices} role="status" aria-live="polite">
            {context?.pendingSteers?.map((msg, idx) => (
              <div key={`pending-${idx}`} className={s.steerNotice} data-state="pending">
                <span>已插队纠偏，等待当前步骤完成：</span>
                <strong>{msg}</strong>
              </div>
            ))}
            {context?.appliedSteers?.map((msg, idx) => (
              <div key={`applied-${idx}`} className={s.steerNotice} data-state="applied">
                <span>已实时接入纠偏：</span>
                <strong>{msg}</strong>
              </div>
            ))}
          </div>
        )}
        {context && !streaming && <Consulted context={context} content={content} onOpenMaterial={onOpenMaterial} />}
        {!streaming && mindmapBlocks.length > 0 && (
          mindmapBlocks.map(block => (
            <MindmapBlockCard
              key={`mm:${block.block_id}`}
              block={block}
              resolveImageSrc={resolveCoachImageSrc}
              onOpenMaterial={onOpenMaterial ? openCitedMaterial : undefined}
              onSaveMindmap={onSaveMindmap}
            />
          ))
        )}
        {!streaming && !standaloneQuestionSet && blocks.length > 0 && questionSets && conversationId && (
          blocks.map(block => (
            <QuestionSetCard key={`${questionSets.userId}:${conversationId}:${questionSets.messageId}:${block.block_id}`}
              block={block} userId={questionSets.userId} conversationId={conversationId}
              messageId={questionSets.messageId} onAppend={questionSets.onAppend} />
          ))
        )}
        {!streaming && !!practiceFeedback?.length && <PracticeFeedback records={practiceFeedback} />}
        {!streaming && !!memoryEvents?.length && <MemoryChips events={memoryEvents} />}
        {!!(drafts?.length || context?.drafts?.length) && <ActionDraftCards drafts={drafts?.length ? drafts : context!.drafts} />}
        {!streaming && draftPreviewPath && onOpenRoadmapDraft && (
          <div className={s.roadmapDraftStrip}>
            <ActionStrip
              tone="evidence"
              icon={<FileInput size={16} />}
              title={tr('检查 AI 修改的路线草案')}
              detail={tr('校对后再决定是否应用到正式路线，当前路线未变动')}
              onClick={() => onOpenRoadmapDraft(draftPreviewPath)}
            />
          </div>
        )}
        {!streaming && (content || incomplete) && (
          <div className={s.coachTools} role="toolbar" aria-label={tr('回复操作')}>
            <IconButton
              label={copied ? tr('已复制') : tr('复制')}
              size="sm"
              className={s.toolBtn}
              data-copied={copied || undefined}
              onClick={() => {
                void navigator.clipboard?.writeText(content).then(() => {
                  setCopied(true)
                  if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current)
                  copyTimerRef.current = window.setTimeout(() => {
                    setCopied(false)
                    copyTimerRef.current = null
                  }, 1600)
                })
              }}
            >
              <span className={s.copyMorph} data-copied={copied || undefined} aria-hidden="true">
                <Copy className={s.copyIcon} />
                <Check className={s.checkIcon} />
              </span>
            </IconButton>
            {onQuote && (
              <IconButton label={tr('摘录到笔记')} size="sm" className={s.toolBtn} onClick={onQuote}>
                <NotebookPen />
              </IconButton>
            )}
            {onRegenerate && !failure && (
              <IconButton label={tr('重新生成')} size="sm" className={s.toolBtn} onClick={onRegenerate}>
                <RefreshCw />
              </IconButton>
            )}
            {overflowItems.length > 0 && (
              <Menu
                align="start"
                side="top"
                items={overflowItems}
                trigger={
                  <IconButton
                    label={tr('更多回复操作')}
                    title={tr('更多回复操作')}
                    size="sm"
                    className={s.toolBtn}
                    noTooltip
                  >
                    <MoreHorizontal />
                  </IconButton>
                }
              />
            )}
            {settlingSession && (
              <span className={s.settlingInline} role="status">
                <Loader2 size={12} className={s.spinIcon} aria-hidden />
                {tr('正在生成小结…')}
              </span>
            )}
          </div>
        )}
      </div>
    </div>
  )
})

function extractCitedPages(content: string): number[] {
  const pages: number[] = []
  const seen = new Set<number>()
  for (const m of content.matchAll(/(?:\[P\.(\d{1,5})\]|第\s*(\d{1,5})\s*页)/gi)) {
    const num = Number(m[1] || m[2])
    if (Number.isInteger(num) && num >= 1 && num <= 20000 && !seen.has(num)) {
      seen.add(num)
      pages.push(num)
      if (pages.length >= 5) break
    }
  }
  return pages
}

const CONSULTED_PREVIEW_LIMIT = 3

function Consulted({
  context,
  content,
  onOpenMaterial,
}: {
  context: TurnContext
  content?: string
  onOpenMaterial?: (materialId: number, page?: number) => void
}) {
  const navigate = useNavigate()
  const [expanded, setExpanded] = useState(false)
  const replyPages = content ? extractCitedPages(content) : []

  const items: Array<{ key: string; node: ReactNode }> = []
  for (const m of context.materials) {
    const mergedPages = Array.from(new Set([...(m.pages ?? []), ...(context.materials.length === 1 ? replyPages : [])])).slice(0, 5)
    items.push({
      key: `m${m.id}`,
      node: (
        <span key={`m${m.id}`} className={s.srcGroup}>
          <button
            type="button"
            className={s.srcChip}
            onClick={() => (onOpenMaterial ? onOpenMaterial(m.id, mergedPages[0]) : navigate(`/materials?id=${m.id}`))}
            title={m.title}
          >
            <Library aria-hidden />
            <span>{m.title}</span>
          </button>
          {mergedPages.map(page => (
            <button
              key={`m${m.id}-p${page}`}
              type="button"
              className={s.pageChip}
              title={tr('打开右侧精读定位到该页')}
              onClick={() => (onOpenMaterial ? onOpenMaterial(m.id, page) : navigate(`/?material_id=${m.id}&reader=1`))}
            >
              P.{page}
            </button>
          ))}
        </span>
      ),
    })
  }
  for (const n of context.notes.slice(0, 4)) {
    items.push({
      key: `n${n.id}`,
      node: (
        <button key={`n${n.id}`} type="button" className={s.srcChip} onClick={() => navigate('/notes')} title={n.excerpt}>
          <FileText aria-hidden />
          <span>{n.title}</span>
        </button>
      ),
    })
  }
  for (const m of context.memories.slice(0, 3)) {
    items.push({
      key: `r${m.id}`,
      node: (
        <button key={`r${m.id}`} type="button" className={s.srcChip} data-kind="memory" onClick={() => navigate('/memory')} title={m.value}>
          <Brain aria-hidden />
          <span>{m.value}</span>
        </button>
      ),
    })
  }
  for (const w of context.web.slice(0, 4)) {
    items.push({
      key: `w:${w.url}`,
      node: (
        <a key={w.url} className={s.srcChip} href={w.url} target="_blank" rel="noreferrer noopener" title={w.snippet || w.title}>
          <Globe aria-hidden />
          <span>{w.source_domain || w.title}</span>
        </a>
      ),
    })
  }

  if (items.length === 0 && !context.notice) return null

  const hasOverflow = items.length > CONSULTED_PREVIEW_LIMIT
  const visibleItems = expanded || !hasOverflow ? items : items.slice(0, CONSULTED_PREVIEW_LIMIT)
  const hiddenCount = items.length - CONSULTED_PREVIEW_LIMIT

  return (
    <div className={s.consulted}>
      <span className={s.consultedLabel}>参考了</span>
      {visibleItems.map(item => item.node)}
      {hasOverflow && (
        <button
          type="button"
          className={s.srcMoreBtn}
          aria-expanded={expanded}
          aria-label={expanded ? tr('收起部分参考') : trf('展开其余 {0} 项参考', [hiddenCount])}
          title={expanded ? tr('收起部分参考') : trf('展开其余 {0} 项参考', [hiddenCount])}
          onClick={() => setExpanded(v => !v)}
        >
          {expanded ? <span>{tr('收起')}</span> : <MoreHorizontal aria-hidden />}
        </button>
      )}
      {context.notice && <span>{context.notice}</span>}
    </div>
  )
}

export function StreamError({ message, onDismiss }: { message: string; onDismiss: () => void }) {
  return (
    <div className={s.turnCoach}>
      <span className={s.seal} aria-hidden>
        <X />
      </span>
      <div className={s.coachBody} role="alert">
        <p style={{ margin: 0, color: 'var(--mx-danger)' }}>{message}</p>
        <Button size="sm" variant="ghost" onClick={onDismiss} style={{ marginTop: 8 }}>
          知道了
        </Button>
      </div>
    </div>
  )
}

export function copyToast() {
  toast.success('已复制')
}
