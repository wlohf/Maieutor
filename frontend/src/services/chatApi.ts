import { modelFailureMessage } from './modelFailure'
import type { WebSearchMode } from './aiSettingsApi'
import { captureApiSession, invalidateApiSession } from './sessionScope'
import { apiFetch, isProviderUnauthorized } from './apiClient'
import { localeTag, tr } from '../i18n'

export interface ToolProcessEntry {
  call_id: string
  run_id?: string
  event_id?: string
  seq?: number
  timestamp?: string
  step_id?: string
  tool: string
  label?: string
  preview?: string
  status?: string
  summary?: string
  duration_ms?: number
  sources?: WebSearchResult[]
  round?: number
}

export type TurnTimelineItem =
  | { type: 'thinking'; id: string; text: string; status?: 'running' | 'done' }
  | { type: 'text'; id: string; text: string }
  | { type: 'tools'; id: string; steps: ToolProcessEntry[] }

export interface AgentExecutionEvent {
  type: 'run_started' | 'phase_started' | 'run_completed' | 'run_failed' | 'run_cancelled' | 'confirmation_required'
  run_id: string
  seq: number
  event_id: string
  timestamp: string
  status?: string
  phase?: string
  draft_id?: number
}

export interface ExecutionSnapshot {
  run_id: string
  status: 'streaming' | 'completed' | 'interrupted'
  stop_reason?: string | null
  updated_at: string
  steps: ToolProcessEntry[]
  recovered_from: 'durable_receipts'
  can_resume_model: false
  can_continue_from_checkpoint?: boolean
  continuation_requires_confirmation?: boolean
  resume_strategy?: 'new_read_only_model_turn'
  resumed_turn_id?: string | null
  can_auto_reexecute_tools: false
}

export async function getExecutionSnapshot(turnId: string, conversationId: number): Promise<ExecutionSnapshot> {
  return apiFetch<ExecutionSnapshot>(`/api/chat/executions/${encodeURIComponent(turnId)}?conversation_id=${conversationId}`)
}

export interface ExecutionEventJournal {
  run_id: string
  events: Array<{
    run_id: string
    seq: number
    event_id: string
    type: string
    timestamp?: string
    tool?: string
    call_id?: string
    status?: string
    phase?: string
    duration_ms?: number
  }>
  next_after_seq: number
  has_more: boolean
  replay_mode: 'durable_metadata_only'
  can_replay_model_tokens: false
  can_auto_reexecute_tools: false
}

export function getExecutionEventJournal(
  turnId: string, conversationId: number, afterSeq = 0,
): Promise<ExecutionEventJournal> {
  return apiFetch<ExecutionEventJournal>(
    `/api/chat/executions/${encodeURIComponent(turnId)}/events?conversation_id=${conversationId}&after_seq=${afterSeq}&limit=50`,
  )
}

/** Explicit continuation starts a NEW read-only model turn and may be billable.
 * Calling this never retries old write tools; the server enforces the allowlist.
 */
export interface SteerTurnResult {
  accepted: boolean
  mode: 'mid_loop' | 'soft_interrupt'
  reason?: string
  pending_count?: number
}

/** Try to inject a steering correction into an active tool-loop turn; falls back cleanly to soft_interrupt. */
export async function steerActiveTurn(
  turnId: string,
  message: string,
  conversationId?: number | null,
): Promise<SteerTurnResult> {
  try {
    return await apiFetch<SteerTurnResult>(`/api/chat/turns/${encodeURIComponent(turnId)}/steer`, {
      method: 'POST',
      body: JSON.stringify({
        message,
        ...(conversationId ? { conversation_id: conversationId } : {}),
      }),
    })
  } catch {
    return { accepted: false, mode: 'soft_interrupt', reason: 'request_failed' }
  }
}

export async function continueExecutionFromCheckpoint(
  sourceTurnId: string,
  conversationId: number,
  onChunk: (part: string) => void,
  onDone: () => void,
  onError: (message: string) => void,
  onExecutionEvent?: (event: AgentExecutionEvent) => void,
  selection?: { providerName?: string; model?: string },
): Promise<void> {
  return sendMessageStream({
    message: '',
    conversationId,
    providerName: selection?.providerName,
    model: selection?.model,
    resumeSourceTurnId: sourceTurnId,
    callbacks: {
      onChunk,
      onDone,
      onError,
      onExecutionEvent,
    },
  })
}

export interface MemoryEvent {
  id: number
  memory_id: number
  value: string
  action: 'auto_remembered' | 'needs_confirmation'
  status: string
  review_status: string
  confirmed_by?: string
}

