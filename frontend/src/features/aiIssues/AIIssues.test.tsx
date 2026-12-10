import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { focusManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { useShell } from '../../app/shell/shellStore'
import { useLocaleStore } from '../../i18n'
import type { AIIssue } from '../../services/aiIssuesApi'
import { setNotifySink } from '../../services/notify'
import { setApiSessionUser } from '../../services/sessionScope'
import { useAuthStore } from '../../stores/authStore'
import { TooltipProvider } from '../../ui'
import { AIIssueIndicator } from './AIIssueIndicator'
import { AIIssuePanel } from './AIIssuePanel'

const stamp = '2026-11-24T12:00:00Z'
const paused: AIIssue = {
  id: 31, operation: 'conversation_digest', title: '对话摘要生成失败',
  code: 'insufficient_quota', message: 'Raw upstream: Authorization: Bearer sk-secret-quota123',
  action: '请到供应商控制台检查余额、账单和配额，或在 AI 设置中更换可用连接。',
  status: 'paused', attempts: 1, max_attempts: 3, retryable: false, next_retry_at: null,
  upstream_status: 429, provider_name: 'provider-a', created_at: stamp, updated_at: stamp,
}
const retrying: AIIssue = {
  ...paused, id: 32, title: '资料索引', operation: 'material_embedding', code: 'provider_timeout',
  action: 'Check the connection after the provider recovers.',
  status: 'retrying', attempts: 2, max_attempts: 3, retryable: true, next_retry_at: stamp, upstream_status: 504,
}

let root: Root
let host: HTMLDivElement
let client: QueryClient
const checkSettings = vi.fn()
const notify = vi.fn()

function setOwner(id: number | null) {
  setApiSessionUser(id)
  useAuthStore.setState({ isAuthenticated: id !== null, user: id === null ? null : {
    id, username: `owner-${id}`, email: `owner-${id}@example.com`, is_active: true, created_at: stamp,
  } })
}

function response(items: AIIssue[]) {
  return Response.json({ items, retry_limit: 3 })
}

async function advance(time = 5) {
  await act(async () => { await vi.advanceTimersByTimeAsync(time) })
}

async function render(includePanel = true) {
  await act(async () => root.render(
    <QueryClientProvider client={client}>
      <TooltipProvider>
        <AIIssueIndicator ready />
        {includePanel && <AIIssuePanel onCheckSettings={checkSettings} />}
      </TooltipProvider>
    </QueryClientProvider>,
  ))
  await advance()
}

async function click(where: ParentNode, label: string) {
  const button = Array.from(where.querySelectorAll('button')).find(
    candidate => candidate.textContent?.trim() === label || candidate.getAttribute('aria-label') === label,
  )
  expect(button, label).toBeDefined()
  await act(async () => { button!.click() })
  await advance()
}

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.useFakeTimers()
  focusManager.setFocused(true)
  setOwner(1)
  useLocaleStore.getState().setLocale('zh-CN')
  useShell.getState().closeSettings()
  checkSettings.mockReset()
  notify.mockReset()
  setNotifySink(notify)
  // These defaults verify that the issue hook overrides automatic query retries.
  client = new QueryClient({ defaultOptions: { queries: { retry: 3, retryDelay: 1 } } })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})

