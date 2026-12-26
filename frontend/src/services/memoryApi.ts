import { apiDownloadTextFile, apiFetch } from './apiClient'

export interface MemoryItem {
  id: number
  memory_key: string
  memory_value: string
  category: string
  confidence: number
  status?: 'active' | 'staged' | 'ignored' | 'superseded' | 'expired' | 'merged' | string
  is_locked?: number
  source_conversation_id?: number | null
  source_type?: string | null
  source_id?: string | number | null
  evidence?: unknown
  expires_at?: string | null
  review_status?: 'staged' | 'confirmed' | 'ignored' | 'inaccurate' | 'superseded' | 'expired' | 'merged' | string | null
  confirmed_by?: string | null
  memory_type?: string | null
  material_id?: number | null
  last_seen_at?: string | null
  fact_key?: string
  conflicts_with_id?: number | null
  resolution_reason?: string | null
  valid_from?: string | null
  valid_to?: string | null
}

export interface MemoryDeclaration {
  id: number
  memory_id: number
  subject: string
  predicate: string
  fact_key: string
  value: string
  valid_from: string | null
  valid_to: string | null
  observed_at: string | null
  confidence: number
  review_status: 'staged' | 'confirmed' | 'superseded' | 'ignored' | 'inaccurate' | 'expired' | string
  source_event_id: number | null
  source_type: string
  source_id: string | null
  evidence: unknown
  created_by: string
  model_version: string | null
  supersedes_id: number | null
  conflicts_with_id: number | null
  resolution_reason: string | null
  created_at: string | null
}

export interface MemoryConflict {
  fact_key: string
  candidate_memory_id: number
  current_memory_id: number
  candidate: MemoryDeclaration
  current: MemoryDeclaration
}

export async function createMemory(data: {
  memory_key: string
  memory_value: string
  category?: string
  confidence?: number
  expires_at?: string | null
}): Promise<MemoryItem | null> {
  try {
    return await apiFetch<MemoryItem>('/api/memory/memories', {
      method: 'POST',
      body: JSON.stringify(data),
    })
  } catch {
    return null
  }
}


export async function listMemories(): Promise<MemoryItem[]> {
  return apiFetch<MemoryItem[]>('/api/memory/memories')
}

export async function listMemoryDeclarations(id: number): Promise<MemoryDeclaration[]> {
  return apiFetch<MemoryDeclaration[]>(`/api/memory/memories/${id}/declarations`)
}

export async function listMemoryConflicts(): Promise<MemoryConflict[]> {
  return apiFetch<MemoryConflict[]>('/api/memory/conflicts')
}

