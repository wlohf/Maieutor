import { apiFetch } from './apiClient'
import type { PlanContextSources, PlanGenerateOptions } from './planApi'

export interface DashboardAction {
  type: string
  title: string
  item_id: number
}

export interface DashboardData {
  today: string
  today_task_count: number
  today_pending_count: number
  today_completed_count: number
  due_review_count: number
  today_pomodoro_count: number
  today_study_minutes: number
  today_mission?: {
    kind: 'review' | 'task' | 'focus' | 'reflection' | 'setup' | string
    title: string
    reason: string
    cta: string
    route: string
    estimated_minutes: number
    active_recall_prompt: string
  }
  recommended_actions: DashboardAction[]
  today_tasks: Array<{ id: number; title: string; task_type?: string; status: string }>
}

export type PracticeWay = 'explanation' | 'quiz' | 'review' | 'application'

/** Facts behind one concept dot; no estimate is derived from them (D5). */
export interface ConceptFact {
  id: number
  name: string
  ways: PracticeWay[]
  attention: 'due' | 'missed' | null
  last_evidence_at: string | null
}

/** The dot-level part of a chapter projection, as stored on action results. */
export interface ChapterProgressSnapshot {
  chapter_id: number
  observed_concepts: number
  total_concepts: number
  source_counts: Record<PracticeWay, number>
  reason: string
  concepts?: ConceptFact[]
}

export interface ChapterMasteryProjection extends Partial<ChapterProgressSnapshot> {
  estimate: number | null
  reason: string
  coverage: number
  confidence: number
  observed_concepts: number
  total_concepts: number
  source_counts: { quiz: number; review: number; application: number; explanation: number }
  model_version: string
  evidence_insufficient: boolean
  as_of: string
}

export interface MasteryMapData {
  materials: Array<{
    material_id: number
    material_title: string
    average_mastery: number | null
    chapter_count: number
    chapters: Array<{
      chapter_id: number
      chapter_title: string
      mastery_level: number | null
      mastery_projection?: ChapterMasteryProjection
      band: 'weak' | 'medium' | 'strong' | string
    }>
  }>
  weak_points: Array<{
    material_title: string
    chapter_title: string
    mastery_level: number | null
      mastery_projection?: ChapterMasteryProjection
  }>
}

export interface ProgressMaterialItem {
  material_id: number
  title: string
  is_textbook: boolean
  profile_source?: string | null
  textbook_confidence: number
  chapter_count: number
  chapter_progress: number | null
  chapter_completion: number | null
  practice_correct_rate: number
  question_type_coverage?: number
  wrong_fix_rate: number
  task_completion_rate?: number
  task_type_coverage?: number
  task_execution_quality?: number
  output_quality: number
  overall_progress: number | null
  structure?: any
}

export interface ProgressEngineData {
  total_progress: number | null
  material_count: number
  weights?: {
    chapter: number
    quiz: number
    wrong: number
    output: number
  }
  materials: ProgressMaterialItem[]
}

export interface EvaluationConcept {
  concept_id: number
  name: string
  verdict: 'covered' | 'partial' | 'missing' | 'wrong'
}

export interface FeedbackComparison {
  comparable: boolean
  reason: string | null
  previous_id?: number
  previous_at?: string
  kind?: 'evaluation' | 'quiz'
  changes: Array<{ concept_id: number; name: string; before: string; after: string;
    change: 'improved' | 'needs_attention' | 'unchanged' }>
}

