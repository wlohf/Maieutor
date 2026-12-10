import { apiFetch } from './apiClient'

export interface CoachNextActionView {
  kind: string
  reason: string
  label: string
  route: string
}

export interface LearningFocusPrimary {
  kind: string
  priority_tier: 'P1' | 'P2' | 'P3'
  title: string
  reason: string
  label: string
  route: string
  goal_id?: number | null
  task_id?: number | null
  retest_id?: number | null
  commitment_id?: string | null
  evidence_label?: string
  handoff_summary?: {
    stage?: string
    next_lesson?: string
    next_step?: string
    study_date?: string
    version?: number
  } | null
}

export interface LearningFocusFriction {
  state: 'none' | 'suspected' | 'confirmed'
  commitment_id?: string | null
  allow_one_minute_escape: boolean
  opted_out?: boolean
  cooldown_until?: string | null
  reason?: string
  one_minute_prompt?: string
  alternate_prompt?: string
}

export interface LearningFocusHook {
  hook_id: string
  role: 'check' | 'explore'
  badge: string
  title: string
  prompt_question: string
  concept_id?: number | null
  concept_name?: string | null
  evidence_label?: string
  expected_minutes?: number
  commitment_id?: string | null
  nudge_id?: string | null
  note_id?: number | null
  note_title?: string | null
  note_excerpt?: string | null
  material_id?: number | null
  material_title?: string | null
  material_evidence?: string | null
  diagnosis_probe_id?: number | null
}

export interface LearningFocusView {
  focus_version: string
  generated_at: string
  scope_status: string
  goal_summary?: { id: number; title: string; status: string } | null
  goal_candidates?: Array<{ id: number; title: string; status: string }>
  more_goals?: boolean
  due_reviews_count: number
  primary_focus: LearningFocusPrimary
  friction: LearningFocusFriction
  starter_hooks: LearningFocusHook[]
  calibration_status?: 'insufficient_sample' | 'healthy' | 'false_prosperity_warning'
}

export interface FrictionActionPayload {
  commitment_id: string
  action: 'escape_used' | 'opt_out' | 'confirm_obstacle'
  goal_id?: number | null
  mode?: '1min' | 'alt' | null
  reason?: string | null
}

export interface FrictionActionResponse {
  ok: boolean
  commitment_id: string
  action: string
  opted_out?: boolean
  cooldown_until?: string | null
  state?: string
}

export interface ProactiveCalibrationReport {
  window_days: number
  generated_at: string
  proximal_behavior: {
    probe_answers_total: number
    probe_answers_check: number
    probe_answers_explore: number
    avg_answer_chars: number | null
    friction_escapes_used: number
    friction_opt_outs: number
    shown_ignored: number
    too_disruptive: number
  }
  delayed_transfer: {
    retest_completed: number
    retest_passed: number
    retest_failed: number
    independent_passed: number
    delayed_pass_rate: number | null
    sample_sufficient: boolean
  }
  calibration: {
    status: 'insufficient_sample' | 'healthy' | 'false_prosperity_warning'
    prefer_check_over_explore: boolean
    reason: string
  }
}

export function getCoachNextAction(goalId?: number): Promise<CoachNextActionView> {
  const query = goalId === undefined ? '' : `?goal_id=${encodeURIComponent(goalId)}`
  return apiFetch(`/api/coach/context/next-action${query}`)
}

export interface OpeningProbeAnswerPayload {
  hook_id: string
  conversation_id: number
  turn_id: string
  user_answer: string
  role?: 'check' | 'explore'
  concept_id?: number | null
  commitment_id?: string | null
  nudge_id?: string | null
  prompt_question?: string | null
}

export interface OpeningProbeAnswerResponse {
  ok: boolean
  idempotent: boolean
  event_id: number
  hook_id: string
  hint_exposure: string
  external_aid: string
  commitment_closed: boolean
}

export async function getLearningFocus(goalId?: number): Promise<LearningFocusView | null> {
  try {
    const query = goalId === undefined ? '' : `?goal_id=${encodeURIComponent(goalId)}`
    return await apiFetch<LearningFocusView>(`/api/coach/focus${query}`)
  } catch {
    return null
  }
}