export interface ChatActionDraft {
  id: number
  intent: 'create_note' | 'create_goal_tasks' | 'propose_study_plan' | 'add_daily_plan_items' | 'create_review_cards' | 'add_wrong_question'
  conversation_id: number
  message_id?: number
  tool_call_id: string
  payload: Record<string, unknown>
  status: 'pending' | 'confirmed' | 'dismissed' | 'expired'
  result?: Record<string, unknown>
  created_at?: string
}

export interface ConsultedSources {
  materials?: DetectedMaterial[]
  notes?: NoteContextIndicator[]
  memories?: MemoryIndicator[]
  web?: WebSearchResult[]
  notice?: string
}

export interface ChatMessage {
  id?: number
  ui_blocks?: unknown
  drafts?: ChatActionDraft[]
  memory_events?: MemoryEvent[]
  consulted?: ConsultedSources
  process?: ToolProcessEntry[]
  timeline?: TurnTimelineItem[]
  execution?: import('../features/coach/executionRun').ExecutionRunState
  stop_reason?: string
  status?: 'streaming' | 'interrupted' | 'completed' | 'needs_ai'
  failure?: string
  failure_provider?: string
  failure_model?: string
  turn_id?: string
  role: 'user' | 'assistant'
  content: string
  image_data?: string[]
}

export interface DetectedMaterial {
  id: number
  title: string
  pages?: number[]
}

export interface MemoryIndicator {
  id: number
  category: string
  value: string
  memory_type?: string
}

export interface NoteContextIndicator {
  id: number
  title: string
  excerpt: string
  tags?: string[]
  reason?: string
  score?: number
  retrieval_mode?: string
}

export interface ProgressFeedback {
  feedback_type: 'understanding' | 'persistence' | 'correction_accepted' | 'milestone'
  message: string
  emoji: string
}

export interface WebSearchResult {
  title: string
  url: string
  snippet?: string
  source_provider?: string
  score?: number | null
  published_date?: string | null
  canonical_url?: string | null
  source_domain?: string | null
  credibility_score?: number | null
  rank_score?: number | null
  merged_from_providers?: string[]
}

export interface ChatStreamErrorMeta {
  code?: string
  upstreamStatus?: number | null
  providerName?: string
  model?: string
}

export interface SendMessageStreamCallbacks {
  onChunk: (chunk: string) => void
  onDone: () => void
  onError: (error: string) => void
  onErrorDetail?: (meta: ChatStreamErrorMeta) => void
  onMaterialsDetected?: (materials: DetectedMaterial[]) => void
  onMemoryIndicators?: (memories: MemoryIndicator[]) => void
  onNoteContextIndicators?: (notes: NoteContextIndicator[]) => void
  onProgressFeedback?: (feedback: ProgressFeedback) => void
  onWebSearchResults?: (results: WebSearchResult[]) => void
  onWebSearchNotice?: (notice: string) => void
  onToolProcess?: (event: ToolProcessEntry & { type: string; reason?: string }) => void
  onDraftCreated?: (draft: ChatActionDraft) => void
  onMemoryCreated?: (memory: { id: number; status: string; value: string }) => void
  onStudySession?: (session: { id: number } | null) => void
  onTurnId?: (turnId: string) => void
  onExecutionEvent?: (event: AgentExecutionEvent) => void
  onSteerApplied?: (event: { message: string; round?: number }) => void
  onThinkingDelta?: (text: string) => void
  onTitleUpdated?: (title: string, conversationId?: number) => void
}

export interface SendMessageStreamParams {
  message: string
  conversationId?: number
  materialIds?: number[]
  imageData?: string[]
  studySessionId?: number
  chatMode?: string
  skillId?: string
  providerName?: string
  model?: string
  reasoningEffort?: 'low' | 'medium' | 'high' | 'xhigh' | 'max'
  webSearchEnabled?: boolean
  webSearchMode?: WebSearchMode
  webSearchProviderName?: string
  signal?: AbortSignal
  resumeSourceTurnId?: string
  steerRedirect?: boolean
  callbacks: SendMessageStreamCallbacks
}

/**
 * 通过 SSE 流式发送消息，逐块回调 AI 回复内容
 */
