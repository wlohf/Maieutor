import { apiFetch, isProviderUnauthorized } from './apiClient'
import { modelFailureMessage } from './modelFailure'
import { captureApiSession, invalidateApiSession } from './sessionScope'
import { localeTag, tr } from '../i18n'

export interface SideThreadMessage {
  role: 'user' | 'assistant'
  content: string
  created_at?: string
  model?: string
}

export interface SideThreadItem {
  id: number
  conversation_id: number | null
  material_id: number | null
  term: string
  source_excerpt: string | null
  messages: SideThreadMessage[]
  confusion_point: string | null
  resolution_summary: string | null
  review_prompt: string | null
  review_answer: string | null
  distill_model: string | null
  status: 'open' | 'resolved' | 'needs_review' | 'dismissed' | 'parked'
  side_kind?: 'quick_lookup' | 'blocking_prereq' | 'parked_tangent'
  main_question_id?: string | null
  return_checkpoint?: string | null
  return_route?: string | null
  parked_question?: string | null
  inject_main_context: boolean
  anki_card_id: number | null
  anki_dismissed: boolean
  created_at: string
  updated_at: string
}

export interface SideThreadToAnkiResult {
  created: boolean
  card: {
    id: number
    front: string
    back: string
    tags: string | null
    note: string | null
  }
  thread: SideThreadItem
}

export async function listSideThreads(params?: {
  conversationId?: number | null
  pendingAnki?: boolean
  status?: string
  limit?: number
}): Promise<SideThreadItem[]> {
  const query = new URLSearchParams()
  if (params?.conversationId) query.set('conversation_id', String(params.conversationId))
  if (params?.pendingAnki) query.set('pending_anki', 'true')
  if (params?.status) query.set('status', params.status)
  if (params?.limit) query.set('limit', String(params.limit))
  const suffix = query.toString() ? `?${query.toString()}` : ''
  const res = await apiFetch<{ items: SideThreadItem[] }>(`/api/side-threads${suffix}`)
  return res.items
}

