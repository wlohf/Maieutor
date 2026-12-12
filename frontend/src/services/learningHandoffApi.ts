import { apiFetch } from './apiClient'

export type HandoffEvidence = { kind: 'note' | 'anki_card' | 'concept' | 'task' | 'evaluation' | 'session' | 'roadmap'; id: number }
export interface HandoffContent {
  stage: string
  teaching_round: number | null
  next_lesson: string
  completed: string[]
  pending_verification: string[]
  next_step: string
  evidence_refs: HandoffEvidence[]
}
export interface SavedHandoff extends HandoffContent { id: number; goal_id: number; study_date: string; version: number }
export interface HandoffDraft { study_date: string; expected_version: number; draft: HandoffContent }

export interface AutoDailyHandoffResponse {
  status: 'ready' | 'empty'
  is_today: boolean
  generated_by: 'ai' | 'heuristic' | 'saved' | null
  study_date: string
  scope_key: string
  version: number
  next_step_overridden: boolean
  directive_echo?: string | null
  needs_clarification?: boolean
  user_directives?: { directive_id: string; status: string }[]
  natural_closure?: { progress_sentence: string; next_step_hook?: string | null } | null
  updated_at?: string | null
  goal_id: number | null
  goal_title: string | null
  continue_route: string
  action_id?: string
  action_label?: string | null
  refining?: boolean
  handoff: HandoffContent | null
}

export function listenForHandoffWakeups() {
  // The OS and browser frequently report the same resume. One authenticated
  // signal suffices; the backend owns all scheduling, leases and retries.
  let lastSignal = -Infinity
  let sending = false
  const signal = (reason: 'resume' | 'online' | 'visible' | 'ready') => {
    const now = performance.now()
    if (sending || now - lastSignal < 500) return
    lastSignal = now
    sending = true
    void apiFetch(`/api/learning/handoffs/wakeup?reason=${reason}`, {
      method: 'POST', quiet: true, authRedirect: false, timeoutMs: 4000,
    })
      .catch(() => { lastSignal = -Infinity })
      .finally(() => { sending = false })
  }
  const resume = () => signal('resume')
  const online = () => signal('online')
  const visible = () => { if (document.visibilityState === 'visible') signal('visible') }
  window.addEventListener('mnemox:resume', resume)
  window.addEventListener('online', online)
  document.addEventListener('visibilitychange', visible)
  if (window.mnemoxDesktop) signal('ready')
  return () => {
    window.removeEventListener('mnemox:resume', resume)
    window.removeEventListener('online', online)
    document.removeEventListener('visibilitychange', visible)
  }
}

export function getAutoDailyHandoff(refresh = false) {
  const qs = refresh ? '?refresh=true' : ''
  return apiFetch<AutoDailyHandoffResponse>('/api/learning/handoffs/auto' + qs, { quiet: true })
}

export function updateHandoffNextStep(input: {
  scope_key: string
  study_date: string
  expected_version: number
  next_step: string | null
}) {
  return apiFetch<AutoDailyHandoffResponse>('/api/learning/handoffs/next-step', {
    method: 'POST', body: JSON.stringify(input), quiet: true,
  })
}

export function latestHandoff(goalId: number) {
  return apiFetch<{ status: string; handoff: SavedHandoff | null }>('/api/learning/handoffs?goal_id=' + goalId)
}
export function getHandoffDraft(goalId: number) {
  return apiFetch<HandoffDraft>('/api/learning/handoffs/draft?goal_id=' + goalId)
}
export function saveHandoff(goalId: number, day: string, version: number, card: HandoffContent) {
  return apiFetch<{ status: string; handoff: SavedHandoff }>('/api/learning/handoffs', {
    method: 'POST', body: JSON.stringify({ goal_id: goalId, study_date: day, expected_version: version, card }),
  })
}