export async function sendMessageStream({
  message,
  conversationId,
  materialIds,
  imageData,
  studySessionId,
  chatMode,
  skillId,
  providerName,
  model,
  reasoningEffort,
  webSearchEnabled,
  webSearchMode,
  webSearchProviderName,
  signal,
  resumeSourceTurnId,
  steerRedirect,
  callbacks,
}: SendMessageStreamParams): Promise<void> {
  const {
    onChunk,
    onDone,
    onError,
    onErrorDetail,
    onMaterialsDetected,
    onMemoryIndicators,
    onNoteContextIndicators,
    onProgressFeedback,
    onWebSearchResults,
    onWebSearchNotice,
    onToolProcess,
    onDraftCreated,
    onMemoryCreated,
    onStudySession,
    onTurnId,
    onExecutionEvent,
    onSteerApplied,
    onThinkingDelta,
    onTitleUpdated,
  } = callbacks
  const session = captureApiSession()
  try {
    const payload: any = {
      turn_id: crypto.randomUUID(),
      message,
    }
    if (!resumeSourceTurnId) onTurnId?.(payload.turn_id)
    if (steerRedirect) payload.steer_redirect = true
    if (skillId) payload.skill_id = skillId
    if (materialIds && materialIds.length > 0) {
      payload.material_ids = materialIds
    }
    if (conversationId) {
      payload.conversation_id = conversationId
    }
    if (imageData && imageData.length > 0) {
      payload.image_data = imageData
    }
    if (studySessionId) {
      payload.study_session_id = studySessionId
    }
    if (chatMode && chatMode !== 'normal') {
      payload.chat_mode = chatMode
    }
    if (providerName) {
      payload.provider_name = providerName
    }
    if (model) {
      payload.model = model
    }
    if (reasoningEffort) {
      payload.reasoning_effort = reasoningEffort
    }
    if (typeof webSearchEnabled === 'boolean') {
      payload.web_search_enabled = webSearchEnabled
    }
    if (webSearchEnabled) {
      if (webSearchMode) {
        payload.web_search_mode = webSearchMode
      }
      if (webSearchProviderName?.trim()) {
        payload.web_search_provider_name = webSearchProviderName.trim()
      }
    }
    const endpoint = resumeSourceTurnId
      ? `/api/chat/executions/${encodeURIComponent(resumeSourceTurnId)}/resume`
      : '/api/chat/send'
    if (resumeSourceTurnId && !conversationId) throw new Error('恢复执行需要原始对话')
    const requestBody = resumeSourceTurnId
      ? {
          conversation_id: conversationId,
          confirm_new_model_call: true,
          ...(providerName ? { provider_name: providerName } : {}),
          ...(model ? { model } : {}),
          ...(reasoningEffort ? { reasoning_effort: reasoningEffort } : {}),
        }
      : payload
    const res = await fetch(endpoint, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-Mnemox-Locale': localeTag(),
        'X-Mnemox-Time-Zone': Intl.DateTimeFormat().resolvedOptions().timeZone,
        ...(session.userId === null ? {} : { 'X-Mnemox-User-Id': String(session.userId) }),
      },
      body: JSON.stringify(requestBody),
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
      if (detail?.code === 'SESSION_USER_MISMATCH') {
        invalidateApiSession()
        return
      }
      if (['ai_provider_not_configured', 'ai_not_configured'].includes(String(detail?.code).toLowerCase())
          && detail?.upstream_status == null && (typeof detail?.message !== 'string'
            || /未配置|配置自己的提供商|not configured/i.test(detail.message))) {
        onError('__AI_NOT_CONFIGURED__')
        return
      }
      const code = detail?.code === 'AI_PROVIDER_NOT_CONFIGURED' ? undefined : detail?.code
      const resolvedProvider = typeof detail?.provider_name === 'string' ? detail.provider_name : providerName
      const resolvedModel = typeof detail?.model === 'string' ? detail.model : model
      onErrorDetail?.({
        code: typeof detail?.code === 'string' ? detail.code : undefined,
        upstreamStatus: typeof detail?.upstream_status === 'number' ? detail.upstream_status : null,
        providerName: resolvedProvider,
        model: resolvedModel,
      })
      onError(modelFailureMessage(code, typeof detail === 'string' ? detail : detail?.message, detail?.upstream_status))
      return
    }

    const reader = res.body?.getReader()
    if (!reader) {
      onError(tr('浏览器不支持流式读取'))
      return
    }

    const decoder = new TextDecoder()
    let buffer = ''

    const processLine = (line: string): 'done' | 'error' | null => {
      const trimmed = line.trim()
      if (!trimmed || !trimmed.startsWith('data:')) return null

      const data = trimmed.slice(5).trimStart()
      if (!data) return null
      if (data === '[DONE]') {
        onDone()
        return 'done'
      }

      try {
        const parsed = JSON.parse(data)
        if (parsed.type === 'study_session') {
          onStudySession?.(parsed.session ?? null)
          return null
        }
        if (parsed.type === 'materials_detected' && parsed.materials) {
          onMaterialsDetected?.(parsed.materials as DetectedMaterial[])
          return null
        }
        if (parsed.type === 'memory_indicators' && parsed.memories) {
          onMemoryIndicators?.(parsed.memories as MemoryIndicator[])
          return null
        }
        if (parsed.type === 'note_context_indicators' && parsed.notes) {
          onNoteContextIndicators?.(parsed.notes as NoteContextIndicator[])
          return null
        }
        if (parsed.type === 'progress_feedback' && parsed.feedback) {
          onProgressFeedback?.(parsed.feedback as ProgressFeedback)
          return null
        }
        if (parsed.type === 'web_search_results') {
          onWebSearchResults?.((parsed.results || []) as WebSearchResult[])
          return null
        }
        if (parsed.type === 'tool_fallback_notice' && parsed.message) {
          onWebSearchNotice?.(String(parsed.message))
          return null
        }
        if (parsed.type === 'memory_created' && parsed.memory) {
          onMemoryCreated?.(parsed.memory)
          return null
        }
        if (parsed.type === 'web_search_notice' && parsed.message) {
          onWebSearchNotice?.(String(parsed.message))
          return null
        }
        if (parsed.type === 'draft_created' && parsed.draft) {
          onDraftCreated?.(parsed.draft as ChatActionDraft)
          return null
        }
        if (['run_started', 'phase_started', 'run_completed', 'run_failed', 'run_cancelled', 'confirmation_required'].includes(parsed.type)) {
          onExecutionEvent?.(parsed as AgentExecutionEvent)
          return null
        }
        if (parsed.type === 'thinking_delta' && typeof parsed.text === 'string') {
          if (parsed.text) onThinkingDelta?.(parsed.text)
          return null
        }
        if (parsed.type === 'conversation_title' && typeof parsed.title === 'string' && parsed.title.trim()) {
          onTitleUpdated?.(parsed.title.trim(), typeof parsed.conversation_id === 'number' ? parsed.conversation_id : undefined)
          return null
        }
        if (parsed.type === 'steer_applied') {
          onSteerApplied?.({ message: String(parsed.message ?? ''), round: parsed.round })
          return null
        }
        if (['tool_call_started', 'tool_call_finished', 'tool_call_failed', 'loop_stopped', 'context_compacted'].includes(parsed.type)) {
          onToolProcess?.(parsed)
          return null
        }
        if (parsed.error || parsed.type === 'error') {
          const detail = typeof parsed.error === 'object' ? parsed.error : parsed
          const message = typeof parsed.error === 'string' ? parsed.error : detail?.message
          const code = detail?.code ?? parsed.code
          const upstreamStatus = detail?.upstream_status ?? parsed.upstream_status
          const resolvedProvider = typeof detail?.provider_name === 'string'
            ? detail.provider_name
            : (typeof parsed.provider_name === 'string' ? parsed.provider_name : providerName)
          const resolvedModel = typeof detail?.model === 'string'
            ? detail.model
            : (typeof parsed.model === 'string' ? parsed.model : model)
          const onErrorMessage = typeof message === 'string' && message.startsWith('AI 回复已生成，但消息保存失败。')
            ? tr('AI 回复已生成，但消息保存失败。请重试，本次回复未确认持久化。')
            : modelFailureMessage(code, message, upstreamStatus)
          onErrorDetail?.({
            code: typeof code === 'string' ? code : undefined,
            upstreamStatus: typeof upstreamStatus === 'number' ? upstreamStatus : null,
            providerName: resolvedProvider,
            model: resolvedModel,
          })
          onError(onErrorMessage)
          return 'error'
        }
        if (parsed.content) {
          onChunk(parsed.content)
        }
      } catch (parseError) {
        console.warn('[chatApi] Failed to parse SSE JSON frame:', parseError)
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
      // 保留最后一个可能不完整的行
      buffer = lines.pop() || ''

      for (const line of lines) {
        const status = processLine(line)
        if (status === 'done' || status === 'error') return
      }
    }

    onError(tr('连接在回复完成前中断，请检查历史记录后重试'))
  } catch (e: any) {
    if (session.signal.aborted) return
    if (e?.name === 'AbortError') {
      onError(tr('已停止生成，当前回复尚未完成'))
      return
    }
    onError(modelFailureMessage(e instanceof TypeError ? 'network_error' : undefined, e?.message))
  }
}

export async function updateMindmapUiBlock(
  blockId: string,
  payload: {
    title?: string
    root: unknown
    relations: unknown[]
    mermaid_source: string
    node_count?: number
    max_depth?: number
  },
): Promise<{ ok: boolean; block_id: string; version: number; payload: Record<string, unknown> }> {
  return apiFetch(`/api/conversations/ui-blocks/${encodeURIComponent(blockId)}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  })
}
