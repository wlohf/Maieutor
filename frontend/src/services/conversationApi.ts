import { apiFetch } from './apiClient'

const CONV_BASE = '/api/conversations'
const PROJ_BASE = '/api/chat-projects'

// ---- Conversation types ----

export type ConversationStudyMode = 'guided' | 'diagnostic' | 'free'

export interface Conversation {
  id: number
  title: string
  project_id: number | null
  material_id?: number | null
  chapter_id?: number | null
  study_mode?: ConversationStudyMode | null
  is_pinned: boolean
  is_archived: boolean
  summary: string | null
  matched_preview?: string | null
  created_at: string
  updated_at: string
}

export interface ConversationMessage {
  ui_blocks?: unknown
  status?: 'streaming' | 'interrupted' | 'completed'
  turn_id?: string
  process?: import('./chatApi').ToolProcessEntry[]
  timeline?: import('./chatApi').TurnTimelineItem[]
  consulted?: import('./chatApi').ConsultedSources
  stop_reason?: string
  memory_events?: import('./chatApi').MemoryEvent[]
  drafts?: import('./chatApi').ChatActionDraft[]
  id: number
  role: 'user' | 'assistant'
  content: string
  image_data: string[] | null
  created_at: string
}

export interface ConversationDetail extends Conversation {
  messages: ConversationMessage[]
  total_messages?: number
  question_sets_available?: boolean
}

export interface ConversationMessageCreate {
  role: 'user' | 'assistant'
  content: string
  image_data?: string[] | null
}

// ---- Project types ----

export interface ChatProject {
  id: number
  name: string
  description: string | null
  default_instructions: string | null
  color: string
  is_archived: boolean
  conversation_count: number
  material_ids?: number[]
  folder_paths?: string[]
  created_at: string
  updated_at: string
}

export interface ProjectFolderSummary {
  folder_path: string
  material_count: number
  project_ids: number[]
}

export interface ProjectFolderSyncResult {
  ok: boolean
  project_id: number
  folder_paths: string[]
  added_materials: number
  removed_materials: number
}

export interface ProjectFolderAssignOnceResult {
  ok: boolean
  project_id: number
  folder_path: string
  added_materials: number
  total_matched: number
}

// ---- Conversation API ----

export function appendQuestionSet(conversationId: number, requestId: string, goalId?: number): Promise<{ message_id: number }> {
  return apiFetch(`/api/conversations/${conversationId}/question-set`, {
    method: 'POST', body: JSON.stringify({ request_id: requestId, goal_id: goalId }),
  })
}

export interface CoachPrivacySettings {
  cross_conversation_enabled: boolean
  max_tool_rounds: number
}

export async function getCoachPrivacy(): Promise<CoachPrivacySettings> {
  return apiFetch<CoachPrivacySettings>('/api/conversations/coach-privacy')
}

export async function updateCoachPrivacy(value: CoachPrivacySettings): Promise<CoachPrivacySettings> {
  return apiFetch<CoachPrivacySettings>('/api/conversations/coach-privacy', {
    method: 'PUT', body: JSON.stringify(value),
  })
}

export async function listConversations(params?: {
  project_id?: number
  material_id?: number
  chapter_id?: number
  search?: string
  archived?: boolean
  unfiled?: boolean
  skip?: number
  limit?: number
}): Promise<Conversation[]> {
  const query = new URLSearchParams()
  if (params?.project_id !== undefined) query.set('project_id', String(params.project_id))
  if (params?.material_id !== undefined) query.set('material_id', String(params.material_id))
  if (params?.chapter_id !== undefined) query.set('chapter_id', String(params.chapter_id))
  if (params?.search) query.set('search', params.search)
  if (params?.archived) query.set('archived', 'true')
  if (params?.unfiled) query.set('unfiled', 'true')
  if (params?.skip !== undefined) query.set('skip', String(params.skip))
  if (params?.limit !== undefined) query.set('limit', String(params.limit))
  const qs = query.toString()
  return await apiFetch<Conversation[]>(`${CONV_BASE}${qs ? '?' + qs : ''}`)
}

export async function createConversation(data: {
  title?: string
  project_id?: number | null
  material_id?: number | null
  chapter_id?: number | null
  study_mode?: ConversationStudyMode | null
}): Promise<Conversation> {
  return await apiFetch<Conversation>(CONV_BASE, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}

// The API's maximum page size; it returns the oldest messages first.
const MESSAGE_PAGE_SIZE = 500

/** Load every message, so long conversations keep their newest turns. */
export async function getConversation(id: number): Promise<ConversationDetail> {
  const page = (offset: number) =>
    apiFetch<ConversationDetail>(`${CONV_BASE}/${id}?limit=${MESSAGE_PAGE_SIZE}&offset=${offset}`)
  const first = await page(0)
  const messages = [...first.messages]
  const total = first.total_messages ?? messages.length
  while (messages.length < total) {
    const next = await page(messages.length)
    if (!next.messages.length) break
    messages.push(...next.messages)
  }
  return { ...first, messages }
}

export async function appendConversationMessages(
  id: number,
  messages: ConversationMessageCreate[],
): Promise<ConversationMessage[]> {
  const res = await apiFetch<{ messages: ConversationMessage[] }>(`${CONV_BASE}/${id}/messages`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(messages),
  })
  return res.messages
}