export async function updateMemory(
  id: number,
  data: {
    memory_value: string
    category?: string
    confidence?: number
    status?: string
    is_locked?: number
    expires_at?: string | null
    correction_reason?: string
  }
): Promise<MemoryItem | null> {
  try {
    return await apiFetch<MemoryItem>(`/api/memory/memories/${id}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    })
  } catch {
    return null
  }
}

export async function correctMemory(
  id: number,
  data: {
    memory_value: string
    reason: string
    category?: string
    confidence?: number
    expires_at?: string | null
  },
): Promise<MemoryItem | null> {
  try {
    return await apiFetch<MemoryItem>(`/api/memory/memories/${id}/correct`, {
      method: 'POST',
      body: JSON.stringify(data),
    })
  } catch {
    return null
  }
}

let lastReviewFailure: { id: number; status?: number; message?: string } | null = null

export function consumeMemoryReviewFailure(id: number): { status?: number; message?: string } | null {
  if (!lastReviewFailure || lastReviewFailure.id !== id) return null
  const out = { status: lastReviewFailure.status, message: lastReviewFailure.message }
  lastReviewFailure = null
  return out
}

export async function reviewMemoryCandidate(
  id: number,
  decision: 'confirm' | 'ignore' | 'inaccurate',
  lock = false,
): Promise<MemoryItem | null> {
  const action = decision === 'confirm' ? 'confirm' : 'ignore'
  const payload = decision === 'confirm' ? { lock } : { reason: decision }
  lastReviewFailure = null
  try {
    return await apiFetch<MemoryItem>(`/api/agent/memory/candidates/${id}/${action}`, {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  } catch (err: unknown) {
    const status = typeof (err as { status?: unknown })?.status === 'number'
      ? (err as { status: number }).status
      : undefined
    const message = err instanceof Error ? err.message : undefined
    lastReviewFailure = { id, status, message }
    return null
  }
}

export async function expireMemories(): Promise<{ expired_count: number; memory_ids: number[] } | null> {
  try {
    return await apiFetch<{ expired_count: number; memory_ids: number[] }>('/api/memory/expire', {
      method: 'POST',
    })
  } catch {
    return null
  }
}

export async function deleteMemory(id: number): Promise<boolean> {
  try {
    await apiFetch(`/api/memory/memories/${id}`, { method: 'DELETE' })
    return true
  } catch {
    return false
  }
}

export async function batchDeleteMemories(
  ids: number[],
): Promise<{ ok: boolean; deleted_ids: number[]; deleted_count: number } | null> {
  if (ids.length === 0) return { ok: true, deleted_ids: [], deleted_count: 0 }
  try {
    return await apiFetch<{ ok: boolean; deleted_ids: number[]; deleted_count: number }>(
      '/api/memory/memories/batch-delete',
      {
        method: 'POST',
        body: JSON.stringify({ ids }),
      },
    )
  } catch {
    return null
  }
}

export type MemoryCompactionType = 'dedupe' | 'enrich' | 'abstract' | 'evolve'

export interface CompactionSourceMemory {
  id: number
  memory_key: string
  memory_value: string
  category: string
  confidence?: number
  is_locked?: number
}

export interface MemoryCompactionProposal {
  id: string
  compaction_type: MemoryCompactionType | string
  status: 'pending' | 'applied' | 'dismissed' | 'reverted' | string
  auto_applied?: boolean
  title: string
  reason: string
  target_memory_id?: number | null
  source_memory_ids: number[]
  source_memories: CompactionSourceMemory[]
  proposed_key: string
  proposed_value: string
  proposed_category: string
  proposed_confidence?: number
  merged_evidence_count?: number
  generalized_scope?: 'global' | 'material' | 'chapter' | string | null
  llm_confidence?: number | null
  merge_group_id?: string | null
  created_at?: string | null
  applied_at?: string | null
}

export interface MemoryCompactionHistoryItem {
  merge_group_id: string
  compaction_type: MemoryCompactionType | string
  auto_applied: boolean
  title: string
  reason: string
  resulting_memory_id: number
  resulting_value: string
  merged_memories: CompactionSourceMemory[]
  original_memories?: CompactionSourceMemory[]
  generalized_scope?: 'global' | 'material' | 'chapter' | string | null
  narrowed?: boolean
  can_narrow?: boolean
  applied_at: string
  reverted: boolean
}

export interface MemoryCompactionOverview {
  proposals: MemoryCompactionProposal[]
  history: MemoryCompactionHistoryItem[]
  last_scanned_at?: string | null
}

export interface MemoryCompactionScanResponse extends MemoryCompactionOverview {
  scanned_memories: number
  auto_merged_groups: number
  auto_abstracted_groups?: number
  pending_proposals: number
  reduced_entries: number
}

export async function getMemoryCompactionOverview(): Promise<MemoryCompactionOverview | null> {
  try {
    return await apiFetch<MemoryCompactionOverview>('/api/memory/compaction/proposals')
  } catch {
    return null
  }
}

export async function scanMemoryCompaction(applySafeAuto?: boolean): Promise<MemoryCompactionScanResponse | null> {
  try {
    return await apiFetch<MemoryCompactionScanResponse>('/api/memory/compaction/scan', {
      method: 'POST',
      body: JSON.stringify(applySafeAuto === undefined ? {} : { apply_safe_auto: applySafeAuto }),
    })
  } catch {
    return null
  }
}

export async function applyMemoryCompaction(
  proposalIds: string[],
): Promise<{ ok: boolean; applied_count: number; merge_group_ids: string[] } | null> {
  try {
    return await apiFetch<{ ok: boolean; applied_count: number; merge_group_ids: string[] }>(
      '/api/memory/compaction/apply',
      {
        method: 'POST',
        body: JSON.stringify({ proposal_ids: proposalIds }),
      },
    )
  } catch {
    return null
  }
}

export async function dismissMemoryCompaction(proposalId: string): Promise<boolean> {
  try {
    await apiFetch(`/api/memory/compaction/${encodeURIComponent(proposalId)}/dismiss`, {
      method: 'POST',
    })
    return true
  } catch {
    return false
  }
}

export async function undoMemoryCompaction(
  mergeGroupId: string,
): Promise<{ ok: boolean; merge_group_id: string; restored_ids: number[] } | null> {
  try {
    return await apiFetch<{ ok: boolean; merge_group_id: string; restored_ids: number[] }>(
      `/api/memory/compaction/${encodeURIComponent(mergeGroupId)}/undo`,
      {
        method: 'POST',
      },
    )
  } catch {
    return null
  }
}

export async function narrowMemoryCompaction(
  mergeGroupId: string,
): Promise<{
  ok: boolean
  merge_group_id: string
  reverted: boolean
  restored_ids: number[]
  target_memory_id?: number | null
  memory_value?: string
} | null> {
  try {
    return await apiFetch<{
      ok: boolean
      merge_group_id: string
      reverted: boolean
      restored_ids: number[]
      target_memory_id?: number | null
      memory_value?: string
    }>(
      `/api/memory/compaction/${encodeURIComponent(mergeGroupId)}/narrow`,
      {
        method: 'POST',
      },
    )
  } catch {
    return null
  }
}

export interface LearnerDnaBlindSpot {
  pattern: string
  evidence_count?: number
  scope?: string
}

export interface LearnerDnaMentalModelShift {
  current_habit: string
  gentle_shift: string
  scope?: string
}

export interface LearnerDnaCalibrationShot {
  good_example: string
  bad_example?: string
}

export interface LearnerDnaPayload {
  version?: number
  absorption_style: string
  voice_and_boundaries?: {
    preferred_tone?: string
    avoid?: string[]
    visual_preference?: string
  }
  recurring_blind_spots?: LearnerDnaBlindSpot[]
  mental_model_shifts?: LearnerDnaMentalModelShift[]
  study_rhythm?: string
  calibration_shots?: LearnerDnaCalibrationShot[]
  honest_limits?: string[]
}

export interface LearnerDnaItem {
  memory_id: number
  version: number
  dna: LearnerDnaPayload
  rendered_prompt: string
  can_revert: boolean
  updated_at: string | null
  source_turn_count?: number
  memory_count?: number
}

export interface LearnerDnaResponse {
  ready: boolean
  eligible?: boolean
  turn_count?: number
  min_turns?: number
  job_status: 'idle' | 'pending' | 'running' | 'ready' | string
  item: LearnerDnaItem | null
}

export async function getLearnerDna(): Promise<LearnerDnaResponse> {
  return apiFetch<LearnerDnaResponse>('/api/memory/learner-dna')
}

export async function updateLearnerDna(
  patch: Partial<{
    absorption_style: string
    voice_and_boundaries: {
      preferred_tone?: string
      avoid?: string[]
      visual_preference?: string
    }
    study_rhythm: string
    honest_limits: string[]
  }>,
): Promise<LearnerDnaResponse> {
  return apiFetch<LearnerDnaResponse>('/api/memory/learner-dna', {
    method: 'PUT',
    body: JSON.stringify(patch),
  })
}

export async function revertLearnerDna(): Promise<LearnerDnaResponse> {
  return apiFetch<LearnerDnaResponse>('/api/memory/learner-dna/revert', {
    method: 'POST',
  })
}

export async function refreshLearnerDna(): Promise<LearnerDnaResponse & { queued: boolean }> {
  return apiFetch<LearnerDnaResponse & { queued: boolean }>('/api/memory/learner-dna/refresh', {
    method: 'POST',
  })
}

export async function exportLearnerDnaSkill(): Promise<string> {
  return apiDownloadTextFile('/api/memory/learner-dna/export-skill', 'learning-dna-SKILL.md')
}
