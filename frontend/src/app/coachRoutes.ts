import type { CoachActionAttempt, CoachInsightRespondResponse, CoachNudge } from '../services/coachApi'
import { getConversationPath } from '../services/conversationRoute'

/**
 * Carry a Coach action attempt through navigation so the destination page
 * (pomodoro / review / plans) can report the outcome against it.
 */
export function routeWithCoachAttempt(route: string, attempt: CoachActionAttempt, nudgeId: string): string {
  const url = new URL(route, window.location.origin)
  url.searchParams.set('coach_attempt', attempt.id)
  url.searchParams.set('coach_nudge', nudgeId)
  const minutes = Number(attempt.action_payload?.minutes)
  if (Number.isFinite(minutes) && minutes > 0) url.searchParams.set('coach_minutes', String(minutes))
  return `${url.pathname}${url.search}${url.hash}`
}

/** Only follow in-app routes coming from server payloads. */
export function safeInternalRoute(route: unknown): string | null {
  if (typeof route !== 'string') return null
  const trimmed = route.trim()
  if (!trimmed.startsWith('/') || trimmed.startsWith('//')) return null
  return trimmed
}

/**
 * Resolve the target route for a Coach nudge.
 * Prefer the full starter_prompt stored in suggested_action JSON so long
 * Chinese prompts are not truncated by the VARCHAR(200) route column.
 */
export function coachNudgeRoute(
  nudge: Pick<CoachNudge, 'route' | 'suggested_action'>,
  overrideRoute?: unknown,
): string | null {
  const action = nudge.suggested_action
  if (action?.type === 'open_coach_prompt' && typeof action.starter_prompt === 'string' && action.starter_prompt.trim()) {
    const qs = new URLSearchParams({ ask: action.starter_prompt.trim() })
    if (typeof action.context === 'string' && action.context.trim()) {
      qs.set('context', action.context.trim())
    }
    return `/?${qs.toString()}`
  }
  return safeInternalRoute(overrideRoute ?? nudge.route ?? action?.route)
}

/** Resolve the destination route after launching a GROW discussion from a metacognitive insight. */
export function coachInsightDiscussRoute(
  res: Pick<CoachInsightRespondResponse, 'route' | 'conversation_id' | 'prefill_message'>,
): string {
  const base =
    safeInternalRoute(res.route)
    ?? (typeof res.conversation_id === 'number' && res.conversation_id > 0
      ? getConversationPath(res.conversation_id)
      : '/')
  const prefill = typeof res.prefill_message === 'string' ? res.prefill_message.trim() : ''
  if (!prefill) return base
  const url = new URL(base, window.location.origin)
  if (!url.searchParams.has('ask')) {
    url.searchParams.set('ask', prefill)
  }
  return `${url.pathname}${url.search}${url.hash}`
}