export async function recordOpeningProbeAnswer(
  body: OpeningProbeAnswerPayload,
): Promise<OpeningProbeAnswerResponse | null> {
  try {
    return await apiFetch<OpeningProbeAnswerResponse>('/api/coach/probes/answer', {
      method: 'POST',
      body: JSON.stringify(body),
    })
  } catch {
    return null
  }
}

export async function recordFrictionAction(
  body: FrictionActionPayload,
): Promise<FrictionActionResponse | null> {
  try {
    return await apiFetch<FrictionActionResponse>('/api/coach/friction/action', {
      method: 'POST',
      body: JSON.stringify(body),
    })
  } catch {
    return null
  }
}

export async function getProactiveCalibration(days = 30): Promise<ProactiveCalibrationReport | null> {
  try {
    return await apiFetch<ProactiveCalibrationReport>(`/api/coach/learning/calibration?days=${encodeURIComponent(days)}`)
  } catch {
    return null
  }
}
import type { ConceptAssociation } from './associationApi'

export type CoachEventType =
  | 'chat.low_motivation_detected'
  | 'chat.frustration_detected'
  | 'chat.overload_detected'
  | 'pomodoro.interrupted'
  | 'pomodoro.distracted'
  | 'pomodoro.completed'
  | 'review.debt_high'
  | 'learning.priority_detected'
  | 'app.inactive_returned'
  | 'app.evaluate'

export type CoachNudgeStatus = 'pending' | 'shown' | 'accepted' | 'started' | 'snoozed' | 'dismissed' | 'completed' | 'abandoned' | 'expired'
export type CoachChannel = 'chat_inline' | 'in_app_nudge' | 'agent_panel' | 'desktop_notification' | 'silent_prep'

export type CoachFeedbackOutcome =
  | 'helpful'
  | 'accepted'
  | 'started'
  | 'completed'
  | 'abandoned'
  | 'later'
  | 'snoozed'
  | 'dismissed'
  | 'too_disruptive'
  | 'too_hard'
  | 'too_easy'
  | 'irrelevant'
  | 'not_my_style'

export type CoachActionAttemptStatus = 'started' | 'completed' | 'abandoned' | 'expired'

export interface CoachActionAttempt {
  id: string
  nudge_id: string
  action_type: string
  route?: string | null
  action_payload: Record<string, any>
  status: CoachActionAttemptStatus
  started_at?: string | null
  observed_at?: string | null
  completed_at?: string | null
  abandoned_at?: string | null
  linked_event_id?: number | null
  linked_event_type?: string | null
  outcome_source?: string | null
}

export interface CoachEvent {
  id: string
  user_id: number
  event_type: string
  source: string
  severity: string
  payload: Record<string, any>
  dedupe_key?: string | null
  occurred_at?: string | null
  created_at?: string | null
}

export interface CoachNudge {
  id: string
  event_id?: string | null
  skill_id: string
  channel: CoachChannel
  priority: 'high' | 'medium' | 'low'
  title: string
  body: string
  suggested_action: {
    type?: string
    label?: string
    route?: string
    [key: string]: any
  }
  route?: string | null
  requires_confirmation: boolean
  draft?: Record<string, any> | null
  explainability?: {
    reason?: string
    delivery_mode?: string
    proactive?: {
      source?: string
      origin?: string
      window_key?: string
      delivery_mode?: string
      candidate_kind?: string
      [key: string]: any
    }
    p2_verified_copy?: {
      message?: string
      title?: string
      starter_prompt?: string
      action_label?: string
      evidence_ids?: Array<string | number>
      decision?: string
      locale?: string
    }
    signals?: string[]
    sources?: Array<{
      type?: string
      id?: number | string
      title?: string
      route?: string
      snippet?: string
      category?: string
    }>
    context_terms?: string[]
    policy?: {
      reason?: string
      evidence?: string[]
    }
    source?: {
      type?: string
      endpoint?: string
      event_id?: string
    }
    associations?: ConceptAssociation[]
  } | null
  status: CoachNudgeStatus
  expires_at?: string | null
  created_at?: string | null
  updated_at?: string | null
  action_attempt?: CoachActionAttempt | null
}