export async function updateConversation(
  id: number,
  data: {
    title?: string
    is_pinned?: boolean
    is_archived?: boolean
    project_id?: number | null
    material_id?: number | null
    chapter_id?: number | null
    study_mode?: ConversationStudyMode | null
  }
): Promise<Conversation> {
  return await apiFetch<Conversation>(`${CONV_BASE}/${id}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}

export async function forkConversation(
  id: number,
  data: { title?: string; up_to_index?: number | null }
): Promise<Conversation> {
  return await apiFetch<Conversation>(`${CONV_BASE}/${id}/fork`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}

export async function truncateConversation(
  id: number,
  keepCount: number,
): Promise<{ id: number; kept_count: number; deleted_count: number }> {
  return await apiFetch<{ id: number; kept_count: number; deleted_count: number }>(`${CONV_BASE}/${id}/truncate`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ keep_count: Math.max(0, Math.floor(keepCount)) }),
  })
}

export async function deleteConversation(id: number): Promise<boolean> {
  await apiFetch(`${CONV_BASE}/${id}`, { method: 'DELETE' })
  return true
}

// ---- Project API ----

export async function listProjects(): Promise<ChatProject[]> {
  return await apiFetch<ChatProject[]>(PROJ_BASE)
}

export async function createProject(data: {
  name: string
  description?: string
  default_instructions?: string
  color?: string
}): Promise<ChatProject> {
  return await apiFetch<ChatProject>(PROJ_BASE, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}

export async function getProject(id: number): Promise<ChatProject> {
  return await apiFetch<ChatProject>(`${PROJ_BASE}/${id}`)
}

export async function updateProject(
  id: number,
  data: { name?: string; description?: string; default_instructions?: string; color?: string; is_archived?: boolean }
): Promise<ChatProject> {
  return await apiFetch<ChatProject>(`${PROJ_BASE}/${id}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}

export async function deleteProject(id: number): Promise<boolean> {
  await apiFetch(`${PROJ_BASE}/${id}`, { method: 'DELETE' })
  return true
}

export async function addProjectMaterial(projectId: number, materialId: number): Promise<boolean> {
  await apiFetch(`${PROJ_BASE}/${projectId}/materials`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ material_id: materialId }),
  })
  return true
}

export async function removeProjectMaterial(projectId: number, materialId: number): Promise<boolean> {
  await apiFetch(`${PROJ_BASE}/${projectId}/materials/${materialId}`, { method: 'DELETE' })
  return true
}

export async function batchUpdateProjectMaterials(
  projectId: number,
  addIds: number[],
  removeIds: number[]
): Promise<boolean> {
  await apiFetch(`${PROJ_BASE}/${projectId}/materials`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      add_material_ids: addIds,
      remove_material_ids: removeIds,
    }),
  })
  return true
}

export interface MaterialArchiveResult {
  project_id: number
  project_name: string
  added_count: number
  total_unassigned: number
}

export async function archiveUnassignedMaterials(): Promise<MaterialArchiveResult> {
  return await apiFetch<MaterialArchiveResult>(`${PROJ_BASE}/materials/archive-unassigned`, { method: 'POST' })
}

export async function listProjectFolders(): Promise<ProjectFolderSummary[]> {
  return await apiFetch<ProjectFolderSummary[]>(`${PROJ_BASE}/folders`)
}

export async function updateProjectFolders(
  projectId: number,
  body: {
    folder_paths?: string[]
    add_folders?: string[]
    remove_folders?: string[]
    detach_removed_materials?: boolean
  },
): Promise<ProjectFolderSyncResult> {
  return await apiFetch<ProjectFolderSyncResult>(`${PROJ_BASE}/${projectId}/folders`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
}

export async function assignFolderOnceToProject(
  projectId: number,
  folderPath: string,
  includeSubfolders = true,
): Promise<ProjectFolderAssignOnceResult> {
  return await apiFetch<ProjectFolderAssignOnceResult>(`${PROJ_BASE}/${projectId}/folders/assign-once`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ folder_path: folderPath, include_subfolders: includeSubfolders }),
  })
}

export async function renameBoundProjectFolders(
  oldFolder: string,
  newFolder: string,
): Promise<{ ok: boolean; updated: number }> {
  return await apiFetch<{ ok: boolean; updated: number }>(`${PROJ_BASE}/folders/rename`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ old_folder: oldFolder, new_folder: newFolder }),
  })
}
