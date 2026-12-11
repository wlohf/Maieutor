import { apiFetch } from './apiClient'

export type AnchorCaseMode =
  | 'evolving_system'
  | 'problem_chain'
  | 'recurring_scenario'
  | 'framework_only'

export type AnchorCaseOrigin = 'pedagogical_sandbox' | 'user_real_project'

export type AnchorModuleCaseStatus =
  | 'unbuilt'
  | 'assumed'
  | 'in_progress'
  | 'designed'
  | 'needs_refactor'

export type AnchorModuleMasteryStatus =
  | 'unlearned'
  | 'needs_diagnosis'
  | 'learning'
  | 'needs_validation'
  | 'verified'

export type AnchorChangeKind = 'init' | 'evolve' | 'refactor' | 'no_case_change' | 'manual_edit'

export interface AnchorCaseModule {
  key: string
  name: string
  case_status: AnchorModuleCaseStatus
  case_status_label: string
  design_decision: string
  alternatives_considered: string[]
  concept_names: string[]
  user_locked: boolean
  updated_version?: string | null
  user_mastery_status: AnchorModuleMasteryStatus
  user_mastery_label: string
  direct_evidence_count: number
  independent_days: number
  matched_concept_ids: number[]
}

export interface AnchorRefactoredDecision {
  module_key?: string
  previous?: string
  current?: string
  reason?: string
  version?: string
}

export interface AnchorCaseRevisionItem {
  id: number
  case_id: number
  from_version: number
  to_version: number
  to_version_label: string
  change_kind: AnchorChangeKind
  status: 'draft' | 'confirmed' | 'discarded'
  trigger_problem: string
  changes: Record<string, unknown>
  user_summary: string
  source: string
  linked_chapter_id?: number | null
  linked_conversation_id?: number | null
  created_at?: string | null
  confirmed_at?: string | null
}

export interface AnchorCaseSummary {
  total_modules: number
  case_designed: number
  case_assumed: number
  case_in_progress: number
  case_needs_refactor: number
  user_verified: number
  user_learning: number
  mastery_note: string
}

export interface AnchorCaseView {
  id: number
  owner_type: 'goal' | 'project' | 'material'
  owner_id: number
  anchor_mode: AnchorCaseMode
  anchor_mode_label: string
  origin: AnchorCaseOrigin
  origin_label: string
  is_hypothetical_sandbox: boolean
  title: string
  goal_summary: string
  current_version: number
  version_label: string
  status: 'active' | 'paused' | 'archived'
  revision: number
  modules: AnchorCaseModule[]
  open_tensions: string[]
  refactored_decisions: AnchorRefactoredDecision[]
  summary: AnchorCaseSummary
  pending_drafts: AnchorCaseRevisionItem[]
  history: AnchorCaseRevisionItem[]
  created_at?: string | null
  updated_at?: string | null
}

export interface AnchorCaseEvolveResult {
  case: AnchorCaseView
  revision_record: AnchorCaseRevisionItem
  idempotent_replay: boolean
  applied: boolean
}

export async function getGoalAnchorCase(
  goalId: number,
  includeHistory = true,
): Promise<AnchorCaseView | null> {
  const qs = includeHistory ? '?include_history=true' : '?include_history=false'
  const res = await apiFetch<{ case: AnchorCaseView | null }>(`/api/anchor-cases/by-goal/${goalId}${qs}`)
  return res?.case ?? null
}

export async function createAnchorCase(body: {
  owner_type?: 'goal' | 'project' | 'material'
  owner_id: number
  title?: string
  goal_summary?: string
  anchor_mode?: AnchorCaseMode
  origin?: AnchorCaseOrigin
}): Promise<AnchorCaseView> {
  return await apiFetch<AnchorCaseView>('/api/anchor-cases', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      owner_type: body.owner_type ?? 'goal',
      owner_id: body.owner_id,
      title: body.title,
      goal_summary: body.goal_summary,
      anchor_mode: body.anchor_mode ?? 'evolving_system',
      origin: body.origin ?? 'pedagogical_sandbox',
    }),
  })
}

export async function updateAnchorCase(
  caseId: number,
  body: {
    title?: string
    goal_summary?: string
    anchor_mode?: AnchorCaseMode
    origin?: AnchorCaseOrigin
    status?: 'active' | 'paused' | 'archived'
    blueprint?: Record<string, unknown>
    expected_revision?: number
  },
): Promise<AnchorCaseView> {
  return await apiFetch<AnchorCaseView>(`/api/anchor-cases/${caseId}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
}

export async function evolveAnchorCase(
  caseId: number,
  body: {
    change_kind: 'evolve' | 'refactor' | 'no_case_change' | 'manual_edit'
    trigger_problem?: string
    module_updates?: Array<{
      key?: string
      name?: string
      case_status?: AnchorModuleCaseStatus
      design_decision?: string
      alternatives_considered?: string[]
      user_locked?: boolean
    }>
    open_tensions?: string[]
    user_summary?: string
    expected_revision?: number
    idempotency_key?: string
  },
): Promise<AnchorCaseEvolveResult> {
  return await apiFetch<AnchorCaseEvolveResult>(`/api/anchor-cases/${caseId}/revisions`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
}

export async function confirmAnchorCaseRevision(
  caseId: number,
  revisionId: number,
  userSummary?: string,
): Promise<AnchorCaseView> {
  return await apiFetch<AnchorCaseView>(`/api/anchor-cases/${caseId}/revisions/${revisionId}/confirm`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(userSummary ? { user_summary: userSummary } : {}),
  })
}

export async function discardAnchorCaseRevision(
  caseId: number,
  revisionId: number,
): Promise<AnchorCaseView> {
  return await apiFetch<AnchorCaseView>(`/api/anchor-cases/${caseId}/revisions/${revisionId}/discard`, {
    method: 'POST',
  })
}