export interface CoachNudgeStartResponse {
  ok: boolean
  idempotent: boolean
  nudge: Pick<CoachNudge, 'id' | 'status' | 'route' | 'requires_confirmation'>
  attempt: CoachActionAttempt
}

export type CoachAssessment = {
  version: number; status: string; review_status?: string
  support_groups: number; counter_groups: number; unknown_groups: number
  reason?: string; verified: false
}
export type CoachUnderstanding = {
  backend: 'sql'; snapshot_at?: string; outcome_known: boolean
  hypotheses: Array<{ id: string; generated_version: number; redacted: boolean; statement?: string
    generated?: CoachAssessment; current?: CoachAssessment
    evidence?: Array<{ id: string; version: string }> }>
  reassessments: Array<{ event_id: number; at: string; state: string; outcome: string; source: string
    hypotheses: Array<{ id: string; before: CoachAssessment; after: CoachAssessment; changed: boolean }> }>
}

export interface CoachNudgeReplay {
  understanding?: CoachUnderstanding
  nudge: Pick<CoachNudge, 'id' | 'skill_id' | 'status' | 'title' | 'route' | 'suggested_action' | 'requires_confirmation' | 'explainability'>
  trigger_event_id?: string | null
  attempts: CoachActionAttempt[]
  timeline: Array<{ id: number; event_type: string; timestamp?: string | null; payload?: Record<string, any> }>
}

export interface CoachNudgeDraft {
  nudge: CoachNudge
  draft: {
    intent?: string
    date?: string
    items?: Array<{ title?: string; task_type?: string }>
    [key: string]: any
  }
}

export interface CoachNudgeDraftConfirmation {
  ok: boolean
  result: {
    route?: string | null
    created?: Record<string, any>
    message?: string
  }
  attribution?: {
    attempt?: CoachActionAttempt
  }
}

export interface CoachPolicyResult {
  should_intervene: boolean
  intervention_type?: string | null
  priority: 'high' | 'medium' | 'low'
  skill_id?: string | null
  channel?: string | null
  cooldown_until?: string | null
  reason: string
  evidence: string[]
  requires_confirmation: boolean
}

export interface CoachEvaluateResponse {
  nudge: CoachNudge | null
  policy: CoachPolicyResult
  event: CoachEvent | Record<string, any>
}

export type CoachOrbStyle =
  | 'lantern'
  | 'bearded_elder'
  | 'seal'
  | 'ember_jade'
  | 'freeform'
  | 'classic'
  | 'aurora'
  | 'amber'
  | 'mint'
  | 'obsidian'

export type CoachQuoteScene =
  | 'low_motivation'
  | 'frustration'
  | 'comeback'
  | 'breakthrough'
  | 'calm_focus'
  | 'general'

export interface CoachPersona {
  id: string
  name: string
  source: 'preset' | 'imported' | 'custom'
  intro: string
  sample: string
  greeting: string
  active: boolean
  is_default: boolean
  quote_count?: number
  template_id?: string | null
  recommended_orb_style?: CoachOrbStyle | null
  recommended_orb_name?: string | null
  user_address?: string
}

export interface CoachPersonaTemplate {
  id: string
  work: string
  name: string
  intro: string
  sample: string
  greeting: string
  default_user_address: string
  recommended_orb_name: string
  recommended_orb_style: CoachOrbStyle
  quote_count: number
  sample_quotes: Array<{ scene: CoachQuoteScene; source: string; content: string }>
  installed_persona_id?: string | null
}

export interface CoachPersonaQuote {
  id: number
  persona_id: string
  content: string
  source: string
  scene: CoachQuoteScene
  origin: 'template' | 'custom' | 'web'
  use_count: number
  last_used_at?: string | null
  created_at: string
}

export interface DiscoveredQuoteCandidate {
  content: string
  source: string
  scene: CoachQuoteScene
  url?: string
}

