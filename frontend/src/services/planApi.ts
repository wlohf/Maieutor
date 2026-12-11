import { apiFetch } from './apiClient'
import { captureApiSession } from './sessionScope'

export type PlanScope = 'day' | 'week' | 'month'
export type PeriodType = 'month' | 'week'
export type PlanGenerateMode = 'default' | 'light' | 'intensive'
export type PlanSaveSource = 'manual' | 'ai_apply'

export interface PlanItem {
  date: string
  content: string
  version?: number
}

export interface PlanDraft {
  content: string
  version: number
}

export interface PlanContextSources {
  has_month_plan: boolean
  has_week_plan: boolean
  has_goals: boolean
  has_habits: boolean
  has_due_reviews: boolean
  habit_notes: string[]
}

export interface PeriodPlanItem {
  period_type: PeriodType
  period_key: string
  label: string
  start_date: string
  end_date: string
  content: string
  version: number
  updated_at?: string | null
}

export interface PeriodPlanSummary extends PeriodPlanItem {
  preview: string
  checklist_total: number
  checklist_done: number
}

export interface WeekPlanSummary extends PeriodPlanSummary {
  week_number: number
  is_current_week: boolean
}

export interface DailyPlanOverviewItem {
  date: string
  content: string
  version: number
  preview: string
  checklist_total: number
  checklist_done: number
  updated_at?: string | null
}

export interface PeriodOverviewResponse {
  month: string
  month_plan: PeriodPlanSummary
  recent_months: PeriodPlanSummary[]
  weeks: WeekPlanSummary[]
  days: DailyPlanOverviewItem[]
}

export interface PlanGenerateOptions {
  mode?: PlanGenerateMode
  focus_hint?: string
}

export interface PeriodPlanGenerateResponse {
  period_type: PeriodType
  period_key: string
  label: string
  start_date: string
  end_date: string
  content: string
  base_version: number
  saved: false
  generator: 'llm' | 'rules' | string
  fallback_reason: string | null
  context_sources: PlanContextSources
}

const versions = new Map<string, number>()
const periodVersions = new Map<string, number>()

const legacyDayDraftKey = (date: string) => `mnemox.plan-draft.${captureApiSession().userId}.${date}`
const scopedDraftKey = (scope: PlanScope, planKey: string) =>
  `mnemox.plan-draft.${captureApiSession().userId}.plan_draft:${scope}:${planKey}`

function parseDraft(raw: string | null): PlanDraft | null {
  try {
    const value = JSON.parse(raw || 'null')
    return value && typeof value.content === 'string' && Number.isInteger(value.version) && value.version >= 0
      ? value
      : null
  } catch {
    return null
  }
}

export function readScopedPlanDraft(scope: PlanScope, planKey: string): PlanDraft | null {
  const current = parseDraft(localStorage.getItem(scopedDraftKey(scope, planKey)))
  if (current) return current
  if (scope === 'day') return parseDraft(localStorage.getItem(legacyDayDraftKey(planKey)))
  return null
}

export function writeScopedPlanDraft(scope: PlanScope, planKey: string, draft: PlanDraft | null): void {
  const storageKey = scopedDraftKey(scope, planKey)
  if (draft) localStorage.setItem(storageKey, JSON.stringify(draft))
  else localStorage.removeItem(storageKey)
  if (scope === 'day') localStorage.removeItem(legacyDayDraftKey(planKey))
}

export function readPlanDraft(date: string): PlanDraft | null {
  return readScopedPlanDraft('day', date)
}

export function writePlanDraft(date: string, draft: PlanDraft | null): void {
  writeScopedPlanDraft('day', date, draft)
}

export async function listPlans(start: string, end: string): Promise<PlanItem[]> {
  const session = captureApiSession()
  const params = new URLSearchParams({ start, end })
  const rows = await apiFetch<PlanItem[]>(`/api/plans/?${params.toString()}`)
  session.assertActive()
  for (const row of rows) versions.set(`${session.userId}:${row.date}`, row.version ?? 0)
  return rows
}

export async function savePlan(date: string, content: string, version?: number): Promise<PlanItem> {
  const session = captureApiSession()
  const saved = await apiFetch<PlanItem>(`/api/plans/${date}`, {
    method: 'PUT',
    body: JSON.stringify({
      content,
      expected_version: version ?? versions.get(`${session.userId}:${date}`) ?? 0,
    }),
  })
  session.assertActive()
  versions.set(`${session.userId}:${date}`, saved.version ?? 0)
  return saved
}

export const getPlan = (date: string) => apiFetch<PlanItem>(`/api/plans/${date}`)

export async function getPeriodOverview(month: string): Promise<PeriodOverviewResponse> {
  const session = captureApiSession()
  const params = new URLSearchParams({ month })
  const overview = await apiFetch<PeriodOverviewResponse>(`/api/plans/periods/overview?${params.toString()}`)
  session.assertActive()
  periodVersions.set(`${session.userId}:month:${overview.month_plan.period_key}`, overview.month_plan.version ?? 0)
  for (const m of overview.recent_months ?? []) {
    periodVersions.set(`${session.userId}:month:${m.period_key}`, m.version ?? 0)
  }
  for (const w of overview.weeks ?? []) {
    periodVersions.set(`${session.userId}:week:${w.period_key}`, w.version ?? 0)
  }
  for (const d of overview.days ?? []) {
    versions.set(`${session.userId}:${d.date}`, d.version ?? 0)
  }
  return overview
}

export async function getPeriodPlan(periodType: PeriodType, periodKey: string): Promise<PeriodPlanItem> {
  const session = captureApiSession()
  const row = await apiFetch<PeriodPlanItem>(
    `/api/plans/periods/${periodType}/${encodeURIComponent(periodKey)}`,
  )
  session.assertActive()
  periodVersions.set(`${session.userId}:${periodType}:${periodKey}`, row.version ?? 0)
  return row
}

export async function savePeriodPlan(
  periodType: PeriodType,
  periodKey: string,
  content: string,
  expectedVersion?: number,
  source: PlanSaveSource = 'manual',
): Promise<PeriodPlanItem> {
  const session = captureApiSession()
  const cacheKey = `${session.userId}:${periodType}:${periodKey}`
  const saved = await apiFetch<PeriodPlanItem>(
    `/api/plans/periods/${periodType}/${encodeURIComponent(periodKey)}`,
    {
      method: 'PUT',
      body: JSON.stringify({
        content,
        expected_version: expectedVersion ?? periodVersions.get(cacheKey) ?? 0,
        source,
      }),
    },
  )
  session.assertActive()
  periodVersions.set(cacheKey, saved.version ?? 0)
  return saved
}

export async function generatePeriodPlan(
  periodType: PeriodType,
  periodKey: string,
  options?: PlanGenerateOptions,
): Promise<PeriodPlanGenerateResponse> {
  const hasBody = Boolean(options && (options.mode || options.focus_hint))
  return await apiFetch<PeriodPlanGenerateResponse>(
    `/api/plans/periods/generate/${periodType}/${encodeURIComponent(periodKey)}`,
    {
      method: 'POST',
      ...(hasBody ? { body: JSON.stringify(options) } : {}),
    },
  )
}
