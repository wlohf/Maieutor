import { useEffect, useId, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { GripVertical, NotebookPen } from 'lucide-react'
import { Button, Textarea } from '../../ui'
import { clearChatBlockDragState, formatQuestionSetAsMarkdown, requestInsertBlockToNotes, writeChatBlockDragData } from '../../lib/chatBlockDrag'
import { apiFetch, getApiErrorMessage } from '../../services/apiClient'
import { appendQuestionSet } from '../../services/conversationApi'
import { tr } from '../../i18n'
import s from './coach.module.css'

type PromptFormat = 'free_text' | 'single_choice' | 'boolean'
type BindingKind = 'free_ai' | 'summary_cited' | 'anki_card' | 'wrong_question' | 'formal_outcome'
type QuestionSetAction = 'append_to_draft' | 'submit_inline'

type Prompt = {
  id: number
  text: string
  format: PromptFormat
  options?: string[]
  binding_kind?: BindingKind
  requires_self_rating?: boolean
}
type Source = { question_id: number; material_id: number; chapter_id: number; revision: string }

export type QuestionSet = {
  version?: 1 | 2
  action?: QuestionSetAction
  natural_interleave?: boolean
  block_id: string
  title: string
  questions: Prompt[]
  source_refs: Source[]
}

export type QuestionSetItemResult = {
  question_id: number
  question_index: number
  attempt_id: string
  status: 'submitted' | 'needs_self_rating' | 'failed'
  committed: boolean
  idempotent_replay?: boolean
  route?: string
  binding_kind?: BindingKind
  requires_self_rating?: boolean
  passed?: boolean | null
  score?: number | null
  assessment_status?: string | null
  l2_credited?: boolean
  schedule_updated?: boolean
  already_scheduled?: boolean
  next_due_at?: string | null
  feedback_status?: 'ready' | 'degraded'
  feedback_text?: string
  feedback_error?: string
}

export type QuestionSetSubmitResponse = {
  conversation_id: number
  message_id: number
  block_id: string
  version: number
  committed_count: number
  pending_rating_count: number
  unanswered_question_ids: number[]
  results: QuestionSetItemResult[]
}

type AttemptEntry = { signature: string; attemptId: string; result?: QuestionSetItemResult }

const OPTION_LETTERS = ['A', 'B', 'C', 'D', 'E', 'F']
const SELF_RATING_OPTIONS: ReadonlyArray<{ value: number; label: string }> = [
  { value: 1, label: '没想起' },
  { value: 3, label: '勉强' },
  { value: 4, label: '记得' },
  { value: 5, label: '很熟' },
]

const positiveInt = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) > 0
const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)

function isPromptFormat(value: unknown): value is PromptFormat {
  return value === 'free_text' || value === 'single_choice' || value === 'boolean'
}

function isBindingKind(value: unknown): value is BindingKind {
  return value === 'free_ai'
    || value === 'summary_cited'
    || value === 'anki_card'
    || value === 'wrong_question'
    || value === 'formal_outcome'
}

function isQuestionSet(value: unknown): value is QuestionSet {
  if (!isRecord(value)) return false
  const { version, kind, action, block_id, title, questions, source_refs } = value
  const refs = source_refs === undefined ? [] : source_refs
  const validVersionAction = (version === 1 && action === 'append_to_draft')
    || (version === 2 && (action === 'submit_inline' || action === 'append_to_draft'))
  return validVersionAction && kind === 'question_set'
    && typeof block_id === 'string' && /^[a-f\d-]{36}$/.test(block_id)
    && typeof title === 'string' && title.length > 0 && title.length <= 80
    && Array.isArray(questions) && questions.length >= 1 && questions.length <= 5
    && questions.every(q => {
      if (!isRecord(q) || !positiveInt(q.id) || !isPromptFormat(q.format)) return false
      if (typeof q.text !== 'string' || q.text.length === 0 || Array.from(q.text).length > 1200) return false
      if (q.binding_kind !== undefined && q.binding_kind !== null && !isBindingKind(q.binding_kind)) return false
      if (q.requires_self_rating !== undefined && typeof q.requires_self_rating !== 'boolean') return false
      if (q.format === 'single_choice') {
        return Array.isArray(q.options) && q.options.length >= 2 && q.options.length <= 6
          && q.options.every(o => typeof o === 'string' && o.trim().length > 0)
      }
      return true
    })
    && new Set(questions.map(q => q.id)).size === questions.length
    && Array.isArray(refs) && (refs.length === 0 || (refs.length === questions.length
      && refs.every((ref, i) => isRecord(ref) && ref.question_id === questions[i].id
        && positiveInt(ref.material_id) && positiveInt(ref.chapter_id)
        && typeof ref.revision === 'string' && /^[a-f\d]{16}$/.test(ref.revision))))
}