export async function getCoachPersonas(): Promise<CoachPersona[]> {
  return await apiFetch<CoachPersona[]>('/api/coach/personas')
}

export const getCoachPersonaTemplates = () =>
  apiFetch<CoachPersonaTemplate[]>('/api/coach/personas/templates')

export const installCoachPersonaTemplate = (
  templateId: string,
  body: { user_address?: string; activate?: boolean; sync_orb?: boolean } = {},
) =>
  apiFetch<{
    id: string
    name: string
    template_id: string
    user_address: string
    seeded_quotes: number
    active: boolean
    orb_style?: CoachOrbStyle | null
    orb_name?: string | null
  }>(`/api/coach/personas/templates/${encodeURIComponent(templateId)}/install`, {
    method: 'POST',
    body: JSON.stringify(body),
  })

export const listPersonaQuotes = (personaId: string, scene?: string) =>
  apiFetch<CoachPersonaQuote[]>(
    `/api/coach/personas/${encodeURIComponent(personaId)}/quotes${scene ? `?scene=${encodeURIComponent(scene)}` : ''}`,
  )

export const addPersonaQuotes = (
  personaId: string,
  items: Array<{ content: string; source?: string; scene?: CoachQuoteScene; origin?: 'custom' | 'web' }>,
) =>
  apiFetch<{ added: CoachPersonaQuote[]; skipped: Array<{ content: string; reason: string }> }>(
    `/api/coach/personas/${encodeURIComponent(personaId)}/quotes`,
    { method: 'POST', body: JSON.stringify({ items }) },
  )

export const discoverPersonaQuotes = (personaId: string, query?: string, limit = 6) =>
  apiFetch<{ query: string; candidates: DiscoveredQuoteCandidate[]; used_ai: boolean }>(
    `/api/coach/personas/${encodeURIComponent(personaId)}/quotes/discover`,
    { method: 'POST', body: JSON.stringify({ query: query || undefined, limit }) },
  )

export const deletePersonaQuote = (personaId: string, quoteId: number) =>
  apiFetch<{ deleted: boolean }>(
    `/api/coach/personas/${encodeURIComponent(personaId)}/quotes/${quoteId}`,
    { method: 'DELETE' },
  )

export interface PersonaCheck {
  name: string
  fields: Record<string, string>
  removed: Array<{ text: string; reason: 'distress' | 'emotional_pressure' | 'human_impersonation' | 'policy_override'; field: string }>
  retained_sentences: number
  character_count: number
  usable_characters: number
  valid: boolean
  first_mes: string
}
export interface PersonaPreview {
  status: 'ready' | 'skipped' | 'rejected'
  first_mes: string
  examples: { greeting: string; review: string } | null
  preview_token: string | null
}
export interface PersonaDetail {
  id: string
  name: string
  fields: Record<string, string>
  check_report: Pick<PersonaCheck, 'removed' | 'retained_sentences'>
  created_at: string
}
export const checkPersonaCard = (name: string, text: string) =>
  apiFetch<PersonaCheck>('/api/coach/personas/check', { method: 'POST', body: JSON.stringify({ name, text }) })
export const previewPersonaCard = (name: string, text: string, use_ai: boolean, signal?: AbortSignal) =>
  apiFetch<PersonaPreview>('/api/coach/personas/preview', { method: 'POST', body: JSON.stringify({ name, text, use_ai }), signal })
export const savePersonaCard = (name: string, text: string, activate: boolean, preview_token: string | null) =>
  apiFetch<{ id: string; name: string; active: boolean }>('/api/coach/personas', { method: 'POST', body: JSON.stringify({ name, text, activate, preview_token }) })
export const getPersonaDetail = (id: string) => apiFetch<PersonaDetail>('/api/coach/personas/' + encodeURIComponent(id))
export const renamePersona = (id: string, name: string) =>
  apiFetch('/api/coach/personas/' + encodeURIComponent(id), { method: 'PATCH', body: JSON.stringify({ name }) })
