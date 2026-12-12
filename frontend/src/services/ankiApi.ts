import { apiFetch } from './apiClient'
import { fetchAllPages } from './pagedCollection'
import { beginReviewAttempt, submitReviewAttempt } from './reviewAttempt'

export interface AnkiCardItem {
  id: number
  front: string
  back: string
  source: 'manual' | 'ai' | string
  category?: string | null
  tags?: string | null
  tags_source?: 'auto' | 'manual' | string | null
  ai_classified_at?: string | null
  note?: string | null
  chapter_id?: number | null
  concept_id?: number | null
  source_conversation_id?: number | null
  evidence_message_ids?: number[]
  distill_tier?: 'explicit_self_report' | 'verified_gap' | string | null
  retracted_at?: string | null
  due_at?: string | null
  interval_days: number
  ease_factor: number
  repetitions: number
  last_quality?: number | null
  created_at?: string | null
}

export interface AnkiQueueResponse {
  new_cards: AnkiCardItem[]
  review_cards: AnkiCardItem[]
}

export async function listAnkiCards(scope: 'due' | 'all' = 'due', limit = 50): Promise<AnkiCardItem[]> {
  const cards = await fetchAllPages<AnkiCardItem>(`/api/anki/cards?scope=${scope}`)
  return limit > 0 ? cards.slice(0, limit) : cards
}

export async function createAnkiCard(data: {
  front: string
  back: string
  wrong_question_id?: number
  category?: string
  tags?: string
  note?: string
}): Promise<AnkiCardItem | null> {
  try {
    return await apiFetch<AnkiCardItem>('/api/anki/cards', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    })
  } catch {
    return null
  }
}

export async function updateAnkiCard(
  cardId: number,
  data: { front?: string; back?: string; category?: string; tags?: string; note?: string },
): Promise<AnkiCardItem> {
  return await apiFetch<AnkiCardItem>(`/api/anki/cards/${cardId}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}

export async function deleteAnkiCard(cardId: number): Promise<void> {
  await apiFetch(`/api/anki/cards/${cardId}`, { method: 'DELETE' })
}

export async function retractAnkiCard(
  cardId: number,
  reason?: string,
): Promise<{ ok: boolean; card: AnkiCardItem }> {
  return await apiFetch<{ ok: boolean; card: AnkiCardItem }>(`/api/anki/cards/${cardId}/retract`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(reason ? { reason } : {}),
  })
}

/** Call when a card is shown for review; an unconfirmed earlier attempt is kept for retry. */
export function beginAnkiReview(cardId: number) {
  beginReviewAttempt(`/api/anki/cards/${cardId}/review`)
}

export async function reviewAnkiCard(cardId: number, quality: number, dueAt?: string | null): Promise<AnkiCardItem | null> {
  return submitReviewAttempt<AnkiCardItem>(`/api/anki/cards/${cardId}/review`, { quality, expected_due_at: dueAt ?? undefined })
}

export async function aiGenerateAnkiCards(data: {
  topic: string
  source_text?: string
  count?: number
  tags?: string
}): Promise<{ created: number; cards: AnkiCardItem[] } | null> {
  try {
    return await apiFetch<{ created: number; cards: AnkiCardItem[] }>('/api/anki/cards/ai-generate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    })
  } catch {
    return null
  }
}

export async function getAnkiQueue(newLimit = 20, reviewLimit = 100): Promise<AnkiQueueResponse | null> {
  try {
    return await apiFetch<AnkiQueueResponse>(`/api/anki/queue?new_limit=${newLimit}&review_limit=${reviewLimit}`)
  } catch {
    return null
  }
}

export async function exportAnkiCardsCSV(): Promise<{ filename: string; csv: string; count: number } | null> {
  try {
    return await apiFetch<{ filename: string; csv: string; count: number }>('/api/anki/cards/export')
  } catch {
    return null
  }
}

export async function importAnkiCardsCSV(csvText: string): Promise<{ created: number; skipped: number } | null> {
  try {
    return await apiFetch<{ created: number; skipped: number }>('/api/anki/cards/import', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ csv_text: csvText }),
    })
  } catch {
    return null
  }
}

export async function autoTagUnclassifiedAnkiCards(
  limit = 25,
): Promise<{ processed: number; updated: number; cards: AnkiCardItem[] } | null> {
  try {
    return await apiFetch<{ processed: number; updated: number; cards: AnkiCardItem[] }>(
      `/api/anki/cards/auto-tag-unclassified?limit=${limit}`,
      { method: 'POST' },
    )
  } catch {
    return null
  }
}

export async function autoTagAnkiCard(cardId: number): Promise<AnkiCardItem | null> {
  try {
    return await apiFetch<AnkiCardItem>(`/api/anki/cards/${cardId}/auto-tag`, { method: 'POST' })
  } catch {
    return null
  }
}
