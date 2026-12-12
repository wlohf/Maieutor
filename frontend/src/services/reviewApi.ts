import { apiFetch } from './apiClient'
import { beginReviewAttempt, submitReviewAttempt, pendingReviewAttempt } from './reviewAttempt'

export type HonestReviewStatus =
  | 'independent_mastered'
  | 'assisted_correct'
  | 'pending_independent_retest'
  | 'self_rated'
  | 'assisted'
  | 'unverified'

export interface ReviewHelp {
  used_hint?: boolean | null
  answer_revealed_before_attempt?: boolean
}

export interface ConceptLineageNode {
  id?: number | null
  name: string
  relation_type?: 'prerequisite' | 'next' | 'related' | string
  relation_hint?: string
  description?: string
}

export interface ConceptLineage {
  current: {
    id?: number | null
    name: string
    description?: string
  }
  prerequisites: ConceptLineageNode[]
  related_or_next: ConceptLineageNode[]
  lineage_prompt?: string
}

export interface VariantReviewQuestion {
  id: number
  type: 'choice' | 'short_answer'
  question: string
  options?: string[] | null
  correct_answer?: string | null
  reference_answer?: string | null
  explanation?: string | null
  hint?: string | null
  is_variant?: boolean
  original_question_excerpt?: string | null
}

export interface ReviewTaskItem extends ReviewHelp {
  task_id: number
  item_type: 'question' | 'chapter' | string
  item_id: number
  scheduled_date?: string | null
  interval_days?: number | null
  ease_factor?: number | null
  repetitions?: number | null
  status?: string | null
  content: string
  chapter_title: string
  mastery_status: 'not_mastered' | 'partial' | 'mastered' | null
  honest_status?: HonestReviewStatus | string | null
  honest_status_label?: string | null
  wrong_count: number
  review_count: number
  chapter_mastery_level?: number | null
  mastery_status_before?: string | null
  mastery_status_after?: string | null
  progress_before?: import('./learningApi').ChapterProgressSnapshot | null
  progress_after?: import('./learningApi').ChapterProgressSnapshot | null
  last_wrong_at?: string | null
  next_review_at?: string | null
}

export async function listReviewTasks(
  scope: 'due' | 'all' = 'due',
  itemType: 'all' | 'question' | 'chapter' = 'all'
): Promise<ReviewTaskItem[]> {
  return await apiFetch<ReviewTaskItem[]>(`/api/review/tasks?scope=${scope}&item_type=${itemType}`)
}

/** Call when the learner opens a review task; an unconfirmed earlier attempt is kept for retry. */
export function beginReviewTask(taskId: number) {
  beginReviewAttempt(`/api/review/tasks/${taskId}/complete`)
  beginReviewAttempt(`/api/review/${taskId}/submit`)
}

export async function completeReviewTask(
  taskId: number,
  quality: number,
  coachActionAttemptId?: string | null,
  userAnswer?: string,
  options?: ReviewHelp & { lineage_explanation?: string; expected_due_at?: string | null },
): Promise<ReviewTaskItem | null> {
  return submitReviewAttempt<ReviewTaskItem>(`/api/review/tasks/${taskId}/complete`, {
    quality,
    coach_action_attempt_id: coachActionAttemptId ?? null,
    user_answer: userAnswer?.slice(0, 500) ?? null,
    used_hint: options?.used_hint,
    answer_revealed_before_attempt: options?.answer_revealed_before_attempt,
    expected_due_at: options?.expected_due_at ?? undefined,
    ...(options?.lineage_explanation ? { lineage_explanation: options.lineage_explanation.slice(0, 600) } : {}),
  })
}

export async function skipReviewTask(taskId: number): Promise<boolean> {
  try {
    await apiFetch(`/api/review/tasks/${taskId}/skip`, { method: 'POST' })
    return true
  } catch {
    return false
  }
}

export async function deleteReviewTask(taskId: number): Promise<boolean> {
  try {
    await apiFetch(`/api/review/tasks/${taskId}`, { method: 'DELETE' })
    return true
  } catch {
    return false
  }
}

export async function getDueReviewCount(): Promise<number> {
  const data = await apiFetch<{ due_count: number }>('/api/review/due-count')
  return data.due_count ?? 0
}

export interface ReviewContent {
  item_type?: 'question' | 'chapter' | string
  pending_answers?: Record<number, string>
  concept_lineage?: ConceptLineage | null
  lineage_step?: { prompt: string; current_concept: string } | null
  variant_question?: VariantReviewQuestion | null
  summary: string[]
  questions: VariantReviewQuestion[]
}

export interface ReviewResult {
  score: number
  quality: number
  feedback: string
  next_review_date: string
}

export async function getReviewContent(taskId: number): Promise<ReviewContent> {
  const pending = pendingReviewAttempt(`/api/review/${taskId}/submit`)
  if (pending && !pending.done && Array.isArray(pending.body.answers)) {
    const answers = pending.body.answers as Array<{ question: string; answer: string }>
    return { summary: ['上次提交的结果尚未确认，已恢复原题目和答案，请重试提交。'],
      questions: answers.map((a, id) => ({ id, type: 'short_answer', question: a.question })),
      pending_answers: Object.fromEntries(answers.map((a, id) => [id, a.answer])) }
  }
  return apiFetch<ReviewContent>(`/api/review/${taskId}/content`)
}

export async function submitReviewAnswers(
  taskId: number,
  data: { answers: Array<{ question: string; answer: string }>; coach_action_attempt_id?: string | null },
): Promise<ReviewResult> {
  return submitReviewAttempt<ReviewResult>(`/api/review/${taskId}/submit`, data)
}
