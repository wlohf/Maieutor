import { apiFetch } from './apiClient'
import { fetchAllPages } from './pagedCollection'
import { beginReviewAttempt, submitReviewAttempt } from './reviewAttempt'
import type { HonestReviewStatus, ReviewHelp } from './reviewApi'

export interface WrongQuestionItem {
  id: number
  question_id: number
  content: string
  question_type?: string | null
  answer?: string | null
  explanation?: string | null
  difficulty?: number | null
  chapter_id?: number | null
  chapter_title: string
  wrong_count: number
  mastery_status: 'not_mastered' | 'partial' | 'mastered'
  honest_status?: HonestReviewStatus | string | null
  honest_status_label?: string | null
  review_count: number
  knowledge_point?: string | null
  error_type?: string | null
  tags?: string | null
  tags_source?: 'auto' | 'manual' | string | null
  ai_classified_at?: string | null
  concept_id?: number | null
  recall_difficulty?: 'easy' | 'hard' | 'forgot' | null
  mastery_score?: number | null
  next_review_at?: string | null
  last_wrong_at?: string | null
  created_at?: string | null
  source_conversation_id?: number | null
  evidence_message_ids?: number[]
  retracted_at?: string | null
}

export async function listWrongQuestions(params?: {
  mastery_status?: string
  due_only?: boolean
}): Promise<WrongQuestionItem[]> {
  const query = new URLSearchParams()
  if (params?.mastery_status) query.set('mastery_status', params.mastery_status)
  if (params?.due_only) query.set('due_only', 'true')
  const qs = query.toString()
  return fetchAllPages<WrongQuestionItem>(`/api/wrong-questions${qs ? `?${qs}` : ''}`)
}

export async function createWrongQuestion(data: {
  content: string
  chapter_id?: number
  question_type?: string
  answer?: string
  explanation?: string
  difficulty?: number
  knowledge_point?: string
  error_type?: string
  tags?: string
}): Promise<WrongQuestionItem | null> {
  try {
    return await apiFetch<WrongQuestionItem>('/api/wrong-questions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    })
  } catch {
    return null
  }
}

export async function updateWrongQuestion(
  id: number,
  data: {
    mastery_status?: string
    next_review_at?: string
    increment_review_count?: boolean
    recall_difficulty?: 'easy' | 'hard' | 'forgot'
    knowledge_point?: string
    error_type?: string
    tags?: string
  }
): Promise<WrongQuestionItem | null> {
  try {
    return await apiFetch<WrongQuestionItem>(`/api/wrong-questions/${id}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    })
  } catch {
    return null
  }
}

/** Call when the learner starts practising a question; an unconfirmed earlier attempt is kept for retry. */
export function beginWrongQuestionReview(id: number) {
  beginReviewAttempt(`/api/wrong-questions/${id}/review`)
}

export async function reviewWrongQuestion(
  id: number,
  quality: number,
  recall_difficulty?: 'easy' | 'hard' | 'forgot',
  attempt?: ReviewHelp & { user_answer?: string },
): Promise<WrongQuestionItem | null> {
  return submitReviewAttempt<WrongQuestionItem>(`/api/wrong-questions/${id}/review`, {
    quality, recall_difficulty,
    user_answer: attempt?.user_answer?.slice(0, 500),
    used_hint: attempt?.used_hint,
    answer_revealed_before_attempt: attempt?.answer_revealed_before_attempt,
  })
}

export async function deleteWrongQuestion(id: number): Promise<boolean> {
  try {
    await apiFetch(`/api/wrong-questions/${id}`, { method: 'DELETE' })
    return true
  } catch {
    return false
  }
}

export async function retractWrongQuestion(
  id: number,
  reason?: string,
): Promise<{ ok: boolean; wrong_question: WrongQuestionItem }> {
  return await apiFetch<{ ok: boolean; wrong_question: WrongQuestionItem }>(`/api/wrong-questions/${id}/retract`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(reason ? { reason } : {}),
  })
}

export async function autoTagUnclassifiedWrongQuestions(
  limit = 25,
): Promise<{ processed: number; updated: number; items: WrongQuestionItem[] } | null> {
  try {
    return await apiFetch<{ processed: number; updated: number; items: WrongQuestionItem[] }>(
      `/api/wrong-questions/auto-tag-unclassified?limit=${limit}`,
      { method: 'POST' },
    )
  } catch {
    return null
  }
}

export async function autoTagWrongQuestion(id: number): Promise<WrongQuestionItem | null> {
  try {
    return await apiFetch<WrongQuestionItem>(`/api/wrong-questions/${id}/auto-tag`, { method: 'POST' })
  } catch {
    return null
  }
}
