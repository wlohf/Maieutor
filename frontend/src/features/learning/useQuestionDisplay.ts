import { useEffect, useRef, useState } from 'react'
import { ApiRequestError } from '../../services/apiClient'
import { recordQuestionDisplay } from '../../services/outcomeApi'
import { captureApiSession } from '../../services/sessionScope'

/** A GET can prefetch the entire bank. Only the visible, rendered element is an exposure. */
export function useQuestionDisplay(taskId: number, questionId?: number | null, revision?: string, retestId?: number, feedbackId?: number) {
  const [node, setNode] = useState<HTMLElement | null>(null)
  const display = useRef<{ key: string; id: string; receipt: Promise<unknown> } | null>(null)
  const key = [taskId, questionId, revision, retestId, feedbackId].join('/')
  useEffect(() => {
    if (display.current?.key !== key) display.current = null
    if (!node || !questionId || !revision || typeof IntersectionObserver === 'undefined') return
    let inView = false
    let active = true
    function report() {
      if (!active || !inView || document.visibilityState !== 'visible' || !questionId || !revision) return
      if (display.current?.key === key) return
      const id = crypto.randomUUID()
      const session = captureApiSession()
      const send = () => recordQuestionDisplay(taskId, {
        display_id: id, question_ref: { question_id: questionId, revision },
        retest_id: retestId, feedback_evaluation_id: feedbackId,
      })
      // A lost response may already have committed. Retry once with the same identity.
      const receipt = send().catch(error => {
        if (!active || session.signal.aborted || !(error instanceof ApiRequestError)) return
        if (error.code === 'NETWORK_ERROR' || error.code === 'TIMEOUT' || (error.status ?? 0) >= 500) {
          session.assertActive()
          return send()
        }
      }).catch(() => undefined)
      display.current = { key, id, receipt }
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
  }, [node, key, taskId, questionId, revision, retestId, feedbackId])
  return {
    ref: setNode,
    async displayId() {
      const shown = display.current
      if (!shown || shown.key !== key) {
        // A missing receipt must stay unknown; do not claim a render on click.
        return revision && /^[a-f0-9]{64}$/.test(revision) ? crypto.randomUUID() : undefined
      }
      // Give an in-flight POST a bounded head start. An offline tracker cannot block the answer.
      const session = captureApiSession()
      let timer: ReturnType<typeof setTimeout> | undefined
      try {
        await Promise.race([shown.receipt, new Promise<void>(resolve => { timer = setTimeout(resolve, 800) })])
      } finally {
        clearTimeout(timer)
      }
      session.assertActive()
      return shown.id
    },
  }
}
