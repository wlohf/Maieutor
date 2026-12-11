import { apiFetch } from './apiClient'

const API_BASE = '/api/ai-settings'
export const AI_PROVIDERS_UPDATED_EVENT = 'mnemox-ai-providers-updated'
const WEB_SEARCH_MODE_KEY = 'chat_web_search_mode'
const WEB_SEARCH_PROVIDER_KEY = 'chat_web_search_provider'

export type WebSearchMode = 'auto' | 'provider_hosted' | 'app_search' | 'grok_summary' | 'tavily' | 'local_fallback'
export type SearchKeyProvider = 'tavily' | 'exa' | 'firecrawl' | 'parallel' | 'tinyfish'
export type WebSearchProvider =
  | 'auto'
  | 'random'
  | 'exa'
  | 'firecrawl'
  | 'parallel'
  | 'tinyfish'
  | 'tavily'
  | 'ddgs'
  | 'local_fallback'
export type AIProtocol = 'chat_completions' | 'responses' | 'messages' | 'gemini_generate_content'
export const DEFAULT_WEB_SEARCH_MODE: WebSearchMode = 'auto'

export interface AIProvidersUpdatedDetail {
  resetChatModel?: boolean
  providerName?: string
  model?: string
  availableModels?: string[]
  selectModel?: boolean
}

export function notifyAIProvidersUpdated(detail: AIProvidersUpdatedDetail = {}) {
  window.dispatchEvent(new CustomEvent(AI_PROVIDERS_UPDATED_EVENT, { detail }))
}

export interface ModelLimitSummary {
  max_context_tokens?: number | null
  max_output_tokens?: number | null
}

export interface ModelStatusSummary {
  status: 'available' | 'unavailable'
  reason?: string | null
  checked_at?: string | null
}

export interface AIProvider {
  provider_name: string
  display_name: string
  api_protocol: AIProtocol
  api_key_masked: string
  requires_key_confirmation?: boolean
  base_url: string
  model: string
  available_models: string[]
  model_limits?: Record<string, ModelLimitSummary>
  model_statuses?: Record<string, ModelStatusSummary>
  max_context_tokens?: number | null
  max_output_tokens?: number | null
  input_price_per_million?: number | null
  output_price_per_million?: number | null
  is_active: boolean
  enabled: boolean
}

export interface ModelSearchResult {
  provider_name: string
  models: string[]
  recommended_models?: string[]
}

export interface ProviderUpdate {
  make_active?: boolean
  display_name?: string
  api_protocol?: AIProtocol
  api_key?: string
  base_url?: string
  model?: string
  available_models?: string[]
  max_context_tokens?: number | null
  max_output_tokens?: number | null
  input_price_per_million?: number | null
  output_price_per_million?: number | null
  enabled?: boolean
}

export interface ProviderCreate {
  make_active?: boolean
  display_name: string
  provider_name?: string
  api_protocol?: AIProtocol
  provider_type?: string // legacy UI compatibility
  api_key?: string
  base_url?: string
  model?: string
  available_models?: string[]
  max_context_tokens?: number | null
  max_output_tokens?: number | null
  input_price_per_million?: number | null
  output_price_per_million?: number | null
  enabled?: boolean
}

export interface TestResult {
  code?: string
  upstream_status?: number | null
  success: boolean
  message: string
  capability?: string
  provider_name?: string
  model?: string
}

export interface ProviderProbeRequest {
  api_protocol?: AIProtocol
  provider_type?: string // legacy compatibility
  api_key?: string
  base_url?: string
  model?: string
}

export interface ModelLimits {
  model: string
  max_context_tokens: number | null
  max_output_tokens: number | null
  detected_context_tokens: number | null
  detected_output_tokens: number | null
  context_source: string
  output_source: string
}

export interface ToolRouterSettings {
  enabled: boolean
  base_url: string | null
  api_key_masked: string
  has_api_key: boolean
  model: string | null
  protocol: string
  retries: number
  provider_name?: string | null
}

export interface ToolRouterUpdatePayload {
  enabled: boolean
  base_url: string | null
  api_key?: string | null
  model: string | null
}

export function getModelLimits(provider: string, model: string): Promise<ModelLimits> {
  return apiFetch<ModelLimits>(`${API_BASE}/${encodeURIComponent(provider)}/model-limits?model=${encodeURIComponent(model)}`)
}

export function updateModelLimits(provider: string, model: string, data: { max_context_tokens: number | null; max_output_tokens: number | null }): Promise<ModelLimits> {
  return apiFetch<ModelLimits>(`${API_BASE}/${encodeURIComponent(provider)}/model-limits?model=${encodeURIComponent(model)}`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
  })
}

export function getToolRouterSettings(): Promise<ToolRouterSettings> {
  return apiFetch<ToolRouterSettings>(`${API_BASE}/tool-router`)
}

export function updateToolRouterSettings(data: ToolRouterUpdatePayload): Promise<ToolRouterSettings> {
  return apiFetch<ToolRouterSettings>(`${API_BASE}/tool-router`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
  })
}