afterEach(() => {
  act(() => root.unmount())
  host.remove()
  client.clear()
  setOwner(null)
  setNotifySink(null)
  focusManager.setFocused(undefined)
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

it('shows a quiet settings entry and translated causes, attempt progress, and recovery for paused and retrying tasks', async () => {
  useLocaleStore.getState().setLocale('en-US')
  const fetch = vi.fn(async () => response([paused, retrying]))
  vi.stubGlobal('fetch', fetch)
  await render()

  expect(fetch).toHaveBeenCalledTimes(1)
  expect(host.textContent).toContain('Conversation summary could not be generated')
  expect(host.textContent).toContain('Provider balance or quota is insufficient')
  expect(host.textContent).toContain('Paused')
  expect(host.textContent).toContain('Attempt 1/3')
  expect(host.textContent).toContain('Check the balance, billing, and quota in the provider console')
  expect(host.textContent).toContain('The model provider timed out')
  expect(host.textContent).toContain('Retrying')
  expect(host.textContent).toContain('Attempt 2/3')
  expect(host.textContent).toContain('Next attempt')
  expect(host.textContent).toContain(retrying.action)
  expect(host.textContent).not.toContain('sk-secret-quota123')
  const rows = host.querySelectorAll('li')
  await click(rows[0], 'Check model settings')
  expect(checkSettings).toHaveBeenCalledWith('provider-a')
  expect(Array.from(rows[1].querySelectorAll('button')).find(button => button.textContent === 'Try again')?.disabled).toBe(true)
  await click(host, 'View model issues (2)')
  expect(useShell.getState()).toMatchObject({ settingsSection: 'ai', settingsArg: 'issues' })
  expect(notify).not.toHaveBeenCalled()
})

it('retries only on an explicit action and dismisses with a DELETE without restarting the task', async () => {
  let items = [paused]
  const fetch = vi.fn(async (_path: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      items = [{ ...paused, status: 'retrying', attempts: 0, next_retry_at: stamp }]
      return Response.json({ ok: true })
    }
    if (init?.method === 'DELETE') {
      items = []
      return new Response(null, { status: 204 })
    }
    return response(items)
  })
  vi.stubGlobal('fetch', fetch)
  await render()
  await click(host, '重新尝试')
  expect(host.textContent).toContain('尝试 0/3')
  expect(host.textContent).toContain('正在重试')
  await click(host, '关闭通知')
  expect(host.textContent).toContain('当前没有模型问题')
  expect(document.activeElement?.textContent).toBe('模型问题')
  expect(fetch.mock.calls.map(([path, init]) => [path, init?.method ?? 'GET'])).toEqual([
    ['/api/ai/issues', 'GET'], ['/api/ai/issues/31/retry', 'POST'], ['/api/ai/issues', 'GET'],
    ['/api/ai/issues/31', 'DELETE'], ['/api/ai/issues', 'GET'],
  ])
  expect(fetch.mock.calls.every(([, init]) => new Headers(init?.headers).get('X-Mnemox-User-Id') === '1')).toBe(true)
})

it('clears the previous account cache and ignores a late fetch response after a switch', async () => {
  let resolveOld!: (result: Response) => void
  let first = true
  const fetch = vi.fn(async (_path: string, init?: RequestInit) => {
    if (new Headers(init?.headers).get('X-Mnemox-User-Id') === '2') return response([])
    if (first) { first = false; return response([retrying]) }
    return new Promise<Response>(resolve => { resolveOld = resolve })
  })
  vi.stubGlobal('fetch', fetch)
  await render()
  expect(host.textContent).toContain('资料索引')
  await advance(15_001)
  expect(fetch).toHaveBeenCalledTimes(2)

  await act(async () => setOwner(2))
  await advance()
  expect(host.textContent).toContain('当前没有模型问题')
  expect(client.getQueriesData({ queryKey: ['ai-issues', 1] })).toEqual([])
  await act(async () => resolveOld(response([paused])))
  await advance()
  expect(host.textContent).not.toContain('对话摘要生成失败')
  expect(client.getQueriesData({ queryKey: ['ai-issues', 1] })).toEqual([])
  expect(fetch.mock.calls[1][1]?.signal?.aborted).toBe(true)
})

it('stops polling a failing list and retries the read only from its refresh action', async () => {
  const fetch = vi.fn(async () => Response.json({ detail: 'private server detail' }, { status: 503 }))
  vi.stubGlobal('fetch', fetch)
  await render(false)
  await advance(180_000)
  await render()
  await act(async () => { focusManager.setFocused(false); focusManager.setFocused(true) })
  await advance(180_000)
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(notify).not.toHaveBeenCalled()
  expect(host.querySelector('[role="alert"]')?.textContent).toContain('无法刷新模型问题')
  expect(host.textContent).not.toContain('private server detail')

  fetch.mockImplementation(async () => response([]))
  await click(host, '刷新列表')
  expect(fetch).toHaveBeenCalledTimes(2)
  expect(host.textContent).toContain('当前没有模型问题')
})

it('does not repeat failed retry and dismiss writes in the background', async () => {
  const fetch = vi.fn(async (_path: string, init?: RequestInit) => init?.method
    ? Response.json({ detail: 'untrusted write error' }, { status: 503 })
    : response([paused]))
  vi.stubGlobal('fetch', fetch)
  await render()
  await click(host, '重新尝试')
  expect(host.querySelector('[role="alert"]')?.textContent).toContain('未能提交重试')
  await click(host, '关闭通知')
  expect(host.querySelector('[role="alert"]')?.textContent).toContain('未能关闭这条通知')
  await advance(200_000)
  expect(fetch.mock.calls.filter(([, init]) => init?.method).map(([, init]) => init?.method)).toEqual(['POST', 'DELETE'])
  expect(notify).not.toHaveBeenCalled()
})

it('renders internal storage errors without blaming the AI model connection', async () => {
  const storageIssue: AIIssue = {
    ...paused,
    id: 39,
    code: 'internal_storage_error',
    message: '保存结果时发生内部数据错误，与 AI 供应商连接无关。',
    action: '无需更换模型或 API Key，请查看服务端日志后重试。',
    upstream_status: null,
    provider_name: null,
  }
  vi.stubGlobal('fetch', vi.fn(async () => response([storageIssue])))
  await render()
  expect(host.textContent).toContain('保存结果时发生内部数据错误')
  expect(host.textContent).toContain('无需更换模型或 API Key')
  expect(host.textContent).not.toContain('模型请求未完成')
})

it('shows target connection, model name, and route source in the issue panel', async () => {
  const digestIssue: AIIssue = {
    ...paused,
    id: 41,
    code: 'digest_output_invalid',
    status: 'retrying',
    retryable: true,
    message: '模型本次生成的摘要格式不完整，系统将自动重试。',
    action: '请等待系统自动重试。若多次失败，可在 AI 设置中切换更稳定的模型。',
    upstream_status: null,
    provider_name: 'openai-grok',
    provider_display_name: 'OpenAI Grok',
    model_name: 'deepseek-v4.1-flash',
    model_source: 'provider_default',
  }
  vi.stubGlobal('fetch', vi.fn(async () => response([digestIssue])))
  await render()
  expect(host.textContent).toContain('命中模型')
  expect(host.textContent).toContain('OpenAI Grok')
  expect(host.textContent).toContain('deepseek-v4.1-flash')
  expect(host.textContent).toContain('默认模型')
  expect(host.textContent).toContain('模型本次生成的摘要格式不完整')
  expect(host.textContent).not.toContain('无法验证模型连接设置')
})

it('shows scenario route source and strips unsafe identifiers', async () => {
  const routedIssue: AIIssue = {
    ...paused,
    id: 42,
    provider_name: 'deepseek',
    provider_display_name: 'https://secret.example/token=sk-secret12345678',
    model_name: 'deepseek-flash',
    model_source: 'scenario_route',
  }
  vi.stubGlobal('fetch', vi.fn(async () => response([routedIssue])))
  await render()
  expect(host.textContent).toContain('deepseek')
  expect(host.textContent).toContain('deepseek-flash')
  expect(host.textContent).toContain('场景路由')
  expect(host.textContent).not.toContain('secret.example')
  expect(host.textContent).not.toContain('sk-secret12345678')
})

it('shows retryable copy when long digest fails on a healthy model connection', async () => {
  const transientIssue: AIIssue = {
    ...paused,
    id: 43,
    code: 'digest_task_failed',
    status: 'retrying',
    retryable: true,
    message: '模型连接正常，但本次长对话摘要生成失败，系统将自动重试。',
    action: '请等待系统自动重试。若多次失败，可在 AI 设置中切换更稳定的模型。',
    upstream_status: 400,
    provider_name: 'openai-grok',
    provider_display_name: 'OpenAI Grok',
    model_name: 'deepseek-v4.1-flash',
    model_source: 'provider_default',
  }
  vi.stubGlobal('fetch', vi.fn(async () => response([transientIssue])))
  await render()
  expect(host.textContent).toContain('模型连接正常，本次长对话摘要生成失败')
  expect(host.textContent).toContain('请等待系统自动重试')
  expect(host.textContent).not.toContain('模型请求未完成')
})