export const deletePersona = (id: string) => apiFetch('/api/coach/personas/' + encodeURIComponent(id), { method: 'DELETE' })
export const regeneratePersona = (id: string) =>
  apiFetch<PersonaPreview>('/api/coach/personas/' + encodeURIComponent(id) + '/preview', { method: 'POST' })

export const completeProactivityOnboarding = () =>
  apiFetch<CoachPreferences>('/api/coach/preferences/onboarding-complete', { method: 'POST' })

export const acknowledgeDependencyNotice = () =>
  apiFetch<{ show: boolean }>('/api/coach/notices/dependency/ack', { method: 'POST' })

export interface CoachPreferences {
  proactivity_level?: 'quiet' | 'medium' | 'active'
  ai_judgement_enabled?: boolean
  sleep_consolidation_enabled?: boolean
  proactivity_onboarded?: boolean
  today_nudges_sent?: number
  today_nudge_cap?: number
  ai_model_call_cap?: number
  next_window_at?: string | null
  windows?: Array<{ id: string; time: string; kinds: string[]; scheduled_at: string }>
  study_window_time?: string
  study_window_default?: boolean
  dependency_notice_due?: boolean
  persona_id?: string | null
  orb_name?: string | null
  orb_avatar_url?: string | null
  orb_style?: CoachOrbStyle
  review_reminder_enabled: boolean
  review_reminder_time: string
  enabled: boolean
  proactive_enabled: boolean
  desktop_notifications_enabled: boolean
  time_zone: string
  time_zone_auto: boolean
  quiet_hours_start?: string | null
  quiet_hours_end?: string | null
  max_nudges_per_day: number
  min_minutes_between_nudges: number
  allowed_channels: string[]
  disabled_skill_ids: string[]
  proactive_last_evaluated_at?: string | null
  proactive_next_evaluate_at?: string | null
  proactive_failure_count?: number
  silent_reflection_enabled?: boolean
  memory_compaction_mode?: 'semi_auto' | 'manual' | 'off'
  cross_domain_transfer_enabled?: boolean
  last_awakened_at?: string | null
  updated_at?: string | null
}

export type CoachInsightPatternType =
  | 'passive_input_illusion'
  | 'hint_dependency'
  | 'recurring_root_gap'
  | 'rhythm_mismatch'
  | 'scope_drift'
  | 'breakthrough_reinforce'
  | 'cross_domain_transfer'

export interface CoachInsightEvidenceRef {
  type: string
  id: string
  label: string
  route?: string | null
}

export interface CrossDomainTransferBridge {
  source_domain: string
  source_concept: string
  source_material_title?: string | null
  target_domain: string
  target_concept: string
  shared_mechanism: string
  key_difference: string
}

export interface CoachMetacognitiveInsight {
  id: string
  pattern_type: CoachInsightPatternType | string
  pattern_label: string
  severity: 'gentle' | 'high' | string
  title: string
  observation: string
  reflection_question: string
  quick_replies: string[]
  evidence_refs: CoachInsightEvidenceRef[]
  transfer_bridge?: CrossDomainTransferBridge | null
  delivery_mode: 'silent_board' | 'orb_whisper' | string
  status: 'pending' | 'shown' | 'discussed' | 'dismissed' | 'inaccurate' | 'snoozed' | string
  conversation_id?: number | null
  created_at: string
  expires_at?: string | null
}

export interface CoachInsightsResponse {
  items: CoachMetacognitiveInsight[]
  last_awakened_at?: string | null
  silent_reflection_enabled?: boolean
}

export interface CoachInsightRefreshResponse {
  ok: boolean
  created: number
  items: CoachMetacognitiveInsight[]
  no_blindspot_message?: string | null
  awakened_at?: string | null
}

export interface CoachInsightRespondResponse {
  ok: boolean
  id: string
  status: string
  conversation_id?: number | null
  route?: string | null
  prefill_message?: string | null
}

export async function recordCoachEvent(body: {
  event_type: CoachEventType | string
  source?: string
  payload?: Record<string, any>
  severity?: string
  dedupe_key?: string
}): Promise<CoachEvent> {
  return await apiFetch<CoachEvent>('/api/coach/events', {
    method: 'POST',
    body: JSON.stringify({
      source: 'frontend',
      payload: {},
      severity: 'info',
      ...body,
    }),
  })
}

