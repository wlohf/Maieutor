import { useMemo } from 'react'
import { useLiveQuery } from 'dexie-react-hooks'
import { db as activeDb, type LocalGoal } from '../db/studyDb'
import { saveLocalOperation } from '../sync/enqueueOperation'

function compareGoalsStable(a: LocalGoal, b: LocalGoal): number {
  if (b._updatedAt !== a._updatedAt) return b._updatedAt > a._updatedAt ? 1 : -1
  const sa = a._serverId ?? -1
  const sb = b._serverId ?? -1
  if (sb !== sa) return sb - sa
  return a._localId.localeCompare(b._localId)
}

export interface OfflineGoalItem {
  _localId: string
  _serverId: number | null
  _syncStatus: string
  title: string
  description: string | null
  target_level: string | null
  deadline: string | null
  status: string
  material_id: number | null
  material_title: string | null
  folder_path: string | null
  folder_material_count: number | null
  created_at: string | null
  updated_at: string
}

function toOfflineItem(local: LocalGoal): OfflineGoalItem {
  return {
    _localId: local._localId,
    _serverId: local._serverId,
    _syncStatus: local._syncStatus,
    title: local.title,
    description: local.description,
    target_level: local.target_level,
    deadline: local.deadline,
    status: local.status,
    material_id: local.material_id,
    material_title: local.material_title,
    folder_path: local.folder_path ?? null,
    folder_material_count: local.folder_material_count ?? null,
    created_at: local.created_at,
    updated_at: local._updatedAt,
  }
}

export function useOfflineGoals(statusFilter?: string) {
  const db = activeDb
  const allGoals = useLiveQuery(
    () => db.goals.where('_syncStatus').notEqual('pending_delete').toArray(),
    [db],
    [] as LocalGoal[],
  )

  const goals: OfflineGoalItem[] = useMemo(() => {
    let filtered = allGoals
    if (statusFilter && statusFilter !== 'all') {
      filtered = filtered.filter((g) => g.status === statusFilter)
    }
    return [...filtered].sort(compareGoalsStable).map(toOfflineItem)
  }, [allGoals, statusFilter])

  const createGoal = async (data: {
    title: string
    description?: string
    target_level?: string
    deadline?: string
    material_id?: number
    folder_path?: string
  }): Promise<OfflineGoalItem> => {
    const now = new Date().toISOString()
    const localId = crypto.randomUUID()
    const record: LocalGoal = {
      _localId: localId,
      _serverId: null,
      _syncStatus: 'pending_create',
      _updatedAt: now,
      _lastSyncedAt: null,
      _conflictAt: null,
      _conflictServerData: null,
      title: data.title,
      description: data.description ?? null,
      target_level: data.target_level ?? null,
      deadline: data.deadline ?? null,
      status: 'active',
      material_id: data.folder_path ? null : (data.material_id ?? null),
      material_title: null,
      folder_path: data.folder_path ?? null,
      folder_material_count: null,
      created_at: now,
    }
    const saved = await saveLocalOperation<LocalGoal>('goals', 'create', localId, record, db)
    if (!saved) throw new Error('Unable to save goal locally')
    return toOfflineItem(saved)
  }

  const updateGoal = async (
    localId: string,
    data: Record<string, unknown>,
  ): Promise<OfflineGoalItem | null> => {
    const updates: Record<string, unknown> = {}
    if (data.title !== undefined) updates.title = data.title
    if (data.description !== undefined) updates.description = data.description
    if (data.target_level !== undefined) updates.target_level = data.target_level
    if (data.deadline !== undefined) updates.deadline = data.deadline
    if (data.status !== undefined) updates.status = data.status
    if (data.material_id !== undefined) {
      updates.material_id = data.material_id
      if (data.material_id === null) updates.material_title = null
    }
    if (data.material_title !== undefined) updates.material_title = data.material_title
    if (data.folder_path !== undefined) updates.folder_path = data.folder_path

    const saved = await saveLocalOperation<LocalGoal>('goals', 'update', localId, updates, db)
    return saved ? toOfflineItem(saved) : null
  }

  const deleteGoal = async (localId: string): Promise<void> => {
    await saveLocalOperation<LocalGoal>('goals', 'delete', localId, {}, db)
  }

  return { goals, createGoal, updateGoal, deleteGoal }
}
