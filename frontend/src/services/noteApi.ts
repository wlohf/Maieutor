import { apiFetch } from './apiClient'

export interface NoteLink {
  id?: number
  link_type:
    | 'goal'
    | 'task'
    | 'session'
    | 'material'
    | 'chapter'
    | 'wrong_question'
    | 'conversation'
    | 'pomodoro'
    | 'review_schedule'
    | string
  link_id: number
  label?: string | null
}

export interface NoteItem {
  id: number
  title: string
  content: string
  note_type?: string | null
  folder_path?: string | null
  material_id?: number | null
  chapter_id?: number | null
  tags?: string[]
  links: NoteLink[]
  created_at?: string | null
  updated_at?: string | null
  sync_version?: number | null
}

export async function listNotes(params?: {
  q?: string
  note_type?: string
  folder_path?: string
  link_type?: string
  link_id?: number
  tag?: string
}): Promise<NoteItem[]> {
  const query = new URLSearchParams()
  if (params?.q) query.set('q', params.q)
  if (params?.note_type) query.set('note_type', params.note_type)
  if (params?.folder_path !== undefined) query.set('folder_path', params.folder_path)
  if (params?.link_type) query.set('link_type', params.link_type)
  if (params?.link_id !== undefined) query.set('link_id', String(params.link_id))
  if (params?.tag) query.set('tag', params.tag)
  const qs = query.toString()
  try {
    return await apiFetch<NoteItem[]>(`/api/notes${qs ? `?${qs}` : ''}`)
  } catch {
    return []
  }
}

export async function getNote(id: number): Promise<NoteItem | null> {
  try {
    return await apiFetch<NoteItem>(`/api/notes/${id}`)
  } catch {
    return null
  }
}

export async function createNote(data: {
  title: string
  content: string
  note_type?: string
  folder_path?: string | null
  material_id?: number | null
  chapter_id?: number | null
  tags?: string[]
  links?: NoteLink[]
}): Promise<NoteItem | null> {
  try {
    return await apiFetch<NoteItem>('/api/notes', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    })
  } catch {
    return null
  }
}