export async function evaluateCoach(body: {
  event_id?: string
  event?: {
    event_type: CoachEventType | string
    source?: string
    channel?: CoachChannel | string
    payload?: Record<string, any>
    severity?: string
    dedupe_key?: string
  }
  include_recent_notes?: boolean
  include_memories?: boolean
} = {}): Promise<CoachEvaluateResponse | null> {
  try {
    return await apiFetch<CoachEvaluateResponse>('/api/coach/evaluate', {
      method: 'POST',
      body: JSON.stringify(body),
    })
  } catch {
    return null
  }
}

export async function listCoachNudges(status?: CoachNudgeStatus, limit = 20): Promise<CoachNudge[] | null> {
  try {
    const qs = new URLSearchParams()
    if (status) qs.set('status', status)
    qs.set('limit', String(limit))
    return await apiFetch<CoachNudge[]>(`/api/coach/nudges?${qs.toString()}`)
  } catch {
    return null
  }
}

export async function markCoachNudgeShown(nudgeId: string): Promise<CoachNudge | null> {
  try {
    return await apiFetch<CoachNudge>(`/api/coach/nudges/${encodeURIComponent(nudgeId)}/shown`, {
      method: 'POST',
    })
  } catch {
    return null
  }
}

export function isSilentPrepNudge(
  nudge: Pick<CoachNudge, 'channel' | 'explainability'> | null | undefined,
): boolean {
  if (!nudge) return false
  return (
    nudge.channel === 'silent_prep'
    || nudge.explainability?.delivery_mode === 'silent_prep'
    || nudge.explainability?.proactive?.delivery_mode === 'silent_prep'
  )
}

export async function markPendingCoachNudgesShown(nudges: CoachNudge[]): Promise<CoachNudge[]> {
  const pendingIds = Array.from(new Set(
    nudges
      .filter((nudge) => nudge.status === 'pending' && !isSilentPrepNudge(nudge))
      .map((nudge) => nudge.id)
      .filter(Boolean),
  ))
  const results = await Promise.all(pendingIds.map((nudgeId) => markCoachNudgeShown(nudgeId)))
  return results.filter((nudge): nudge is CoachNudge => nudge !== null)
}

export async function recordCoachNudgeFeedback(
  nudgeId: string,
  body: { outcome: CoachFeedbackOutcome; notes?: string },
): Promise<{ ok: boolean; nudge_id: string; status: string } | null> {
  try {
    return await apiFetch<{ ok: boolean; nudge_id: string; status: string }>(`/api/coach/nudges/${encodeURIComponent(nudgeId)}/feedback`, {
      method: 'POST',
      body: JSON.stringify(body),
    })
  } catch {
    return null
  }
}

export async function startCoachNudgeAction(nudgeId: string): Promise<CoachNudgeStartResponse | null> {
  try {
    return await apiFetch<CoachNudgeStartResponse>(`/api/coach/nudges/${encodeURIComponent(nudgeId)}/start`, {
      method: 'POST',
    })
  } catch {
    return null
  }
}

export async function getCoachNudgeReplay(nudgeId: string): Promise<CoachNudgeReplay | null> {
  try {
    return await apiFetch<CoachNudgeReplay>(`/api/coach/nudges/${encodeURIComponent(nudgeId)}/replay`)
  } catch {
    return null
  }
}

export async function getCoachNudgeDraft(nudgeId: string): Promise<CoachNudgeDraft | null> {
  try {
    return await apiFetch<CoachNudgeDraft>(`/api/coach/nudges/${encodeURIComponent(nudgeId)}/draft`)
  } catch {
    return null
  }
}

export async function confirmCoachNudgeDraft(
  nudgeId: string,
  attemptId: string,
): Promise<CoachNudgeDraftConfirmation | null> {
  try {
    return await apiFetch<CoachNudgeDraftConfirmation>(`/api/coach/nudges/${encodeURIComponent(nudgeId)}/draft/confirm`, {
      method: 'POST',
      body: JSON.stringify({ attempt_id: attemptId }),
    })
  } catch {
    return null
  }
}

