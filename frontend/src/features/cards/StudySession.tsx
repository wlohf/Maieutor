import { useEffect, useId, useRef, useState, type CSSProperties } from 'react'
import { ArrowLeft, Check, ChevronUp, Eye } from 'lucide-react'
import { Badge, Button, IconButton, Kbd, ProgressBar, toast } from '../../ui'
import { prefersReducedMotion } from '../../ui/motion'
import { Prose } from '../../ui/Prose'
import { beginAnkiReview, reviewAnkiCard } from '../../services/ankiApi'
import { getApiErrorMessage } from '../../services/apiClient'
import { CARD_GRADES, STATE_META, scheduleLabel, stateOf, tagsOf, type StudyCard } from './cardModel'
import s from './cards.module.css'
import { nextReviewLabel, reviewCounts, reviewSummary } from '../review/reviewFeedback'
import { useRecallHotkeys } from '../../hooks/useRecallHotkeys'
import { tr, trf } from '../../i18n'

function cleanCardNote(raw?: string | null): string {
  if (!raw) return ''
  return raw
    .replace(/[;；]?\s*首次导入建议按未复习处理[。.]?/g, '')
    .replace(/[;；]\s*$/, '')
    .trim()
}

/*
 * One card at a time. Question stays visible on top while the answer reveals
 * progressively below on demand. Space/Enter expands the answer; 1–4 grade it
 * once revealed, and the session ends with a tally of how it went.
 */

interface Result {
  quality: number
  title: string
  due?: string | null
}