export function testToolRouterSettings(data?: { base_url?: string | null; api_key?: string | null; model?: string | null }): Promise<TestResult> {
  return apiFetch<TestResult>(`${API_BASE}/tool-router/test`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data ?? {}),
  })
}

export interface AIRoutingItem {
  scenario: string
  label: string
  provider_name?: string | null
  model?: string | null
}

export interface SearchSettings {
  enabled: boolean
  coach_web_search_enabled: boolean
  default_mode: WebSearchMode
  provider: WebSearchProvider
  tavily_api_key_masked: string
  provider_api_keys_masked?: Partial<Record<SearchKeyProvider, string[]>>
  tavily_search_depth: 'basic' | 'advanced'
  tavily_max_results: number
  tavily_chunks_per_source: number
  tavily_include_answer: boolean
  tavily_include_raw_content: boolean
  timeout_seconds: number
  fallback_enabled: boolean
  updated_at?: string | null
}

export interface SearchSettingsUpdate {
  enabled?: boolean
  coach_web_search_enabled?: boolean
  default_mode?: WebSearchMode
  provider?: WebSearchProvider
  tavily_api_key?: string
  provider_api_keys?: Partial<Record<SearchKeyProvider, string | string[]>>
  tavily_search_depth?: 'basic' | 'advanced'
  tavily_max_results?: number
  tavily_chunks_per_source?: number
  tavily_include_answer?: boolean
  tavily_include_raw_content?: boolean
  timeout_seconds?: number
  fallback_enabled?: boolean
}

export interface SearchTestResult {
  code?: string
  upstream_status?: number | null
  success: boolean
  message: string
  provider: string
  result_count: number
}

export function normalizeWebSearchMode(value?: string | null): WebSearchMode {
  switch ((value || '').trim()) {
    case 'provider_hosted':
    case 'app_search':
    case 'grok_summary':
    case 'tavily':
    case 'local_fallback':
      return value as WebSearchMode
    default:
      return DEFAULT_WEB_SEARCH_MODE
  }
}

export function getStoredWebSearchMode(): WebSearchMode {
  return normalizeWebSearchMode(localStorage.getItem(WEB_SEARCH_MODE_KEY))
}

export function setStoredWebSearchMode(mode: WebSearchMode) {
  localStorage.setItem(WEB_SEARCH_MODE_KEY, normalizeWebSearchMode(mode))
}

export function getStoredWebSearchProviderName(): string {
  return (localStorage.getItem(WEB_SEARCH_PROVIDER_KEY) || '').trim()
}

export function setStoredWebSearchProviderName(providerName?: string | null) {
  const value = (providerName || '').trim()
  if (value) {
    localStorage.setItem(WEB_SEARCH_PROVIDER_KEY, value)
    return
  }
  localStorage.removeItem(WEB_SEARCH_PROVIDER_KEY)
}

export async function getAllProviders(): Promise<AIProvider[]> {
  return await apiFetch<AIProvider[]>(`${API_BASE}/`)
}

export async function updateProvider(
  providerName: string,
  data: ProviderUpdate
): Promise<AIProvider> {
  return await apiFetch<AIProvider>(`${API_BASE}/${providerName}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}

export async function createProvider(
  data: ProviderCreate
): Promise<AIProvider> {
  return await apiFetch<AIProvider>(`${API_BASE}/`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}

export async function deleteProvider(providerName: string): Promise<boolean> {
  await apiFetch(`${API_BASE}/${providerName}`, { method: 'DELETE' })
  return true
}

export async function setActiveProvider(
  providerName: string
): Promise<AIProvider> {
  return await apiFetch<AIProvider>(`${API_BASE}/active`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ provider_name: providerName }),
  })
}

export async function testProvider(
  providerName: string,
  data: { api_protocol?: AIProtocol; api_key?: string; base_url?: string; model?: string } = {},
  signal?: AbortSignal,
): Promise<TestResult> {
  return await apiFetch<TestResult>(`${API_BASE}/test/${providerName}`, {
    signal,
    quiet: true,
    providerErrors: true,
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}

export async function probeProviderModels(data: ProviderProbeRequest, signal?: AbortSignal): Promise<ModelSearchResult> {
  return await apiFetch<ModelSearchResult>(`${API_BASE}/probe/models`, {
    signal,
    quiet: true,
    providerErrors: true,
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}

export async function probeProviderConnection(data: ProviderProbeRequest, signal?: AbortSignal): Promise<TestResult> {
  return await apiFetch<TestResult>(`${API_BASE}/probe/test`, {
    signal,
    quiet: true,
    providerErrors: true,
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}

export async function getRoutingSettings(): Promise<AIRoutingItem[]> {
  return await apiFetch<AIRoutingItem[]>(`${API_BASE}/routing`)
}

export async function updateRoutingSetting(
  scenario: string,
  providerName?: string | null,
  model?: string | null
): Promise<AIRoutingItem> {
  return await apiFetch<AIRoutingItem>(`${API_BASE}/routing/${scenario}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ provider_name: providerName ?? null, model: model ?? null }),
  })
}

