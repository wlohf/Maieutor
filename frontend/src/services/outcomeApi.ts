import { apiFetch } from './apiClient'

export type GoalAssessmentMode = 'goal_based' | 'interview' | 'past_exam' | 'practice' | 'source_based'

export interface GoalOutcomePolicy {
  goal_id: number
  mode: GoalAssessmentMode
  source_material_id: number | null
  daily_remediation_limit: 1 | 2
  auto_schedule: boolean
  retest_delay_days: number
  configured: boolean
}

export interface OutcomeRetest {
  id: number
  goal_id: number
  task_id: number
  evaluation_id: number
  mode: GoalAssessmentMode
  due_date: string
  status: 'scheduled' | 'needs_question' | 'awaiting_review' | 'passed' | 'failed'
  question_id: number | null
  question_text: string | null
  source_ref: { flow?: string; type?: string; question_id?: number; revision?: string; trusted_answer_key?: boolean; options?: string[] | null } | null
  suggested_question?: PracticeQuestion
  response_text?: string | null
  response_score: number | null
  answer_without_hints: boolean | null
  evidence_kind: string | null
  evidence_quality: string | null
  mastery_status: string
  readiness?: { ready: boolean; pending_remediation: number; effective_due_date: string; reason: string; tasks?: Array<{ id: number; title: string; sync_version: number; completed: boolean }> }
}

export interface BoundedRemediationResult {
  created: Array<{ id: number; planned_date: string; title: string }>
  existing: Array<{ id: number; planned_date: string; title: string }>
  retest: OutcomeRetest | null
  reason: 'scheduled' | 'assessment_passed'
}

export function getGoalOutcomePolicy(goalId: number): Promise<GoalOutcomePolicy> {
  return apiFetch('/api/learning/outcomes/goals/' + goalId + '/policy')
}

export function saveGoalOutcomePolicy(goalId: number, value: Omit<GoalOutcomePolicy, 'goal_id' | 'configured'>): Promise<GoalOutcomePolicy> {
  return apiFetch('/api/learning/outcomes/goals/' + goalId + '/policy', {
    method: 'PUT', body: JSON.stringify(value),
  })
}

export async function getGoalOutcomeRetests(goalId: number): Promise<OutcomeRetest[]> {
  const response = await apiFetch<{ retests: OutcomeRetest[] }>('/api/learning/outcomes/retests?goal_id=' + goalId)
  return response.retests
}

export async function getAllOutcomeRetests(options?: { readyOnly?: boolean; limit?: number }): Promise<OutcomeRetest[]> {
  const params = new URLSearchParams()
  if (options?.readyOnly) params.set('ready_only', 'true')
  params.set('limit', String(options?.limit ?? 100))
  const response = await apiFetch<{ retests: OutcomeRetest[] }>('/api/learning/outcomes/retests?' + params.toString())
  return response.retests
}

export function createBoundedRemediation(evaluationId: number, actions?: string[]): Promise<BoundedRemediationResult> {
  return apiFetch('/api/learning/outcomes/evaluations/' + evaluationId + '/remediate', {
    method: 'POST',
    body: JSON.stringify({ actions: actions?.length ? actions : undefined }),
  })
}

export function submitOutcomeRetest(
  retestId: number, answerText: string, withoutHints: boolean, questionText?: string,
  source?: Pick<PracticeQuestion, 'question_id' | 'revision'>,
  displayId?: string,
): Promise<OutcomeRetest> {
  return apiFetch('/api/learning/outcomes/retests/' + retestId + '/answer', {
    method: 'POST',
    body: JSON.stringify({
      answer_text: answerText, without_hints: withoutHints,
      display_id: displayId,
      question_text: questionText?.trim() || undefined,
      question_ref: source && { question_id: source.question_id, revision: source.revision },
    }),
  })
}

export function attachOutcomeRetestReview(retestId: number, evaluationId: number): Promise<OutcomeRetest> {
  return apiFetch('/api/learning/outcomes/retests/' + retestId + '/review', {
    method: 'POST', body: JSON.stringify({ evaluation_id: evaluationId }),
  })
}

export interface PracticeQuestion {
  question_id: number
  revision: string
  question_text: string
  question_type: string
  options: string[] | null
  has_answer_key: boolean
  criterion_version?: string | null
  tags_verified?: boolean
}

export interface PracticeAttempt {
  evaluation_id: number
  output_text: string
  score: number | null
  passed: boolean | null
  hint_exposure: 'none' | 'assisted' | 'unknown'
  next_actions: string[]
  source_ref: PracticeQuestion | null
}