export function readQuestionSets(raw: unknown): QuestionSet[] {
  if (!Array.isArray(raw)) return []
  return raw.slice(0, 4).filter(isQuestionSet).map(item => ({
    ...item,
    version: item.version === 2 ? 2 : 1,
    action: item.action === 'submit_inline' ? 'submit_inline' : 'append_to_draft',
    source_refs: Array.isArray(item.source_refs) ? item.source_refs : [],
  }))
}

const MAX_ANSWER = 2000

function readAnswers(key: string): Record<number, string> {
  try {
    const value: unknown = JSON.parse(sessionStorage.getItem(key) ?? '{}')
    const answers: Record<number, string> = {}
    if (isRecord(value)) {
      for (const [id, text] of Object.entries(value)) {
        if (/^\d+$/.test(id) && typeof text === 'string' && text.length <= MAX_ANSWER) answers[Number(id)] = text
      }
    }
    return answers
  } catch { return {} }
}

function readRatings(key: string): Record<number, number> {
  try {
    const saved: unknown = JSON.parse(sessionStorage.getItem(key) ?? '{}')
    const ratings: Record<number, number> = {}
    if (isRecord(saved)) {
      for (const [id, rating] of Object.entries(saved)) {
        if (positiveInt(Number(id)) && typeof rating === 'number' && SELF_RATING_OPTIONS.some(opt => opt.value === rating)) {
          ratings[Number(id)] = rating
        }
      }
    }
    return ratings
  } catch { return {} }
}

function readAttempts(key: string): Record<number, AttemptEntry> {
  try {
    const value: unknown = JSON.parse(sessionStorage.getItem(key) ?? '{}')
    const out: Record<number, AttemptEntry> = {}
    if (isRecord(value)) {
      for (const [id, entry] of Object.entries(value)) {
        if (/^\d+$/.test(id) && isRecord(entry) && typeof entry.signature === 'string' && typeof entry.attemptId === 'string') {
          const result = entry.result
          out[Number(id)] = { signature: entry.signature, attemptId: entry.attemptId }
          if (isRecord(result) && result.question_id === Number(id) && result.attempt_id === entry.attemptId
            && result.committed === true && result.status === 'submitted' && typeof result.feedback_text === 'string') {
            out[Number(id)].result = result as QuestionSetItemResult
          }
        }
      }
    }
    return out
  } catch { return {} }
}

function makeAttemptId(questionId: number): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `qset-${questionId}-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`
}

function itemSignature(answerText: string, selfRating?: number): string {
  return JSON.stringify({ answer: answerText.trim(), rating: selfRating ?? null })
}

function resultBadge(result: QuestionSetItemResult): string {
  if (result.status === 'needs_self_rating') return '待自评'
  if (result.route === 'formal_outcome') {
    if (result.passed === true) return '✅ 通过'
    if (result.passed === false) return '❌ 未通过'
    return '🟡 待核验'
  }
  if (result.feedback_status === 'degraded') return '已保存（简要反馈）'
  return '已提交'
}

const sourceLabel = (source: Source) => `资料 #${source.material_id} · 题目 #${source.question_id} · ${source.revision.slice(0, 8)}`
const compactQuestionPreview = (text: string) => {
  const clean = text.replace(/\s+/g, ' ').trim()
  return clean.length > 36 ? clean.slice(0, 36) + '…' : clean
}