export async function searchProviderModels(
  providerName: string,
  data: { api_protocol?: AIProtocol; api_key?: string; base_url?: string; model_hint?: string },
  signal?: AbortSignal,
): Promise<ModelSearchResult> {
  return await apiFetch<ModelSearchResult>(`${API_BASE}/${providerName}/models/search`, {
    signal,
    quiet: true,
    providerErrors: true,
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}

export async function getSearchSettings(): Promise<SearchSettings> {
  return await apiFetch<SearchSettings>(`${API_BASE}/search`)
}

export async function updateSearchSettings(data: SearchSettingsUpdate): Promise<SearchSettings> {
  return await apiFetch<SearchSettings>(`${API_BASE}/search`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}

export async function testSearchSettings(
  data: {
    query?: string
    tavily_api_key?: string
    provider_api_keys?: Partial<Record<SearchKeyProvider, string | string[]>>
    provider?: WebSearchProvider
  } = {},
): Promise<SearchTestResult> {
  return await apiFetch<SearchTestResult>(`${API_BASE}/search/test`, {
    quiet: true,
    providerErrors: true,
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}

// ---- RAG Embedding Settings ----

export interface RagRetrievalStatus {
  ok?: boolean
  mode?: 'rag' | 'fallback' | 'not_run' | string
  message?: string
}

export interface RetrievalProjectionSummary {
  total: number
  ready: number
  pending: number
  degraded: number
  failed: number
  deleting: number
  deleted: number
  sql_chunks: number
  vector_chunks: number
}

export interface RetrievalProjectionStatus {
  source_type: string
  source_id: number
  backend: string
  status: 'pending' | 'indexing' | 'ready' | 'degraded' | 'failed' | 'deleting' | 'deleted'
  operation: string
  source_version: number
  indexed_version?: number | null
  chunk_count: number
  vector_chunk_count: number
  attempt_count: number
  last_error?: string | null
  embedding_model?: string | null
  updated_at?: string | null
}

export interface RagSettings {
  api_key_masked: string
  base_url: string
  model: string
  auto_vectorize?: boolean
  initialized: boolean
  total_chunks: number
  chunk_size: number
  chunk_overlap: number
  top_k: number
  similarity_threshold: number
  embedding_enabled?: boolean
  fallback_active?: boolean
  last_error?: string
  last_retrieval_status?: RagRetrievalStatus
  projection_summary?: RetrievalProjectionSummary
}

export interface RagSettingsUpdate {
  api_key?: string
  base_url?: string
  model?: string
  auto_vectorize?: boolean
  chunk_size?: number
  chunk_overlap?: number
  top_k?: number
  similarity_threshold?: number
}

export async function getRagSettings(): Promise<RagSettings> {
  return await apiFetch<RagSettings>('/api/rag/settings')
}

export interface RagSettingsUpdateResult {
  ok: boolean
  api_key_masked: string
  base_url: string
  model: string
  auto_vectorize?: boolean
  requires_reindex?: boolean
  stale_projections?: number
  message?: string
  total_chunks?: number
}

export interface RagReindexResult {
  ok: boolean
  materials_indexed: number
  materials_total?: number
  failed?: number
  degraded?: number
  total_chunks: number
  failures?: Array<{ material_id: number; title?: string; error?: string | null }>
  message?: string
}

export async function updateRagSettings(
  data: RagSettingsUpdate
): Promise<RagSettingsUpdateResult> {
  return await apiFetch('/api/rag/settings', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}

export async function testRagEmbedding(
  data?: { api_key?: string; base_url?: string; model?: string }
): Promise<TestResult> {
  return await apiFetch<TestResult>('/api/rag/test-embedding', {
    method: 'POST',
    quiet: true,
    providerErrors: true,
    ...(data ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) } : {}),
  })
}

export async function reindexAllRagMaterials(): Promise<RagReindexResult> {
  return await apiFetch<RagReindexResult>('/api/rag/reindex-all', { method: 'POST' })
}

export async function retryRetrievalProjection(materialId: number): Promise<RetrievalProjectionStatus> {
  return await apiFetch<RetrievalProjectionStatus>(`/api/rag/projections/${materialId}/retry`, {
    method: 'POST',
  })
}


export interface QuickConnectResult {
  provider_name: string
  display_name: string
  api_protocol: AIProtocol
  model: string
  models: string[]
  recommended_models: string[]
  detected: boolean
  connected: boolean
}

/** Never send provider keys to analytics, loggers or localStorage. */
export async function quickConnectAI(data: {
  api_key: string
  base_url?: string
  provider_hint?: string
  model?: string
}): Promise<QuickConnectResult> {
  return await apiFetch<QuickConnectResult>(`${API_BASE}/quick-connect`, {
    quiet: true,
    providerErrors: true,
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}
