import { apiFetch } from './apiClient'

export type TodayPrimaryActionKind =
  | 'due_retest'
  | 'continue_chapter'
  | 'next_roadmap_step'
  | 'first_material'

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

export interface TodayPrimaryActionResponse {
  primary_action: TodayPrimaryAction
  counts: {
    due_retests: number
    due_reviews: number
    due_anki: number
    total_due: number
  }
}

export async function getTodayPrimaryAction(): Promise<TodayPrimaryActionResponse> {
  return await apiFetch<TodayPrimaryActionResponse>('/api/today/primary-action')
}
