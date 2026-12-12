import { useEffect, useRef } from 'react'
import { recordQuestionDisplay } from '../../services/outcomeApi'

/** A GET can prefetch the entire bank. Only the visible, rendered element is an exposure. */
export function useQuestionDisplay(taskId: number, questionId?: number | null, revision?: string, retestId?: number, feedbackId?: number) {
  const element = useRef<HTMLElement | null>(null)
  const display = useRef<{ key: string; id: string } | null>(null)
  const key = [taskId, questionId, revision, retestId, feedbackId].join('/')
  useEffect(() => {
    const node = element.current
    if (display.current?.key !== key) display.current = null
    if (!node || !questionId || !revision || typeof IntersectionObserver === 'undefined') return
    let inView = false
    let active = true
    function report() {
      if (!active || !inView || document.visibilityState !== 'visible' || !questionId || !revision) return
      if (display.current?.key === key) return
      const id = crypto.randomUUID()
      display.current = { key, id }
      void recordQuestionDisplay(taskId, {
        display_id: id, question_ref: { question_id: questionId, revision },
        retest_id: retestId, feedback_evaluation_id: feedbackId,
      }).catch(() => { /* Missing receipts keep novelty unknown, without blocking a submission. */ })
    }
    const observer = new IntersectionObserver(entries => {
      inView = entries.some(entry => entry.isIntersecting && entry.intersectionRatio > 0)
      report()
    })
    observer.observe(node)
    document.addEventListener('visibilitychange', report)
    return () => {
      active = false
      observer.disconnect()
      document.removeEventListener('visibilitychange', report)
    }
  }, [key, taskId, questionId, revision, retestId, feedbackId])
  return {
    ref: (node: HTMLElement | null) => { element.current = node },
    displayId: () => display.current?.key === key ? display.current.id
      : revision && /^[a-f0-9]{64}$/.test(revision) ? crypto.randomUUID() : undefined,
  }
}