export interface OutputEvalResult {
  study_session_id?: number | null
  comparison?: FeedbackComparison | null
  next_step?: { kind: 'quiz' | 'revise'; chapter_id: number | null; material_id: number | null;
    focus_concepts: Array<{ id: number; name: string }>; review_at: string | null } | null
  evaluation_id?: number
  attempt_id?: string | null
  output_text?: string | null
  rubric?: string | null
  grounding?: 'chapter_text' | 'key_points' | 'task_only' | null
  chapter_id?: number | null
  chapter_title?: string | null
  concepts?: EvaluationConcept[]
  source_ref?: Record<string, unknown> | null
  evaluator?: { provider: string; model: string; prompt_version: string } | null
  passed?: boolean | null
  task_completed_now?: boolean
  mastery_before?: number | null
  mastery_after?: number | null
  mastery_reason?: string
  mastery_model_version?: string | null
  mastery_projection?: { coverage: number; confidence: number; observed_concepts: number; total_concepts: number } | null
  progress_before?: ChapterProgressSnapshot | null
  progress_after?: ChapterProgressSnapshot | null
  created_at?: string
  task?: import('../sync/syncProtocol').ServerEntity
  day_progress?: { done: number; total: number; all_done_now: boolean } | null
  task_id: number
  task_title: string
  score: number
  strengths: string[]
  gaps: string[]
  next_actions: string[]
  verdict: string
}

export async function getDashboard(): Promise<DashboardData> {
  return await apiFetch<DashboardData>('/api/learning/dashboard')
}

export async function getMasteryMap(): Promise<MasteryMapData> {
  return await apiFetch<MasteryMapData>('/api/learning/mastery-map')
}

export async function getProgressEngine(
  includeNonTextbook = false,
  weights?: { chapter: number; quiz: number; wrong: number; output: number }
): Promise<ProgressEngineData> {
  const query = new URLSearchParams()
  query.set('include_non_textbook', includeNonTextbook ? 'true' : 'false')
  if (weights) {
    query.set('w_chapter', String(weights.chapter))
    query.set('w_quiz', String(weights.quiz))
    query.set('w_wrong', String(weights.wrong))
    query.set('w_output', String(weights.output))
  }
  return await apiFetch<ProgressEngineData>(`/api/learning/progress-engine?${query.toString()}`)
}

export async function analyzeMaterialForProgress(materialId: number): Promise<{
  material_id: number
  is_textbook: boolean
  confidence: number
  created_chapters: number
  chapter_count: number
}> {
  return await apiFetch(`/api/learning/materials/${materialId}/analyze`, { method: 'POST' })
}

export async function setMaterialClassification(materialId: number, isTextbook: boolean): Promise<boolean> {
  await apiFetch(`/api/learning/materials/${materialId}/classification`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ is_textbook: isTextbook }),
  })
  return true
}

export async function getMaterialLearningPlan(materialId: number): Promise<{
  material_id: number
  material_title: string
  chapter_path: Array<{
    chapter_id: number
    chapter_title: string
    mastery_level: number | null
      mastery_projection?: ChapterMasteryProjection
    question_count: number
    question_types: string[]
    wrong_count: number
    priority: 'high' | 'medium' | 'low' | string
  }>
  training_pack: Array<{
    question_type: string
    total: number
    wrong: number
    difficulty: string
    suggest_count: number
  }>
}> {
  return await apiFetch(`/api/learning/progress-engine/materials/${materialId}/plan`)
}

export interface ProgressTaskProposalResult {
  material_id: number
  status: 'pending' | 'nothing_to_add' | 'no_tasks' | 'nothing_to_change'
  proposal: { id: number; status: string } | null
  goal_id: number | null
  created_task_count?: number
  rescheduled?: number
  days?: number
  focus_mode?: string
}

export async function generateTrainingTasks(materialId: number, questionTypes?: string[]): Promise<ProgressTaskProposalResult> {
  return await apiFetch(`/api/learning/progress-engine/materials/${materialId}/generate-training-tasks`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ material_id: materialId, question_types: questionTypes || [] }),
  })
}

export async function generate7DayPlan(materialId: number, days = 7): Promise<ProgressTaskProposalResult> {
  return await apiFetch(`/api/learning/progress-engine/materials/${materialId}/generate-7day-plan?days=${days}`, {
    method: 'POST',
  })
}

export async function adaptiveReplan(materialId: number, params?: {
  days?: number
  focus_mode?: 'balanced' | 'weak_first' | 'output_first'
}): Promise<ProgressTaskProposalResult> {
  return await apiFetch(`/api/learning/progress-engine/materials/${materialId}/adaptive-replan`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      days: params?.days ?? 7,
      focus_mode: params?.focus_mode ?? 'balanced',
    }),
  })
}

