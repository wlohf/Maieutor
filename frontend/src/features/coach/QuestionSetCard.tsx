import { useId, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { GripVertical, NotebookPen } from 'lucide-react'
import { Button, Textarea } from '../../ui'
import { clearChatBlockDragState, formatQuestionSetAsMarkdown, requestInsertBlockToNotes, writeChatBlockDragData } from '../../lib/chatBlockDrag'
import { getApiErrorMessage } from '../../services/apiClient'
import { appendQuestionSet } from '../../services/conversationApi'
import { tr } from '../../i18n'
import s from './coach.module.css'

type PromptFormat = 'free_text' | 'single_choice' | 'boolean'
type Prompt = { id: number; text: string; format: PromptFormat; options?: string[] }
type Source = { question_id: number; material_id: number; chapter_id: number; revision: string }
type QuestionSet = {
  block_id: string
  title: string
  questions: Prompt[]
  source_refs: Source[]
}

const OPTION_LETTERS = ['A', 'B', 'C', 'D', 'E', 'F']
const positiveInt = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) > 0
const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)

function isPromptFormat(value: unknown): value is PromptFormat {
  return value === 'free_text' || value === 'single_choice' || value === 'boolean'
}

function isQuestionSet(value: unknown): value is QuestionSet {
  if (!isRecord(value)) return false
  const { version, kind, action, block_id, title, questions, source_refs } = value
  const refs = source_refs === undefined ? [] : source_refs
  return version === 1 && kind === 'question_set' && action === 'append_to_draft'
    && typeof block_id === 'string' && /^[a-f\d-]{36}$/.test(block_id)
    && typeof title === 'string' && title.length > 0 && title.length <= 80
    && Array.isArray(questions) && questions.length >= 1 && questions.length <= 5
    && questions.every(q => {
      if (!isRecord(q) || !positiveInt(q.id) || !isPromptFormat(q.format)) return false
      if (typeof q.text !== 'string' || q.text.length === 0 || Array.from(q.text).length > 1200) return false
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
  const [answers, setAnswers] = useState(() => readAnswers(storageKey))
  const [feedback, setFeedback] = useState('')

  const persistAnswers = (next: Record<number, string>) => {
    setAnswers(next)
    setFeedback('')
    try { sessionStorage.setItem(storageKey, JSON.stringify(next)) }
    catch { setFeedback('本次填写只能在当前页面保留。') }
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

  const questionMarkdown = formatQuestionSetAsMarkdown({
    title: block.title,
    questions: block.questions.map(q => ({ prompt: q.text, options: q.options })),
  })

  return (
    <section className={s.questionSet} aria-labelledby={titleId}>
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
        return (
          <div key={question.id} className={s.questionPrompt}>
            <span id={`${titleId}-q${index}`} className={s.questionText}>{index + 1}. {question.text}</span>
            {ref && <span className={s.questionSource}>{sourceLabel(ref)}</span>}
            {question.format === 'single_choice' || question.format === 'boolean' ? (
              <div
                className={s.questionOptions}
                role="radiogroup"
                aria-labelledby={`${titleId}-q${index}`}
              >
                {choiceOptions.map((option, optIdx) => {
                  const formatted = question.format === 'single_choice'
                    ? `${OPTION_LETTERS[optIdx] ?? optIdx + 1}. ${option}`
                    : option
                  const active = selected === formatted
                  return (
                    <button
                      key={`${question.id}-${optIdx}`}
                      type="button"
                      role="radio"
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
                      <span>{option}</span>
                    </button>
                  )
                })}
              </div>
            ) : (
              <Textarea
                aria-label={`第 ${index + 1} 题答案`}
                aria-describedby={`${titleId}-q${index}`}
                maxLength={MAX_ANSWER}
                value={selected}
                rows={2}
                placeholder={tr('输入你的思路或答案…')}
                onChange={event => {
                  persistAnswers({ ...answers, [question.id]: event.target.value })
                }}
              />
            )}
          </div>
        )
      })}
      <div className={s.questionActions}>
        <Button size="sm" variant="soft" disabled={!draft} onClick={() =>
          setFeedback(onAppend(draft, sourceId) ? '已填入草稿，可继续补充后发送。' : '草稿已包含这张题卡，或对话正在处理。')
        }>填入聊天草稿</Button>
        {draft && (
          <Button size="sm" variant="ghost" onClick={() => {
            persistAnswers({})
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