export async function updateNote(id: number, data: Record<string, any>): Promise<NoteItem | null> {
  try {
    return await apiFetch<NoteItem>(`/api/notes/${id}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    })
  } catch {
    return null
  }
}

export async function deleteNote(id: number): Promise<boolean> {
  try {
    await apiFetch(`/api/notes/${id}`, { method: 'DELETE' })
    return true
  } catch {
    return false
  }
}

export async function renameNoteFolder(oldPath: string, newPath: string): Promise<{ ok: boolean; updated: number } | null> {
  try {
    return await apiFetch<{ ok: boolean; updated: number }>('/api/notes/folders/rename', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ old_path: oldPath, new_path: newPath }),
    })
  } catch {
    return null
  }
}

export interface NoteDiagnosisProbe {
  id: number
  note_id: number
  note_title: string
  issue_type?: 'deviation' | 'missing_boundary' | 'confusion' | 'none' | string | null
  status: 'probe_ready' | 'surfaced' | 'resolved' | 'dismissed' | 'no_issue' | string
  note_excerpt?: string | null
  material_id?: number | null
  material_title?: string | null
  material_evidence?: string | null
  socratic_probe?: string | null
  created_at?: string | null
  surfaced_at?: string | null
  resolved_at?: string | null
}

export async function listNoteDiagnosisProbes(limit = 3): Promise<NoteDiagnosisProbe[]> {
  try {
    const res = await apiFetch<{ items: NoteDiagnosisProbe[] }>(`/api/notes/diagnosis-probes?limit=${limit}`)
    return res.items ?? []
  } catch {
    return []
  }
}

export async function triggerRecentNoteDiagnosis(
  lookbackHours = 48,
  limit = 5,
): Promise<{ scanned: number; probes_created: number; probes: NoteDiagnosisProbe[] } | null> {
  try {
    return await apiFetch<{ scanned: number; probes_created: number; probes: NoteDiagnosisProbe[] }>(
      `/api/notes/diagnose-recent?lookback_hours=${lookbackHours}&limit=${limit}`,
      { method: 'POST' },
    )
  } catch {
    return null
  }
}

export async function dismissNoteDiagnosisProbe(probeId: number): Promise<boolean> {
  try {
    await apiFetch(`/api/notes/diagnosis-probes/${probeId}/dismiss`, { method: 'POST' })
    return true
  } catch {
    return false
  }
}

export async function resolveNoteDiagnosisProbe(probeId: number): Promise<boolean> {
  try {
    await apiFetch(`/api/notes/diagnosis-probes/${probeId}/resolve`, { method: 'POST' })
    return true
  } catch {
    return false
  }
}

export async function suggestNoteMetadata(content: string, context?: string): Promise<{ title: string; tags: string[] } | null> {
  try {
    return await apiFetch<{ title: string; tags: string[] }>('/api/notes/suggest-metadata', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content, context }),
    })
  } catch {
    return null
  }
}

export type NoteAIAssistAction = 'continue' | 'review' | 'restructure' | 'summarize'

export interface NoteAIAssistResult {
  ok: boolean
  action: NoteAIAssistAction
  title: string
  suggestion: string
  message: string
}

export async function assistNoteWithAI(
  id: number,
  data: { action: NoteAIAssistAction; instruction?: string; selected_text?: string },
): Promise<NoteAIAssistResult | null> {
  try {
    return await apiFetch<NoteAIAssistResult>(`/api/notes/${id}/ai/assist`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    })
  } catch (error) {
    const err = error as Error & { status?: number }
    let detail = 'AI 辅助暂不可用，请检查 AI 设置或稍后重试'
    if (err.message) {
      try {
        detail = JSON.parse(err.message)?.detail || detail
      } catch {
        // keep fallback message
      }
    }
    return {
      ok: false,
      action: data.action,
      title: 'AI 辅助不可用',
      suggestion: '',
      message: detail,
    }
  }
}

export interface NoteActionDraftResult {
  ok?: boolean
  action?: string
  note_id?: number
  title?: string
  summary?: string
  draft?: Record<string, unknown>
  route?: string
  requires_confirmation?: boolean
  message?: string
}

export async function draftNoteReviewPrompt(id: number): Promise<NoteActionDraftResult | null> {
  try {
    return await apiFetch<NoteActionDraftResult>(`/api/notes/${id}/actions/review-prompt/draft`, {
      method: 'POST',
      body: JSON.stringify({}),
    })
  } catch {
    return null
  }
}

export async function draftTaskFromNoteSelection(
  id: number,
  data: { selected_text?: string; title?: string } = {},
): Promise<NoteActionDraftResult | null> {
  try {
    return await apiFetch<NoteActionDraftResult>(`/api/notes/${id}/actions/task-from-selection/draft`, {
      method: 'POST',
      body: JSON.stringify(data),
    })
  } catch {
    return null
  }
}

export interface AskAgentFromNoteResult {
  ok?: boolean
  action?: string
  note_id?: number
  question?: string
  answer?: string
  preview?: {
    question?: string
    source_note?: {
      id?: number
      title?: string
      note_type?: string | null
      excerpt?: string
      route?: string
    }
    agent_prompt_preview?: string
    links?: NoteLink[]
  }
  route?: string
  sources?: Array<{ id?: number | string; title?: string; type?: string }>
  requires_confirmation?: boolean
  message?: string
}

export async function askAgentAboutNote(
  id: number,
  data: { question?: string; selected_text?: string } = {},
): Promise<AskAgentFromNoteResult | null> {
  try {
    return await apiFetch<AskAgentFromNoteResult>(`/api/notes/${id}/actions/ask-agent`, {
      method: 'POST',
      body: JSON.stringify({
        instruction: data.question,
        selected_text: data.selected_text,
      }),
    })
  } catch {
    return null
  }
}
