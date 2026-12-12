import { useState } from 'react'
import { tr } from '../../i18n'
import { Kbd } from '../../ui'
import { Prose } from '../../ui/Prose'
import s from './recall.module.css'

/*
 * Shared active-recall UI. The same four grades drive 复习 and 错题本, so the
 * learner meets one vocabulary for "how well did I remember this".
 * Quality values follow the backend's 0–5 scale (SM-2 / FSRS input).
 */

export interface RecallGrade {
  key: 'again' | 'hard' | 'good' | 'easy'
  quality: number
  label: string
  body: string
  hotkey: string
}

export const RECALL_GRADES: readonly RecallGrade[] = [
  { key: 'again', quality: 1, label: '没想起来', body: '还要再练', hotkey: '1' },
  { key: 'hard', quality: 3, label: '勉强', body: '想了很久', hotkey: '2' },
  { key: 'good', quality: 4, label: '想起来了', body: '记得要点', hotkey: '3' },
  { key: 'easy', quality: 5, label: '很轻松', body: '马上想起', hotkey: '4' },
]

/** Freeze the first reveal, including an empty answer for mental recall. */
export function useRecallAnswer() {
  const [attempt, setAttempt] = useState('')
  const [answer, setAnswer] = useState<string | null>(null)
  const reveal = () => setAnswer(first => first ?? (attempt.trim() ? attempt : ''))
  const reset = () => { setAnswer(null); setAttempt('') }
  return { attempt, setAttempt, answer, reveal, reset }
}

/** Grade bound to a number key, if any. */
export function gradeForKey(key: string): RecallGrade | undefined {
  return RECALL_GRADES.find(g => g.hotkey === key)
}

/** Recall difficulty tag the wrong-question book stores next to a grade. */
export function recallDifficulty(quality: number): 'easy' | 'hard' | 'forgot' {
  if (quality >= 5) return 'easy'
  if (quality >= 3) return 'hard'
  return 'forgot'
}

export function RecallGrades({
  onGrade,
  disabled,
  label = tr('自评：这次想起来了吗'),
}: {
  onGrade: (quality: number) => void
  disabled?: boolean
  label?: string
}) {
  return (
    <div className={s.grades} role="group" aria-label={label}>
      {RECALL_GRADES.map(g => (
        <button key={g.key} type="button" className={s.grade} data-g={g.key} disabled={disabled} onClick={() => onGrade(g.quality)}>
          <span className={s.gradeTop}>
            {g.label}
            <Kbd>{g.hotkey}</Kbd>
          </span>
          <span className={s.gradeBody}>{g.body}</span>
        </button>
      ))}
    </div>
  )
}

export function AnswerReveal({ answer, explanation }: { answer?: string | null; explanation?: string | null }) {
  const hasAnswer = Boolean(answer?.trim())
  const hasExplanation = Boolean(explanation?.trim())
  return (
    <div className={s.reveal}>
      <p className={s.answerLabel}>参考答案</p>
      {hasAnswer ? (
        <div className={s.answerProse}>
          <Prose>{answer!}</Prose>
        </div>
      ) : (
        <p className={s.answer} data-empty="true">
          这道题没有记录标准答案。请对照资料或笔记判断自己答得怎么样。
        </p>
      )}
      {hasExplanation && (
        <div className={s.explain}>
          <p className={s.explainLabel}>为什么</p>
          <div className={s.explainProse}>
            <Prose>{explanation!}</Prose>
          </div>
        </div>
      )}
    </div>
  )
}

export const recallStyles = s