export function StudySession({
  queue,
  onExit,
  onReview,
}: {
  queue: StudyCard[]
  onExit: (reviewed: number) => void
  onReview?: (card: StudyCard, quality: number) => Promise<void>
}) {
  const uid = useId()
  const answerSectionId = `${uid}-answer`
  const answerHeadingId = `${uid}-answer-heading`

  const [index, setIndex] = useState(0)
  const [flipped, setFlipped] = useState(false)
  const [saving, setSaving] = useState(false)
  const [results, setResults] = useState<Result[]>([])
  const grading = useRef(false)
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  const cardRef = useRef<HTMLElement | null>(null)
  const cardFocusRef = useRef<HTMLDivElement | null>(null)
  const answerHeadingRef = useRef<HTMLHeadingElement | null>(null)
  const prevIndexRef = useRef(index)
  const current = queue[index]
  const finished = index >= queue.length

  useEffect(() => {
    const moved = prevIndexRef.current !== index
    prevIndexRef.current = index
    if (finished) return
    cardFocusRef.current?.focus({ preventScroll: true })
    if (!moved) return

    const behavior: ScrollBehavior = prefersReducedMotion() ? 'auto' : 'smooth'
    const scrollEl = document.getElementById('mx-scroll')
    const cardEl = cardRef.current
    if (scrollEl && cardEl) {
      const cardRect = cardEl.getBoundingClientRect()
      const scrollRect = scrollEl.getBoundingClientRect()
      const targetTop = Math.max(0, scrollEl.scrollTop + (cardRect.top - scrollRect.top) - 24)
      if (typeof scrollEl.scrollTo === 'function') {
        scrollEl.scrollTo({ top: targetTop, behavior })
      } else {
        scrollEl.scrollTop = targetTop
      }
    } else if (cardEl && typeof cardEl.scrollIntoView === 'function') {
      cardEl.scrollIntoView({ block: 'start', behavior })
    }
  }, [index, finished])

  useEffect(() => {
    if (!flipped || finished) return
    const heading = answerHeadingRef.current
    if (!heading) return
    const behavior: ScrollBehavior = prefersReducedMotion() ? 'auto' : 'smooth'
    const scrollEl = document.getElementById('mx-scroll')
    if (scrollEl) {
      const hRect = heading.getBoundingClientRect()
      const sRect = scrollEl.getBoundingClientRect()
      if (sRect.height > 0) {
        const dockGuard = Math.min(120, sRect.height * 0.35)
        if (hRect.top < sRect.top + 16 || hRect.bottom > sRect.bottom - dockGuard) {
          const targetTop = Math.max(0, scrollEl.scrollTop + (hRect.top - sRect.top) - 24)
          if (typeof scrollEl.scrollTo === 'function') {
            scrollEl.scrollTo({ top: targetTop, behavior })
          } else {
            scrollEl.scrollTop = targetTop
          }
        }
      }
    } else if (typeof heading.scrollIntoView === 'function') {
      const hRect = heading.getBoundingClientRect()
      const vh = window.innerHeight || 0
      if (vh > 0 && (hRect.top < 16 || hRect.bottom > vh - 120)) {
        heading.scrollIntoView({ block: 'nearest', behavior })
      }
    }
  }, [flipped, finished])

  // Each time a card comes up is a new review of it.
  const currentId = current?.id
  useEffect(() => {
    if (!onReview && typeof currentId === 'number') beginAnkiReview(currentId)
  }, [index, currentId, onReview])

  const grade = async (quality: number) => {
    if (!current || grading.current) return
    grading.current = true
    setSaving(true)
    try {
      let due: string | null | undefined
      if (onReview) await onReview(current, quality)
      else {
        if (typeof current.id !== 'number') throw new Error('这次复习没有保存成功')
        const saved = await reviewAnkiCard(current.id, quality, current.due_at)
        if (!saved) throw new Error('这次复习没有保存成功')
        due = saved.due_at
      }
      if (!mounted.current) return
      const result = { quality, title: current.front, due }
      setResults(r => [...r, result])
      grading.current = false
      setSaving(false)
      setFlipped(false)
      setIndex(i => i + 1)
    } catch (error) {
      grading.current = false
      if (mounted.current) {
        setSaving(false)
        toast.error(getApiErrorMessage(error, '保存失败，请重试'))
      }
    }
  }

  useRecallHotkeys(e => {
    if (finished) return
    if (!flipped && (e.key === ' ' || e.key === 'Enter')) {
      e.preventDefault()
      setFlipped(true)
    } else if (flipped && !saving) {
      const g = CARD_GRADES.find(x => x.hotkey === e.key)
      if (g) {
        e.preventDefault()
        void grade(g.quality)
      }
    }
  })

  const lastResult = results[results.length - 1]
  // Keep the live region mounted across automatic advancement, including completion.
  const savedStatus = (
    <p className={s.liveStatus} role="status" aria-live="polite" aria-atomic="true">
      {lastResult && trf('{0} · {1} · 下次：{2}', [
        onReview ? tr('本机已保存') : tr('已保存'), lastResult.title.slice(0, 80), nextReviewLabel(lastResult.due),
      ])}
    </p>
  )

  if (finished) {
    const { remembered, missed: again } = reviewCounts(results.map(r => r.quality))
    return (
      <div className={s.session}>
        {savedStatus}
        <div className={s.done}>
          <span className={s.seal}>
            <Check aria-hidden />
            今日已毕
          </span>
          <h2 className={s.doneTitle}>这一轮做完了</h2>
          <p className={s.doneBody} data-feedback="result">
            {reviewSummary(results.map(r => r.quality))}
          </p>
          <ul className={s.feedbackList} data-feedback="change">
            {results.map((r, i) => (
              <li key={i}>
                {r.title.slice(0, 80)} · {trf('自评 {0}/5', [r.quality])} · {nextReviewLabel(r.due)}
              </li>
            ))}
          </ul>
          {onReview && (
            <p className={s.doneBody}>
              自评已保存在本机。同步后会更新下次复习时间，等待同步的卡不会重复出题。
            </p>
          )}
          <ul className={s.tally}>
            <li>
              <b>{results.length}</b>
              复习
            </li>
            <li style={{ '--tally': 'var(--mx-success)' } as CSSProperties}>
              <b>{remembered}</b>
              记得
            </li>
            <li style={{ '--tally': 'var(--mx-danger)' } as CSSProperties}>
              <b>{again}</b>
              忘了
            </li>
          </ul>
          <Button data-feedback="next" variant="primary" onClick={() => onExit(results.length)}>
            回到卡组
          </Button>
        </div>
      </div>
    )
  }

  const state = stateOf(current)
  const tags = tagsOf(current)
  const note = cleanCardNote(current.note)
  return (
    <div className={s.session} data-expanded={flipped || undefined}>
      {savedStatus}
      <div className={s.progressRow}>
        <IconButton label="结束本轮" disabled={saving} onClick={() => onExit(results.length)}>
          <ArrowLeft />
        </IconButton>
        <ProgressBar className={s.progressBar} value={index / queue.length} label="本轮进度" />
        <span className={s.progressLabel}>
          {index + 1} / {queue.length}
        </span>
      </div>

      <article ref={cardRef} key={current.id} className={`${s.card} ${s.enter}`} data-flipped={flipped || undefined}>
        <div ref={cardFocusRef} tabIndex={-1} className={s.cardTop} aria-label="题目">
          <Badge tone={STATE_META[state].tone}>{tr(STATE_META[state].label)}</Badge>
          {tags.slice(0, 3).map(t => (
            <span key={t}>#{t}</span>
          ))}
          <span className={s.cardSource}>{current.source === 'ai' ? 'AI 生成' : '手写'}</span>
        </div>

        <section className={s.questionSection}>
          <div className={s.frontProse}>
            <Prose>{current.front}</Prose>
          </div>
          {!flipped && (
            <p className={s.cardHint}>
              先在心里回答，再按 <Kbd>空格</Kbd> 显示答案
            </p>
          )}
        </section>

        {flipped && (
          <section id={answerSectionId} className={s.answerSection} aria-labelledby={answerHeadingId}>
            <div className={s.answerHead}>
              <h3 ref={answerHeadingRef} id={answerHeadingId} className={s.answerTitle}>
                答案
              </h3>
              <span className={s.answerMeta}>{scheduleLabel(current)}</span>
            </div>
            <div className={s.answerProse}>
              <Prose>{current.back}</Prose>
            </div>
            {note && <div className={s.cardNote}>{note}</div>}
          </section>
        )}
      </article>

      <div className={s.toggleRow} data-expanded={flipped || undefined}>
        <Button
          variant={flipped ? 'ghost' : 'primary'}
          size={flipped ? 'sm' : 'lg'}
          className={flipped ? s.toggleBtnCollapsed : s.toggleBtn}
          icon={flipped ? <ChevronUp aria-hidden /> : <Eye aria-hidden />}
          aria-expanded={flipped}
          aria-controls={answerSectionId}
          disabled={saving}
          onClick={() => {
            if (!saving) setFlipped(v => !v)
          }}
        >
          {flipped ? '收起答案' : '显示答案'}
        </Button>
      </div>

      {flipped && (
        <div className={s.gradeDock}>
          <div className={s.grades} role="group" aria-label="这张卡记得多少">
            {CARD_GRADES.map(g => (
              <button
                key={g.key}
                type="button"
                className={s.grade}
                data-g={g.key}
                disabled={saving}
                onClick={() => void grade(g.quality)}
              >
                <span className={s.gradeTop}>
                  {g.label}
                  <Kbd>{g.hotkey}</Kbd>
                </span>
                <span className={s.gradeHint}>{g.hint}</span>
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
