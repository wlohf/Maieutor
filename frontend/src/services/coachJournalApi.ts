import { apiFetch } from './apiClient'

export interface JournalEvidence { source: string; version: string; quote?: string; label?: string }
export interface RememberedMemory { id: number; value: string; evidence?: unknown }
export interface CoachJournal {
  id: number
  local_date: string
  body: string
  mode: 'model' | 'template'
  evidence_refs: JournalEvidence[]
  remembered: RememberedMemory[]
  pending_count: number
  created_at?: string | null
}
export interface CoachJournalPage { items: CoachJournal[]; total: number }

export const getYesterdayJournal = () => apiFetch<CoachJournal | null>('/api/coach/journal/yesterday')
export const listCoachJournals = (offset = 0) => apiFetch<CoachJournalPage>(`/api/coach/journal?limit=30&offset=${offset}`)
export const deleteCoachJournal = (id: number) => apiFetch<{ deleted: boolean }>(`/api/coach/journal/${id}`, { method: 'DELETE' })
export const batchDeleteCoachJournals = (ids: number[]) =>
  apiFetch<{ ok: boolean; deleted_ids: number[]; deleted_count: number }>('/api/coach/journal/batch-delete', {
    method: 'POST',
    body: JSON.stringify({ ids }),
  })
export const undoSleepMemory = (id: number) => apiFetch<{ id: number; status: string }>(`/api/memory/memories/${id}/undo-auto`, { method: 'POST' })
export const restoreSleepMemory = (id: number) => apiFetch<{ id: number; status: string }>(`/api/memory/memories/${id}/restore-auto`, { method: 'POST' })
