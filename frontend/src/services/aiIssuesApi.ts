import { apiFetch } from './apiClient'
import type { ApiSessionScope } from './sessionScope'

export interface AIIssue {
  id: number
  operation: string
  title: string
  code: string
  message: string
  action: string
  status: 'retrying' | 'paused'
  attempts: number
  max_attempts: number
  retryable: boolean
  next_retry_at: string | null
  upstream_status: number | null
  provider_name: string | null
  provider_display_name?: string | null
  model_name?: string | null
  model_source?: 'scenario_route' | 'provider_default' | null
  created_at: string
  updated_at: string
}

interface AIIssues {
  items: AIIssue[]
  retry_limit: number
}

const BASE = '/api/ai/issues'

function requireOwner(scope: ApiSessionScope, owner: number) {
  scope.assertActive()
  if (scope.userId !== owner) throw new DOMException('Session changed', 'AbortError')
}

export async function listAIIssues(owner: number, scope: ApiSessionScope, signal: AbortSignal) {
  requireOwner(scope, owner)
  return apiFetch<AIIssues>(BASE, { signal, quiet: true }, scope)
}

export async function changeAIIssue(owner: number, scope: ApiSessionScope, id: number, action: 'retry' | 'dismiss') {
  requireOwner(scope, owner)
  if (action === 'retry') {
    const result = await apiFetch<{ ok: true }>(`${BASE}/${id}/retry`, { method: 'POST', quiet: true }, scope)
    if (result?.ok !== true) throw new Error('Retry was not accepted')
  } else {
    await apiFetch(`${BASE}/${id}`, { method: 'DELETE', quiet: true }, scope)
  }
}

export async function recoverAIIssue(owner: number, scope: ApiSessionScope, id: number) {
  requireOwner(scope, owner)
  const result = await apiFetch<{ ok: true }>(`${BASE}/${id}/recover`, { method: 'POST', quiet: true }, scope)
  if (result?.ok !== true) throw new Error('Recover was not accepted')
}