export function QuestionSetCard({ block, userId, conversationId, messageId, onAppend }: {
  block: QuestionSet
  userId: number
  conversationId: number
  messageId: number
  onAppend: (fragment: string, sourceId: string) => boolean
}) {
  const titleId = useId()
  const sourceId = `${conversationId}:${messageId}:${block.block_id}`
  const storageKey = `mnemox.question-answers:${userId}:${sourceId}`
  const attemptsStorageKey = `${storageKey}:attempts`
  const ratingsStorageKey = `${storageKey}:ratings`
  const blockVersion = block.version === 2 ? 2 : 1
  const supportsDirectSubmit = blockVersion === 2 && block.action === 'submit_inline'
    && positiveInt(userId) && positiveInt(conversationId) && positiveInt(messageId)
    && Boolean(block.block_id)

  const section = useRef<HTMLElement>(null)
  const [skipped, setSkipped] = useState(false)
  const [initialAttempts] = useState(() => readAttempts(attemptsStorageKey))
  const attemptsRef = useRef(initialAttempts)
  const [answers, setAnswers] = useState(() => readAnswers(storageKey))
  const [selfRatings, setSelfRatings] = useState(() => readRatings(ratingsStorageKey))
  const [itemResults, setItemResults] = useState<Record<number, QuestionSetItemResult>>(() =>
    Object.fromEntries(Object.entries(initialAttempts).flatMap(([id, a]) => a.result ? [[id, a.result]] : [])))
  const [committedSignatures, setCommittedSignatures] = useState<Record<number, string>>(() =>
    Object.fromEntries(Object.entries(initialAttempts).flatMap(([id, a]) => a.result ? [[id, a.signature]] : [])))
  const [itemErrors, setItemErrors] = useState<Record<number, string>>({})
  const [submitting, setSubmitting] = useState(false)
  const [feedback, setFeedback] = useState('')

  const submittingRef = useRef(false)

  useEffect(() => {
    if (!supportsDirectSubmit || skipped || !section.current || typeof IntersectionObserver === 'undefined') return
    const observed = new Set<Element>()
    const observer = new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (!entry.isIntersecting || document.visibilityState === 'hidden' || observed.has(entry.target)) continue
        observed.add(entry.target)
        observer.unobserve(entry.target)
        void apiFetch('/api/coach/question-sets/display', {
          method: 'POST', quiet: true,
          body: JSON.stringify({ conversation_id: conversationId, message_id: messageId, block_id: block.block_id,
            version: blockVersion, question_id: Number(entry.target.getAttribute('data-prompt-id')) }),
        }).catch(() => { /* A committed attempt also confirms display. */ })
      }
    })
    const observe = () => {
      if (document.visibilityState === 'hidden') return
      section.current?.querySelectorAll('[data-prompt-id]').forEach(el => {
        if (!observed.has(el)) { observer.unobserve(el); observer.observe(el) }
      })
    }
    observe()
    document.addEventListener('visibilitychange', observe)
    return () => { observer.disconnect(); document.removeEventListener('visibilitychange', observe) }
  }, [supportsDirectSubmit, skipped, conversationId, messageId, block.block_id, blockVersion])

  const persistAttempts = (next: Record<number, AttemptEntry>) => {
    attemptsRef.current = next
    try { sessionStorage.setItem(attemptsStorageKey, JSON.stringify(next)) } catch { /* ignore */ }
  }

  const getStableAttemptId = (questionId: number, answerText: string, selfRating?: number): string => {
    const signature = itemSignature(answerText, selfRating)
    const existing = attemptsRef.current[questionId]
    if (existing && existing.signature === signature) {
      return existing.attemptId
    }
    const nextEntry: AttemptEntry = { signature, attemptId: makeAttemptId(questionId) }
    persistAttempts({ ...attemptsRef.current, [questionId]: nextEntry })
    return nextEntry.attemptId
  }

  const persistAnswers = (next: Record<number, string>) => {
    setAnswers(next)
    setFeedback('')
    try { sessionStorage.setItem(storageKey, JSON.stringify(next)) }
    catch { setFeedback('本次填写只能在当前页面保留。') }
  }

  const persistRatings = (next: Record<number, number>) => {
    setSelfRatings(next)
    setFeedback('')
    try { sessionStorage.setItem(ratingsStorageKey, JSON.stringify(next)) }
    catch { setFeedback('自评只能在当前页面保留。') }
  }

  const draft = block.questions.map((question, index) => {
    const answer = answers[question.id]?.trim()
    if (!answer) return ''
    const ref = block.source_refs[index]
    const heading = ref
      ? `Q${index + 1}（${sourceLabel(ref)}）`
      : `Q${index + 1}（${compactQuestionPreview(question.text)}）`
    return `${heading}\n${answer}`
  }).filter(Boolean).join('\n\n')

  const pendingSubmitQuestions = block.questions.filter(q => {
    const text = answers[q.id]?.trim()
    if (!text) return false
    const sig = itemSignature(text, selfRatings[q.id])
    return committedSignatures[q.id] !== sig
  })

  const handleDirectSubmit = async () => {
    if (!supportsDirectSubmit || submittingRef.current) return
    const itemsToSubmit = block.questions.flatMap(q => {
      const answerText = answers[q.id]?.trim()
      if (!answerText) return []
      const rating = selfRatings[q.id]
      const sig = itemSignature(answerText, rating)
      if (committedSignatures[q.id] === sig) return []
      return [{
        question_id: q.id,
        attempt_id: getStableAttemptId(q.id, answerText, rating),
        answer_text: q.binding_kind === 'formal_outcome' && q.format === 'single_choice'
          ? answerText.split('.')[0] : answerText,
        ...(rating !== undefined ? { self_rating: rating } : {}),
      }]
    })
    if (itemsToSubmit.length === 0) return

    submittingRef.current = true
    setSubmitting(true)
    setFeedback('')
    setItemErrors(prev => {
      const next = { ...prev }
      for (const item of itemsToSubmit) delete next[item.question_id]
      return next
    })

    try {
      const response = await apiFetch<QuestionSetSubmitResponse>('/api/coach/question-sets/submit', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          conversation_id: conversationId,
          message_id: messageId,
          block_id: block.block_id,
          version: blockVersion,
          items: itemsToSubmit,
        }),
      })
      const nextResults: Record<number, QuestionSetItemResult> = { ...itemResults }
      const nextCommitted: Record<number, string> = { ...committedSignatures }
      const attempts = { ...attemptsRef.current }
      const failures: Record<number, string> = {}
      for (const res of response.results ?? []) {
        if (res.status === 'failed') {
          failures[res.question_id] = res.feedback_error || '请重试本题'
          delete nextResults[res.question_id]
          continue
        }
        nextResults[res.question_id] = res
        if (res.committed && res.status === 'submitted') {
          const text = answers[res.question_id]?.trim() ?? ''
          nextCommitted[res.question_id] = itemSignature(text, selfRatings[res.question_id])
          attempts[res.question_id] = { ...attempts[res.question_id], result: res }
        }
      }
      persistAttempts(attempts)
      setItemErrors(failures)
      setItemResults(nextResults)
      setCommittedSignatures(nextCommitted)
      if (Object.keys(failures).length) {
        setFeedback(`已保存 ${response.committed_count} 题，重试只会提交未保存的回答。`)
      } else if (response.pending_rating_count > 0) {
        setFeedback('部分绑定复习项需先选择自评熟悉度后再提交。')
      } else if (block.natural_interleave) {
        setFeedback('已完成这次回想，继续原来的问题。')
      } else if (block.questions.some(q => !nextCommitted[q.id])) {
        setFeedback(`已提交 ${response.committed_count} 题，未答题目仍保留可继续作答。`)
      } else {
        setFeedback('已提交并生成对应反馈。')
      }
    } catch (err) {
      const msg = getApiErrorMessage(err, '提交失败，请重试失败项')
      setItemErrors(prev => {
        const next = { ...prev }
        for (const item of itemsToSubmit) next[item.question_id] = msg
        return next
      })
      setFeedback(msg)
    } finally {
      submittingRef.current = false
      setSubmitting(false)
    }
  }

  const questionMarkdown = formatQuestionSetAsMarkdown({
    title: block.title,
    questions: block.questions.map(q => ({ prompt: q.text, options: q.options })),
  })

  if (skipped) return <Button size="sm" variant="ghost" onClick={() => setSkipped(false)}>已跳过，重新展开这道复习题</Button>

  return (
    <section ref={section} className={s.questionSet} aria-labelledby={titleId}>
      <div className={s.questionSetHead}>
        <h3 id={titleId}>{block.title}</h3>
        <div className={s.questionSetTools} data-no-recall-hotkeys="">
          <span
            className={s.questionDragHandle}
            draggable
            title={tr('拖拽到笔记')}
            aria-label={tr('拖拽题卡到笔记')}
            onDragStart={e =>
              writeChatBlockDragData(e.dataTransfer, {
                kind: 'question-set',
                markdown: questionMarkdown,
                title: block.title,
              })
            }
            onDragEnd={clearChatBlockDragState}
          >
            <GripVertical size={13} aria-hidden />
          </span>
          <button
            type="button"
            className={s.questionNoteBtn}
            onClick={() =>
              requestInsertBlockToNotes({
                kind: 'question-set',
                markdown: questionMarkdown,
                title: block.title,
              })
            }
          >
            <NotebookPen size={12} aria-hidden />
            <span>{tr('移入笔记')}</span>
          </button>
        </div>
      </div>
      {block.questions.map((question, index) => {
        const ref = block.source_refs[index]
        const selected = answers[question.id] ?? ''
        const choiceOptions = question.format === 'boolean'
          ? (question.options?.length ? question.options : ['正确', '错误'])
          : (question.options ?? [])
        const itemResult = committedSignatures[question.id] && committedSignatures[question.id] !== itemSignature(selected, selfRatings[question.id])
          ? undefined : itemResults[question.id]
        const itemError = itemErrors[question.id]
        const showSelfRating = supportsDirectSubmit && (
          question.requires_self_rating === true
          || question.binding_kind === 'anki_card'
          || question.binding_kind === 'wrong_question'
          || itemResult?.requires_self_rating === true
        )
        const currentRating = selfRatings[question.id]
        return (
          <div key={question.id} className={s.questionPrompt}>
            <span id={`${titleId}-q${index}`} data-prompt-id={question.id} className={s.questionText}>{index + 1}. {question.text}</span>
            {ref && <span className={s.questionSource}>{sourceLabel(ref)}</span>}
            {question.format === 'single_choice' || question.format === 'boolean' ? (
              <div
                className={s.questionOptions}
                role="radiogroup"
                aria-labelledby={`${titleId}-q${index}`}
              >
                {choiceOptions.map((option, optIdx) => {
                  const letter = OPTION_LETTERS[optIdx]
                  const label = question.format === 'single_choice' ? option.replace(new RegExp(`^${letter}[.、:：)）．]\\s*`, 'i'), '') : option
                  const formatted = question.format === 'single_choice'
                    ? `${letter}. ${label}`
                    : option
                  const active = selected === formatted
                  return (
                    <button
                      key={`${question.id}-${optIdx}`}
                      type="button"
                      role="radio"
                      disabled={submitting}
                      aria-checked={active}
                      data-selected={active || undefined}
                      className={s.questionOptionBtn}
                      onClick={() => {
                        const next = { ...answers }
                        if (active) delete next[question.id]
                        else next[question.id] = formatted
                        persistAnswers(next)
                      }}
                    >
                      {question.format === 'single_choice' && (
                        <span className={s.questionOptionBadge} aria-hidden>
                          {OPTION_LETTERS[optIdx] ?? optIdx + 1}
                        </span>
                      )}
                      <span>{label}</span>
                    </button>
                  )
                })}
              </div>
            ) : (
              <Textarea
                aria-label={`第 ${index + 1} 题答案`}
                aria-describedby={`${titleId}-q${index}`}
                maxLength={MAX_ANSWER}
                disabled={submitting}
                value={selected}
                rows={2}
                placeholder={tr('输入你的思路或答案…')}
                onChange={event => {
                  persistAnswers({ ...answers, [question.id]: event.target.value })
                }}
              />
            )}
            {showSelfRating && (
              <div
                role="group"
                aria-label={`第 ${index + 1} 题自评熟悉度`}
                style={{
                  display: 'flex',
                  flexWrap: 'wrap',
                  alignItems: 'center',
                  gap: 6,
                  marginTop: 2,
                }}
              >
                <span className={s.questionFeedback}>自评：</span>
                {SELF_RATING_OPTIONS.map(opt => {
                  const active = currentRating === opt.value
                  return (
                    <button
                      key={opt.value}
                      type="button"
                      aria-pressed={active}
                      disabled={submitting}
                      data-rating-selected={active || undefined}
                      className={s.questionOptionBtn}
                      style={{
                        padding: '3px 9px',
                        fontSize: 12,
                        borderRadius: 6,
                        opacity: active ? 1 : 0.82,
                      }}
                      onClick={() => {
                        const next = { ...selfRatings }
                        if (active) delete next[question.id]
                        else next[question.id] = opt.value
                        persistRatings(next)
                      }}
                    >
                      {opt.label}
                    </button>
                  )
                })}
              </div>
            )}
            {itemResult && (
              <div
                role="status"
                data-question-feedback={question.id}
                style={{
                  padding: '8px 10px',
                  borderRadius: 8,
                  fontSize: 12,
                  lineHeight: 1.5,
                  background: 'var(--mx-surface-2, rgba(0, 0, 0, 0.03))',
                  border: '0.5px solid var(--mx-border, rgba(0, 0, 0, 0.08))',
                  display: 'grid',
                  gap: 2,
                }}
              >
                <strong>
                  Q{index + 1} · {resultBadge(itemResult)}
                  {itemResult.idempotent_replay ? '（已同步原提交）' : ''}
                </strong>
                <span>{itemResult.feedback_text || itemResult.feedback_error || '已收到作答。'}</span>
                {itemResult.feedback_status === 'degraded' && (
                  <span className={s.questionFeedback}>作答已保存，无需重复提交。</span>
                )}
              </div>
            )}
            {itemError && (
              <div
                role="alert"
                data-question-error={question.id}
                style={{
                  padding: '6px 10px',
                  borderRadius: 8,
                  fontSize: 12,
                  background: 'rgba(220, 38, 38, 0.06)',
                  border: '0.5px solid rgba(220, 38, 38, 0.2)',
                }}
              >
                Q{index + 1} 提交未完成：{itemError}
              </div>
            )}
          </div>
        )
      })}
      <div className={s.questionActions}>
        {supportsDirectSubmit ? (
          <>
            <Button
              size="sm"
              variant="primary"
              loading={submitting}
              disabled={submitting || pendingSubmitQuestions.length === 0}
              onClick={() => void handleDirectSubmit()}
            >
              提交回答
            </Button>
            {block.natural_interleave && !Object.keys(committedSignatures).length && (
              <Button size="sm" variant="ghost" disabled={submitting} onClick={() => setSkipped(true)}>跳过，回到主线</Button>
            )}
            <Button
              size="sm"
              variant="soft"
              disabled={!draft || submitting}
              onClick={() =>
                setFeedback(onAppend(draft, sourceId) ? '已填入草稿，可继续补充后发送。' : '草稿已包含这张题卡，或对话正在处理。')
              }
            >
              补充后发送
            </Button>
          </>
        ) : (
          <Button size="sm" variant="soft" disabled={!draft} onClick={() =>
            setFeedback(onAppend(draft, sourceId) ? '已填入草稿，可继续补充后发送。' : '草稿已包含这张题卡，或对话正在处理。')
          }>填入聊天草稿</Button>
        )}
        {draft && (
          <Button size="sm" variant="ghost" disabled={submitting} onClick={() => {
            persistAnswers({})
            persistRatings({})
            setItemResults({})
            setCommittedSignatures({})
            setItemErrors({})
          }}>{tr('清空')}</Button>
        )}
        {feedback && <span role="status" className={s.questionFeedback}>{feedback}</span>}
      </div>
    </section>
  )
}

export function AddQuestionSet({ conversationId, refresh }: { conversationId: number; refresh: () => Promise<void> }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const request = useRef('')
  const submitting = useRef(false)
  const location = useLocation()
  const goalParam = new URLSearchParams(location.search).get('view')
  const goalMatch = location.pathname === '/roadmap' && /^goal:(\d+)$/.exec(goalParam ?? '')
  const goalId = goalMatch ? Number(goalMatch[1]) : undefined
  const create = async () => {
    if (submitting.current) return
    submitting.current = true
    setBusy(true)
    setError('')
    try {
      request.current ||= crypto.randomUUID()
      await appendQuestionSet(conversationId, request.current, goalId)
      await refresh()
      request.current = ''
    } catch (err) {
      setError(getApiErrorMessage(err, '题卡加载失败，请重试'))
    } finally {
      submitting.current = false
      setBusy(false)
    }
  }
  return (
    <div className={s.addQuestions}>
      <Button size="sm" variant="ghost" loading={busy} onClick={() => void create()}>从资料出题</Button>
      {error && <p role="alert">{error}</p>}
    </div>
  )
}