export interface OutputEvaluateInput {
  task_id: number
  output_text: string
  rubric?: string
  mark_task_completed?: boolean
  study_session_id?: number
  task_version?: number
  attempt_id?: string
}

export interface InterviewAttemptRecord {
  id: number
  task_id: number
  created_at: string
  question_id: string
  primary_question: string
  primary_answer: string
  followup_question: string
  followup_answer: string
  hint_used: boolean
  score: number
  verdict: string
  strengths: string[]
  gaps: string[]
  next_actions: string[]
  oral_only: true
  engineering_mastery_verified: false
  remediation: { actions: string[]; due_date: string; confirmed_at: string; status: string } | null
}

export async function getTaskInterviewAttempts(taskId: number): Promise<InterviewAttemptRecord[]> {
  const response = await apiFetch<{ attempts: InterviewAttemptRecord[] }>(`/api/learning/interview-attempts?task_id=${taskId}`)
  return response.attempts
}

export async function confirmInterviewRemediation(
  evaluationId: number, actions: string[], dueDate: string,
): Promise<{ id: number; remediation: NonNullable<InterviewAttemptRecord['remediation']> }> {
  return apiFetch(`/api/learning/interview-attempts/${evaluationId}/remediation`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ actions, due_date: dueDate, confirm: true }),
  })
}

export async function getTaskEvaluations(taskId: number): Promise<OutputEvalResult[]> {
  const response = await apiFetch<{ evaluations: OutputEvalResult[] }>(`/api/learning/evaluations?task_id=${taskId}`)
  return response.evaluations
}

export async function evaluateTaskOutput(data: OutputEvaluateInput): Promise<OutputEvalResult> {
  return await apiFetch<OutputEvalResult>('/api/learning/evaluate-output', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}

export interface LearningAnalysisResponse {
  material_id: number
  is_textbook: boolean
  confidence: number
  created_chapters: number
  chapter_count: number
  status: 'ok' | 'partial' | 'no_chapters' | 'no_text' | 'already_planned'
  chapter_source: string
  ai: 'ok' | 'failed' | 'not_configured' | 'skipped'
  coverage: { chapters: number; chapters_with_points: number; truncated: boolean }
  proposal: { id: number; status: string } | null
  goal_id?: number | null
  next_task?: { id: number; title: string; planned_date?: string | null } | null
}

export async function startLearningPipeline(materialId: number): Promise<LearningAnalysisResponse> {
  return apiFetch<LearningAnalysisResponse>(`/api/learning/materials/${materialId}/start-learning`, { method: 'POST' })
}

// Batch endpoint only analyzes materials and returns drafts. Creating goals/tasks
// requires explicit per-proposal confirmation; it does NOT auto-create tasks.
export type BatchLearningResult = Partial<LearningAnalysisResponse> & {
  material_id: number
  material_title?: string | null
  error?: string
  proposal?: { id: number; status: string } | null
}

export async function startBatchLearningPipeline(materialIds: number[]): Promise<{
  results: BatchLearningResult[]
  total_tasks: number
}> {
  return await apiFetch('/api/learning/materials/batch-start-learning', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ material_ids: materialIds }),
  })
}

export interface DailyPlanGenerateResponse {
  date: string
  content: string
  item_count: number
  base_version: number
  saved: false
  items: Array<{ type: string; emoji: string; label: string; priority: number; id: number }>
  generator?: 'llm' | 'rules' | string
  fallback_reason?: string | null
  context_sources?: PlanContextSources
}

export async function generateDailyPlan(
  date: string,
  options?: PlanGenerateOptions,
): Promise<DailyPlanGenerateResponse> {
  const hasBody = Boolean(options && (options.mode || options.focus_hint))
  return await apiFetch<DailyPlanGenerateResponse>(`/api/plans/generate/${date}`, {
    method: 'POST',
    ...(hasBody ? { body: JSON.stringify(options) } : {}),
  })
}