export async function getCoachSkills(): Promise<Array<Record<string, any>> | null> {
  try {
    return await apiFetch<Array<Record<string, any>>>('/api/coach/skills')
  } catch {
    return null
  }
}

export async function getCoachPreferences(): Promise<CoachPreferences | null> {
  try {
    return await apiFetch<CoachPreferences>('/api/coach/preferences')
  } catch {
    return null
  }
}

export async function updateCoachPreferences(patch: Partial<CoachPreferences>): Promise<CoachPreferences | null> {
  try {
    return await apiFetch<CoachPreferences>('/api/coach/preferences', {
      method: 'PATCH',
      body: JSON.stringify(patch),
    })
  } catch {
    return null
  }
}

export async function listCoachInsights(
  status: 'active' | 'all' | 'discussed' | 'dismissed' = 'active',
  limit = 10,
): Promise<CoachInsightsResponse | null> {
  try {
    const qs = new URLSearchParams({ status, limit: String(limit) })
    return await apiFetch<CoachInsightsResponse>(`/api/coach/insights?${qs.toString()}`)
  } catch {
    return null
  }
}

export async function refreshCoachInsights(): Promise<CoachInsightRefreshResponse | null> {
  try {
    return await apiFetch<CoachInsightRefreshResponse>('/api/coach/insights/refresh', {
      method: 'POST',
    })
  } catch {
    return null
  }
}

export async function markCoachInsightShown(insightId: string): Promise<boolean> {
  try {
    await apiFetch(`/api/coach/insights/${encodeURIComponent(insightId)}/shown`, {
      method: 'POST',
    })
    return true
  } catch {
    return false
  }
}

export async function respondToCoachInsight(
  insightId: string,
  body: { action: 'discuss' | 'dismiss' | 'inaccurate' | 'snooze'; reply_text?: string; reason?: string },
): Promise<CoachInsightRespondResponse | null> {
  try {
    return await apiFetch<CoachInsightRespondResponse>(
      `/api/coach/insights/${encodeURIComponent(insightId)}/respond`,
      {
        method: 'POST',
        body: JSON.stringify(body),
      },
    )
  } catch {
    return null
  }
}

export async function deleteCoachInsight(insightId: string): Promise<boolean> {
  try {
    await apiFetch(`/api/coach/insights/${encodeURIComponent(insightId)}`, {
      method: 'DELETE',
    })
    return true
  } catch {
    return false
  }
}

export async function batchDeleteCoachInsights(
  ids: string[],
): Promise<{ ok: boolean; deleted_ids: string[]; deleted_count: number } | null> {
  if (ids.length === 0) return { ok: true, deleted_ids: [], deleted_count: 0 }
  try {
    return await apiFetch<{ ok: boolean; deleted_ids: string[]; deleted_count: number }>(
      '/api/coach/insights/batch-delete',
      {
        method: 'POST',
        body: JSON.stringify({ ids }),
      },
    )
  } catch {
    return null
  }
}

export function detectCoachChatEvent(text: string): CoachEventType | null {
  const normalized = text.trim().toLowerCase()
  if (!normalized) return null
  if (/(自杀|不想活|伤害自己|结束生命|suicide|self-harm)/i.test(normalized)) {
    return 'chat.frustration_detected'
  }
  if (/(太多了|不知道先做什么|无从下手|来不及|任务太多|压得喘不过气|overwhelmed|too much|where to start)/i.test(normalized)) {
    return 'chat.overload_detected'
  }
  if (/(很差|我太差|废物|崩溃|烦死|气死|失败|做不到|讨厌学习|frustrated|angry|hopeless|i suck|i'm bad)/i.test(normalized)) {
    return 'chat.frustration_detected'
  }
  if (/(学不进去|不想学|没动力|坚持不下去|不想继续|太累了|cannot study|can't study|no motivation)/i.test(normalized)) {
    return 'chat.low_motivation_detected'
  }
  return null
}
