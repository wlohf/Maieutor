import { apiFetch } from './apiClient'

export type TodayPrimaryActionKind =
  | 'due_retest'
  | 'continue_chapter'
  | 'next_roadmap_step'
  | 'first_material'

export interface TodayPrimaryActionParams {
  available_minutes?: number | null
  exclude_action_id?: string | null
  skip_review_today?: boolean
  goal_id?: number | null
}

export interface TodayPrimaryAction {
  kind: TodayPrimaryActionKind | string
  badge: string
  title: string
  handoff: string
  cta: string
  route: string
  estimated_minutes?: number
  meta?: Record<string, unknown>
}

export interface TodayPrimaryActionAdjustment {
  adjusted: boolean
  scope: 'default' | 'turn' | 'today' | string
  available_minutes?: number | null
  excluded_action_id?: string | null
  skip_review_today?: boolean
  goal_id?: number | null
  fallback_to_original?: boolean
  fallback_note?: string
  summary?: string
}

export interface TodayRollingBrief {
  study_date: string
  expires_at?: string
  estimated_minutes?: number
  focus?: string
  month?: string
  week?: string
  day?: string
  deferred?: boolean
  version?: string
  budget?: Record<string, unknown>
}

export interface TodayPrimaryActionEvidence {
  primary_kind?: string
  priority_tier?: string | null
  evidence_label?: string
  rolling_brief_focus?: string
  estimated_minutes?: number | null
  active_directives?: Array<Record<string, unknown>>
  excluded_reasons?: Array<Record<string, unknown>>
}

export interface TodayPrimaryActionResponse {
  primary_action: TodayPrimaryAction
  counts: {
    due_retests: number
    due_reviews: number
    due_anki: number
    total_due: number
  }
  reason?: string
  evidence?: TodayPrimaryActionEvidence
  rolling_brief?: TodayRollingBrief | null
  adjustment_applied?: TodayPrimaryActionAdjustment
}

export function buildTodayPrimaryActionUrl(params?: TodayPrimaryActionParams): string {
  if (!params) return '/api/today/primary-action'
  const query = new URLSearchParams()
  if (typeof params.available_minutes === 'number' && Number.isFinite(params.available_minutes)) {
    query.set('available_minutes', String(Math.max(0, Math.round(params.available_minutes))))
  }
  if (typeof params.exclude_action_id === 'string' && params.exclude_action_id.trim()) {
    query.set('exclude_action_id', params.exclude_action_id.trim())
  }
  if (params.skip_review_today) {
    query.set('skip_review_today', 'true')
  }
  if (typeof params.goal_id === 'number' && Number.isFinite(params.goal_id) && params.goal_id > 0) {
    query.set('goal_id', String(Math.round(params.goal_id)))
  }
  const qs = query.toString()
  return qs ? `/api/today/primary-action?${qs}` : '/api/today/primary-action'
}

export async function getTodayPrimaryAction(
  params?: TodayPrimaryActionParams,
  options?: { quiet?: boolean },
): Promise<TodayPrimaryActionResponse> {
  const url = buildTodayPrimaryActionUrl(params)
  if (options?.quiet) {
    return await apiFetch<TodayPrimaryActionResponse>(url, { quiet: true })
  }
  return await apiFetch<TodayPrimaryActionResponse>(url)
}