export interface TaskPractice {
  task_title: string
  goal_id: number
  material_id: number | null
  questions: PracticeQuestion[]
  next_after_id: number | null
  remediation_parent_id: number | null
  latest_attempt: PracticeAttempt | null
  retest: OutcomeRetest | null
  feedback: string | null
}

export function importTaskQuestions(taskId: number, csvText: string): Promise<{ added: number; duplicates: number; first_question_id: number }> {
  return apiFetch('/api/learning/outcomes/tasks/' + taskId + '/question-bank', {
    method: 'POST', body: JSON.stringify({ csv_text: csvText }),
  })
}

export function startSamplePractice(): Promise<{ task_id: number; goal_id: number }> {
  return apiFetch('/api/learning/outcomes/starter', { method: 'POST' })
}

export function getTaskPractice(taskId: number, afterId = 0, evaluationId?: number): Promise<TaskPractice> {
  const params = new URLSearchParams({ after_id: String(afterId) })
  if (evaluationId) params.set('evaluation_id', String(evaluationId))
  return apiFetch('/api/learning/outcomes/tasks/' + taskId + '/questions?' + params)
}

export function submitPractice(taskId: number, question: PracticeQuestion, answer: string, withoutHints: boolean, requestId: string, displayId?: string): Promise<PracticeAttempt> {
  return apiFetch('/api/learning/outcomes/tasks/' + taskId + '/attempts', {
    method: 'POST',
    body: JSON.stringify({
      attempt_id: requestId, display_id: displayId, question_ref: { question_id: question.question_id, revision: question.revision },
      answer_text: answer, hint_exposure: withoutHints ? 'none' : 'assisted',
    }),
  })
}

export function recordQuestionDisplay(taskId: number, body: {
  display_id: string; question_ref: Pick<PracticeQuestion, 'question_id' | 'revision'>
  retest_id?: number; feedback_evaluation_id?: number
}): Promise<{ event_id: number; solution_exposed: boolean }> {
  return apiFetch(`/api/learning/outcomes/tasks/${taskId}/exposures`, {
    method: 'POST', body: JSON.stringify(body), quiet: true, timeoutMs: 3000,
  })
}

type PracticeSource = { question_id: number; revision: string; evaluation_id: number }
export interface DiscriminationPlan {
  mode: 'unavailable' | 'interleaved_discrimination' | 'separate_worked_examples'
  grants_mastery: false
  prompts: Array<PracticeSource & { prompt_text: string; task_instruction: string }>
  worked_examples: Array<PracticeSource & { method_name: string; worked_example: string }>
}

export function getDiscriminationPlan(taskId: number): Promise<DiscriminationPlan> {
  return apiFetch(`/api/learning/outcomes/tasks/${taskId}/discrimination`)
}

export interface TaskArtifact {
  submission_id: string
  artifact_ref: { uri: string; evaluation_id?: number | null; review_ref?: string } | string
  artifact_status: string
  criterion_version: string
  verification_passed?: boolean
  result_verified: boolean
  formal_pass: boolean
  partial_coverage?: boolean
  verified_result_criteria?: string[]
  revoked: boolean
}

const artifactsPath = (taskId: number) => `/api/learning/outcomes/tasks/${taskId}/artifacts`

export function getTaskArtifacts(taskId: number): Promise<{ items: TaskArtifact[]; criteria: string[] }> {
  return apiFetch(artifactsPath(taskId))
}

export function submitTaskArtifact(taskId: number, artifactRef: string, evaluationId?: number): Promise<TaskArtifact> {
  return apiFetch(artifactsPath(taskId), {
    method: 'POST', body: JSON.stringify({ artifact_ref: artifactRef, evaluation_id: evaluationId }),
  })
}

export function revokeTaskArtifact(taskId: number, submissionId: string): Promise<{ revoked: boolean }> {
  return apiFetch(`${artifactsPath(taskId)}/${encodeURIComponent(submissionId)}/revoke`, { method: 'POST' })
}

export function rebuildTaskArtifacts(taskId: number): Promise<{ projected_evidence_rows: number; skipped_revoked: number }> {
  return apiFetch(`${artifactsPath(taskId)}/rebuild`, { method: 'POST' })
}

export function reviewTaskArtifact(submissionId: string, review: {
  criterion_version: string; artifact_ref: string; review_ref: string; covered_criteria: string[]; verification_passed: boolean
  author_attribution: string; assistance_level: string
}): Promise<Pick<TaskArtifact, 'artifact_status' | 'formal_pass'>> {
  return apiFetch(`/api/learning/outcomes/artifacts/${encodeURIComponent(submissionId)}/review`, {
    method: 'POST', body: JSON.stringify(review),
  })
}