export function createSideThread(body: {
  term: string
  source_excerpt?: string
  conversation_id?: number | null
  material_id?: number | null
  chapter_id?: number | null
  main_question_id?: number | null
  return_checkpoint?: string
  inject_main_context?: boolean
}): Promise<SideThreadItem> {
  return apiFetch<SideThreadItem>('/api/side-threads', {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export async function relevantParkedThread(conversationId: number): Promise<SideThreadItem | null> {
  const result = await apiFetch<{ items: SideThreadItem[] }>(`/api/side-threads/relevant?conversation_id=${conversationId}`)
  return result.items[0] ?? null
}

export function returnSideThread(threadId: number, body: { park: boolean; question?: string }) {
  return apiFetch<{ thread: SideThreadItem; return_to_main: { return_route: string | null } }>(
    `/api/side-threads/${threadId}/return`, { method: 'POST', body: JSON.stringify(body) },
  )
}

export function askSideThread(
  threadId: number,
  body: { question: string; prefer_fast?: boolean },
): Promise<SideThreadItem> {
  return apiFetch<SideThreadItem>(`/api/side-threads/${threadId}/messages`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export interface AskSideThreadStreamCallbacks {
  signal?: AbortSignal
  onChunk: (chunk: string) => void
  onThread: (thread: SideThreadItem) => void
  onDone: () => void
  onError: (message: string) => void
}

export async function askSideThreadStream(
  threadId: number,
  body: { question: string; prefer_fast?: boolean; deepen?: boolean },
  callbacks: AskSideThreadStreamCallbacks,
): Promise<void> {
  const { signal, onChunk, onThread, onDone, onError } = callbacks
  const session = captureApiSession()
  try {
    const res = await fetch(`/api/side-threads/${threadId}/messages/stream`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-Mnemox-Locale': localeTag(),
        'X-Mnemox-Time-Zone': Intl.DateTimeFormat().resolvedOptions().timeZone,
        ...(session.userId === null ? {} : { 'X-Mnemox-User-Id': String(session.userId) }),
      },
      body: JSON.stringify(body),
      signal: signal ? AbortSignal.any([signal, session.signal]) : session.signal,
      credentials: 'same-origin',
    })
    session.assertActive()

    if (!res.ok) {
      const err = await res.json().catch(() => null)
      session.assertActive()
      const detail = err?.detail ?? err
      if (res.status === 401 && !isProviderUnauthorized(detail)) {
        onError(tr('登录状态已过期，请重新登录'))
        if (session.userId !== null) invalidateApiSession()
        return
      }
      onError(modelFailureMessage(
        typeof detail?.code === 'string' ? detail.code : undefined,
        typeof detail === 'string' ? detail : detail?.message,
        typeof detail?.upstream_status === 'number' ? detail.upstream_status : undefined,
      ))
      return
    }

    const reader = res.body?.getReader()
    if (!reader) {
      onError(tr('浏览器不支持流式读取'))
      return
    }

    const decoder = new TextDecoder()
    let buffer = ''
    let completed = false

    const processLine = (line: string): 'done' | 'error' | null => {
      const trimmed = line.trim()
      if (!trimmed || !trimmed.startsWith('data:')) return null
      const data = trimmed.slice(5).trimStart()
      if (!data) return null
      if (data === '[DONE]') {
        completed = true
        onDone()
        return 'done'
      }
      try {
        const parsed = JSON.parse(data)
        if (parsed.type === 'thread' && parsed.thread) {
          onThread(parsed.thread as SideThreadItem)
          return null
        }
        if (parsed.error || parsed.type === 'error') {
          const detail = typeof parsed.error === 'object' ? parsed.error : parsed
          const message = typeof parsed.error === 'string' ? parsed.error : detail?.message
          const code = detail?.code ?? parsed.code
          const upstreamStatus = detail?.upstream_status ?? parsed.upstream_status
          onError(modelFailureMessage(code, message, upstreamStatus))
          return 'error'
        }
        if (typeof parsed.content === 'string' && parsed.content) {
          onChunk(parsed.content)
        }
      } catch {
        /* ignore malformed non-JSON SSE keepalive/partial lines */
      }
      return null
    }

    while (true) {
      const { done, value } = await reader.read()
      session.assertActive()
      if (done) {
        buffer += decoder.decode(value)
        if (buffer) {
          for (const line of buffer.split(/\r?\n/)) {
            const status = processLine(line)
            if (status === 'done' || status === 'error') return
          }
        }
        break
      }
      buffer += decoder.decode(value, { stream: true })
      const lines = buffer.split(/\r?\n/)
      buffer = lines.pop() || ''
      for (const line of lines) {
        const status = processLine(line)
        if (status === 'done' || status === 'error') return
      }
    }

    if (!completed) {
      onError(tr('连接在回复完成前中断，请检查历史记录后重试'))
    }
  } catch (err: unknown) {
    if (session.signal.aborted) return
    if (err instanceof DOMException && err.name === 'AbortError') {
      onError(tr('已停止生成'))
      return
    }
    if (err instanceof Error && err.name === 'AbortError') {
      onError(tr('已停止生成'))
      return
    }
    onError(modelFailureMessage(
      err instanceof TypeError ? 'network_error' : undefined,
      err instanceof Error ? err.message : undefined,
    ))
  }
}

export function settleSideThread(
  threadId: number,
  body: { status: 'resolved' | 'needs_review'; inject_main_context?: boolean },
): Promise<SideThreadItem> {
  return apiFetch<SideThreadItem>(`/api/side-threads/${threadId}/settle`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function patchSideThread(
  threadId: number,
  body: {
    inject_main_context?: boolean
    status?: 'open' | 'resolved' | 'needs_review' | 'dismissed'
    anki_dismissed?: boolean
  },
): Promise<SideThreadItem> {
  return apiFetch<SideThreadItem>(`/api/side-threads/${threadId}`, {
    method: 'PATCH',
    body: JSON.stringify(body),
  })
}

export function convertSideThreadToAnki(
  threadId: number,
  body?: { front?: string; back?: string; tags?: string },
): Promise<SideThreadToAnkiResult> {
  return apiFetch<SideThreadToAnkiResult>(`/api/side-threads/${threadId}/to-anki`, {
    method: 'POST',
    body: JSON.stringify(body ?? {}),
  })
}

export async function deleteSideThread(threadId: number): Promise<void> {
  await apiFetch(`/api/side-threads/${threadId}`, { method: 'DELETE' })
}
