import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { AISection } from './AISection'
import { ModelConnection } from './ModelConnection'
import { TooltipProvider } from '../../../ui'
import type { AIProvider, SearchSettings } from '../../../services/aiSettingsApi'
import { useAuthStore } from '../../../stores/authStore'
import { setApiSessionUser } from '../../../services/sessionScope'
import { aiIssuesKey } from '../../aiIssues/useAIIssues'

const api = vi.hoisted(() => ({
  getAllProviders: vi.fn(),
  getRoutingSettings: vi.fn(),
  updateRoutingSetting: vi.fn(),
  getSearchSettings: vi.fn(),
  updateSearchSettings: vi.fn(),
  testSearchSettings: vi.fn(),
  getRagSettings: vi.fn(),
  updateRagSettings: vi.fn(),
  getToolRouter: vi.fn(),
  getToolRouterSettings: vi.fn(),
  testProvider: vi.fn(),
  updateProvider: vi.fn(),
  searchProviderModels: vi.fn(),
  probeProviderModels: vi.fn(),
  probeProviderConnection: vi.fn(),
  createProvider: vi.fn(),
  getModelLimits: vi.fn(),
  updateModelLimits: vi.fn(),
}))

vi.mock('../../../services/aiSettingsApi', async importOriginal => {
  const actual = await importOriginal<typeof import('../../../services/aiSettingsApi')>()
  return {
    ...actual,
    ...api,
  }
})

function provider(): AIProvider {
  return {
    provider_name: 'deepseek',
    display_name: 'DeepSeek',
    api_protocol: 'chat_completions',
    api_key_masked: '',
    base_url: 'https://api.deepseek.com/v1',
    model: 'deepseek-v4.1-flash',
    available_models: ['deepseek-v4.1-flash'],
    max_context_tokens: null,
    max_output_tokens: null,
    input_price_per_million: null,
    output_price_per_million: null,
    is_active: false,
    enabled: true,
  }
}

let host: HTMLDivElement
let root: Root

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.resetAllMocks()
  api.getModelLimits.mockImplementation(async (_provider: string, model: string) => ({
    model, max_context_tokens: model === 'deepseek-v4.1-flash' ? 32000 : null,
    max_output_tokens: null, detected_context_tokens: 64000, detected_output_tokens: 32000,
    context_source: 'catalog', output_source: 'catalog',
  }))
  api.updateModelLimits.mockImplementation(async (_provider: string, model: string, data: Record<string, number | null>) => ({
    model, ...data, detected_context_tokens: 64000, detected_output_tokens: 32000,
    context_source: 'catalog', output_source: 'catalog',
  }))
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  if (!Element.prototype.scrollIntoView) {
    Object.defineProperty(Element.prototype, 'scrollIntoView', { value: vi.fn(), configurable: true, writable: true })
  }
  if (!Element.prototype.hasPointerCapture) {
    Object.defineProperty(Element.prototype, 'hasPointerCapture', { value: () => false, configurable: true, writable: true })
  }
  if (!Element.prototype.releasePointerCapture) {
    Object.defineProperty(Element.prototype, 'releasePointerCapture', { value: vi.fn(), configurable: true, writable: true })
  }
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})

afterEach(() => {
  vi.useRealTimers()
  act(() => root.unmount())
  host.remove()
  vi.unstubAllGlobals()
  document.querySelectorAll('[data-radix-portal]').forEach(node => node.remove())
})

async function setInput(id: string, value: string) {
  const input = document.getElementById(id) as HTMLInputElement
  expect(input).toBeTruthy()
  await act(async () => {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set
    setter?.call(input, value)
    input.dispatchEvent(new Event('input', { bubbles: true }))
    input.dispatchEvent(new Event('change', { bubbles: true }))
  })
}

async function clickButton(label: string) {
  const button = [...document.body.querySelectorAll('button')].find(
    item => item.textContent?.includes(label),
  ) as HTMLButtonElement | undefined
  expect(button, 'missing button ' + label).toBeTruthy()
  await act(async () => {
    button!.click()
    await Promise.resolve()
    await Promise.resolve()
  })
}

async function render(provider?: AIProvider, onSaved = vi.fn(), onLock = vi.fn()) {
  await act(async () => root.render(
    <TooltipProvider>
      <ModelConnection provider={provider} locked={false} onLock={onLock} onDeleted={vi.fn()} onSaved={onSaved} />
    </TooltipProvider>,
  ))
}

it('cancels only the current connection wait and ignores a late verification success', async () => {
  let resolve!: (value: { success: boolean; message: string }) => void
  api.testProvider.mockImplementation(() => new Promise(done => { resolve = done }))
  const onLock = vi.fn()
  await render({ ...provider(), api_key_masked: 'saved' }, vi.fn(), onLock)
  await clickButton('测试并保存')
  const signal = api.testProvider.mock.calls[0][2] as AbortSignal
  expect(signal.aborted).toBe(false)
  expect(onLock).not.toHaveBeenCalled()
  expect((document.getElementById('ai-api-key') as HTMLInputElement).disabled).toBe(true)
  await clickButton('取消等待')
  expect(signal.aborted).toBe(true)
  expect(document.body.textContent).toContain('已取消客户端等待；服务端可能仍在处理')
  expect((document.getElementById('ai-api-key') as HTMLInputElement).disabled).toBe(false)
  await act(async () => { resolve({ success: true, message: 'ok' }) })
  expect(api.updateProvider).not.toHaveBeenCalled()
  expect(document.body.textContent).not.toContain('连接配置已保存')
})

it('times out model discovery after 18 seconds and permits retry', async () => {
  vi.useFakeTimers()
  api.searchProviderModels.mockImplementation(() => new Promise(() => {}))
  await render({ ...provider(), api_key_masked: 'saved' })
  await clickButton('获取模型')
  const signal = api.searchProviderModels.mock.calls[0][2] as AbortSignal
  await act(async () => { await vi.advanceTimersByTimeAsync(18000) })
  expect(signal.aborted).toBe(true)
  expect(document.body.textContent).toContain('客户端等待超时（18 秒）')
  expect((document.getElementById('ai-api-key') as HTMLInputElement).disabled).toBe(false)
  api.searchProviderModels.mockResolvedValue({ models: ['retry-model'] })
  await clickButton('获取模型')
  expect(document.body.textContent).toContain('retry-model')
})

it('aborts a probe on unmount without taking the section-wide lock', async () => {
  api.testProvider.mockImplementation(() => new Promise(() => {}))
  const onLock = vi.fn()
  await render({ ...provider(), api_key_masked: 'saved' }, vi.fn(), onLock)
  await clickButton('测试并保存')
  const signal = api.testProvider.mock.calls[0][2] as AbortSignal
  await act(async () => root.render(null))
  expect(signal.aborted).toBe(true)
  expect(onLock).not.toHaveBeenCalled()
  expect(api.updateProvider).not.toHaveBeenCalled()
})

it('releases the persistence lock when saving fails after verification', async () => {
  api.testProvider.mockResolvedValue({ success: true, message: 'ok' })
  api.updateProvider.mockRejectedValue(new Error('save failed'))
  const onLock = vi.fn()
  await render({ ...provider(), api_key_masked: 'saved' }, vi.fn(), onLock)
  await clickButton('测试并保存')
  expect(onLock.mock.calls).toEqual([[true], [false]])
  expect((document.getElementById('ai-api-key') as HTMLInputElement).disabled).toBe(false)
})

it('persists the exact provider config after a successful connection test', async () => {
  const current = provider()
  const saved = { ...current, api_key_masked: 'sk-****1234' }
  api.testProvider.mockResolvedValue({
    success: true,
    message: 'chat_completions 连接成功！模型回复：ok',
    capability: 'chat',
    provider_name: 'deepseek',
    model: 'deepseek-v4.1-flash',
  })
  api.updateProvider.mockResolvedValue(saved)
  const onSaved = vi.fn().mockResolvedValue(undefined)

  await render(current, onSaved)
  await setInput('ai-api-key', 'sk-user-owned-test-key')
  await clickButton('测试并保存')

  expect(api.testProvider).toHaveBeenCalledWith('deepseek', expect.objectContaining({
    api_key: 'sk-user-owned-test-key',
    api_protocol: 'chat_completions',
    base_url: 'https://api.deepseek.com/v1',
    model: 'deepseek-v4.1-flash',
  }), expect.any(AbortSignal))
  expect(api.updateProvider).toHaveBeenCalledWith('deepseek', expect.objectContaining({
    api_key: 'sk-user-owned-test-key',
    api_protocol: 'chat_completions',
    base_url: 'https://api.deepseek.com/v1',
    model: 'deepseek-v4.1-flash',
    available_models: ['deepseek-v4.1-flash'],
  }))
  expect(api.testProvider.mock.invocationCallOrder[0]).toBeLessThan(
    api.updateProvider.mock.invocationCallOrder[0],
  )
  expect(onSaved).toHaveBeenCalledWith(expect.objectContaining({
    provider_name: 'deepseek',
    model: 'deepseek-v4.1-flash',
  }))
  expect(document.body.textContent).toContain('测试通过，连接配置已保存。')
})

it('does not save an invalid configuration when the connection test fails', async () => {
  api.testProvider.mockResolvedValue({
    success: false,
    message: 'Chat 连接失败：unauthorized — key sk-test-secret123',
    capability: 'chat',
    provider_name: 'deepseek',
    model: 'deepseek-v4.1-flash',
  })
  const onSaved = vi.fn()

  await render(provider(), onSaved)
  await setInput('ai-api-key', 'sk-invalid')
  await clickButton('测试并保存')

  expect(api.updateProvider).not.toHaveBeenCalled()
  expect(onSaved).not.toHaveBeenCalled()
  expect(document.body.textContent).toContain('模型服务拒绝了 API Key 或模型权限')
  expect(document.body.textContent).not.toContain('sk-test-secret123')
})

it('keeps older selected models across a filtered catalog and tests a candidate without saving it', async () => {
  const current = { ...provider(), api_key_masked: '••••1234', is_active: true }
  api.searchProviderModels.mockResolvedValue({ models: ['model-a', 'model-b'] })
  api.testProvider.mockResolvedValue({ success: true, message: 'ok' })
  api.updateProvider.mockResolvedValue(current)
  await render(current)
  await clickButton('获取模型')
  await setInput('ai-model-filter', 'model-b')
  const checkbox = host.querySelector<HTMLButtonElement>('[role="checkbox"]')!
  await act(async () => checkbox.click())
  await act(async () => host.querySelector<HTMLButtonElement>('[aria-label="测试 model-b"]')!.click())
  expect(api.testProvider).toHaveBeenCalledWith('deepseek', { api_protocol: 'chat_completions', base_url: current.base_url, model: 'model-b' }, expect.any(AbortSignal))
  expect(api.updateProvider).not.toHaveBeenCalled()
  await clickButton('仅保存')
  expect(api.updateProvider).toHaveBeenCalledWith('deepseek', {
    api_protocol: 'chat_completions', base_url: current.base_url, model: current.model,
    available_models: [current.model, 'model-b'],
  })
})

it('lets a first connection use a manual ID without a catalog or a separate activation request', async () => {
  api.probeProviderModels.mockRejectedValue(new Error('model listing unavailable'))
  api.probeProviderConnection.mockResolvedValue({ success: true, message: 'ok' })
  api.createProvider.mockResolvedValue({ ...provider(), is_active: true })
  await render()
  await setInput('ai-base-url', 'https://relay.example/v1')
  await setInput('ai-api-key', 'test-fixture')
  await clickButton('获取模型')
  expect(document.body.textContent).toContain('模型请求未完成')
  expect(document.body.textContent).not.toContain('model listing unavailable')
  await setInput('ai-model-filter', 'manual-model')
  await clickButton('添加此 ID')
  await clickButton('测试并保存')
  expect(api.probeProviderConnection).toHaveBeenCalledWith({
    api_protocol: 'chat_completions', api_key: 'test-fixture', base_url: 'https://relay.example/v1', model: 'manual-model',
  }, expect.any(AbortSignal))
  expect(api.createProvider).toHaveBeenCalledTimes(1)
  expect(api.createProvider).toHaveBeenCalledWith(expect.objectContaining({
    display_name: 'relay.example', model: 'manual-model', available_models: ['manual-model'], make_active: true,
  }))
})

it('requires the new service key before querying a different origin and keeps advanced values off the main screen', async () => {
  const current = { ...provider(), api_key_masked: '••••1234', max_context_tokens: 32000 }
  await render(current)
  expect(host.textContent).not.toContain('允许使用此连接（所有模型）')
  await setInput('ai-base-url', 'https://alternate.example/v1')
  await clickButton('获取模型')
  await clickButton('测试并保存')
  expect(api.searchProviderModels).not.toHaveBeenCalled()
  expect(api.testProvider).not.toHaveBeenCalled()
  await clickButton('高级设置')
  expect(host.querySelector('#model-context-limit')).toBeNull()
  expect(host.textContent).not.toContain('模型独立限制')
  expect(host.textContent).not.toContain('输入价格（美元')
  expect(host.textContent).toContain('允许使用此连接（所有模型）')
})


it('saves context/output settings against one exact model ID in the model list, never the whole connection', async () => {
  const current = { ...provider(), api_key_masked: '••••1234' }
  await render(current)
  const toggleBtn = host.querySelector<HTMLButtonElement>('[aria-label="配置 deepseek-v4.1-flash 参数"]')!
  expect(toggleBtn).toBeTruthy()
  await act(async () => {
    toggleBtn.click()
    await Promise.resolve()
    await Promise.resolve()
  })
  expect(api.getModelLimits).toHaveBeenCalledWith('deepseek', 'deepseek-v4.1-flash')
  await setInput('sub-ctx-deepseek-v4_1-flash', '48000')
  await clickButton('保存模型配置')
  expect(api.updateModelLimits).toHaveBeenCalledWith('deepseek', 'deepseek-v4.1-flash', {
    max_context_tokens: 48000, max_output_tokens: null,
  })
  expect(api.updateProvider).not.toHaveBeenCalled()
})

it('expands per-model context and output subpanel inside the model picker with official defaults', async () => {
  const current: AIProvider = {
    ...provider(),
    provider_name: 'relay',
    display_name: 'Relay',
    api_key_masked: '••••1234',
    model: 'gpt-4o',
    available_models: ['gpt-4o', 'gemini-2.5-pro', 'deepseek-v4.1-flash'],
  }
  api.getModelLimits.mockImplementation(async (_provider: string, model: string) => ({
    model,
    max_context_tokens: null,
    max_output_tokens: null,
    detected_context_tokens: model === 'gpt-4o' ? 500000 : 1048576,
    detected_output_tokens: model === 'gpt-4o' ? 128000 : model === 'gemini-2.5-pro' ? 65536 : 393216,
    context_source: 'catalog',
    output_source: 'catalog',
  }))
  await render(current)

  // Compact default badges match GPT (500K/128K), Gemini (1M/64K), and DeepSeek V4 (1M/384K).
  expect(host.textContent).toContain('500K / 128K')
  expect(host.textContent).toContain('1M / 64K')
  expect(host.textContent).toContain('1M / 384K')

  const toggleBtn = host.querySelector<HTMLButtonElement>('[aria-label="配置 gpt-4o 参数"]')!
  expect(toggleBtn).toBeTruthy()
  await act(async () => {
    toggleBtn.click()
    await Promise.resolve()
    await Promise.resolve()
  })

  expect(api.getModelLimits).toHaveBeenCalledWith('relay', 'gpt-4o')
  expect(host.textContent).toContain('GPT 默认配置')
  await setInput('sub-ctx-gpt-4o', '600000')
  await setInput('sub-out-gpt-4o', '64000')
  await clickButton('保存模型配置')
  expect(api.updateModelLimits).toHaveBeenCalledWith('relay', 'gpt-4o', {
    max_context_tokens: 600000,
    max_output_tokens: 64000,
  })
  expect(toggleBtn.textContent).toContain('600K / 64K')

  await clickButton('恢复默认')
  expect(api.updateModelLimits).toHaveBeenLastCalledWith('relay', 'gpt-4o', {
    max_context_tokens: null,
    max_output_tokens: null,
  })
  expect(toggleBtn.textContent).toContain('500K / 128K')
})

it('highlights the failing model for manual testing and lets the user replace the scenario model', async () => {
  const failingProvider: AIProvider = {
    ...provider(),
    provider_name: 'openai',
    display_name: 'OpenAI',
    api_key_masked: '••••5678',
    model: 'gpt-5',
    available_models: ['gpt-5', 'gpt-4o'],
    is_active: true,
  }
  const backupProvider: AIProvider = {
    ...provider(),
    provider_name: 'deepseek',
    display_name: 'DeepSeek',
    api_key_masked: '••••1234',
    model: 'deepseek-v4.1-flash',
    available_models: ['deepseek-v4.1-flash'],
  }
  api.testProvider.mockResolvedValue({ success: false, code: 'provider_timeout', message: 'timeout' })
  const onReplace = vi.fn().mockResolvedValue(true)

  await act(async () => root.render(
    <TooltipProvider>
      <ModelConnection
        provider={failingProvider}
        primary={failingProvider}
        locked={false}
        onLock={vi.fn()}
        onDeleted={vi.fn()}
        onSaved={vi.fn()}
        inspectTarget={{
          providerName: 'openai',
          model: 'gpt-5',
          scenario: 'conversation_digest',
          scenarioLabel: '对话摘要与记忆整理',
          nonce: 1,
        }}
        scenarioRoute={{
          scenario: 'conversation_digest',
          label: '对话摘要与记忆整理',
          provider_name: null,
          model: null,
        }}
        configuredProviders={[failingProvider, backupProvider]}
        onReplaceScenarioModel={onReplace}
      />
    </TooltipProvider>,
  ))

  // Must not auto-test before the user clicks manually.
  expect(api.testProvider).not.toHaveBeenCalled()
  expect(host.textContent).toContain('排查「对话摘要与记忆整理」出问题的模型')
  expect(host.querySelector('[data-highlighted="true"]')?.textContent).toContain('gpt-5')
  expect(host.querySelector('[data-highlighted="true"]')?.textContent).toContain('当前异常')

  const testBtn = host.querySelector<HTMLButtonElement>('[aria-label="测试 gpt-5"]')!
  await act(async () => {
    testBtn.click()
    await Promise.resolve()
    await Promise.resolve()
  })
  expect(api.testProvider).toHaveBeenCalledWith('openai', expect.objectContaining({ model: 'gpt-5' }), expect.any(AbortSignal))
  expect(host.textContent).toContain('可在下方直接更换其他可用模型')
})

it('jumps from AIIssuePanel Check model settings straight to the failing provider and model in AISection', async () => {
  const stamp = '2026-11-24T12:00:00Z'
  setApiSessionUser(1)
  useAuthStore.setState({
    isAuthenticated: true,
    user: { id: 1, username: 'tester', email: 't@example.com', is_active: true, created_at: stamp },
  })
  const deepseekProv: AIProvider = {
    ...provider(),
    provider_name: 'deepseek',
    display_name: 'DeepSeek',
    api_key_masked: '••••1234',
    model: 'deepseek-v4.1-flash',
    available_models: ['deepseek-v4.1-flash'],
    is_active: true,
  }
  const openaiProv: AIProvider = {
    ...provider(),
    provider_name: 'openai',
    display_name: 'OpenAI',
    base_url: 'https://api.openai.com/v1',
    api_key_masked: '••••9999',
    model: 'gpt-5',
    available_models: ['gpt-5', 'gpt-4o'],
    is_active: false,
  }
  api.getAllProviders.mockResolvedValue([deepseekProv, openaiProv])
  api.getRoutingSettings.mockResolvedValue([
    { scenario: 'conversation_digest', label: '对话摘要与记忆整理', provider_name: 'openai', model: 'gpt-4o' },
  ])
  api.getSearchSettings.mockRejectedValue(new Error('skip'))
  api.getRagSettings.mockRejectedValue(new Error('skip'))
  api.getToolRouter.mockResolvedValue({
    enabled: false,
    base_url: null,
    api_key_masked: '',
    has_api_key: false,
    model: null,
    protocol: 'systemone',
    retries: 2,
  })
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (String(url).includes('/api/ai/issues')) {
      return Response.json({
        items: [{
          id: 99,
          operation: 'conversation_digest',
          title: '对话摘要生成失败',
          code: 'provider_timeout',
          message: 'timeout',
          action: '自动重试次数已用完。请在 AI 设置中测试连接，恢复后手动重试。',
          status: 'paused',
          attempts: 3,
          max_attempts: 3,
          retryable: true,
          next_retry_at: null,
          upstream_status: 504,
          provider_name: 'openai',
          model_name: 'gpt-4o',
          created_at: stamp,
          updated_at: stamp,
        }],
        retry_limit: 3,
      })
    }
    return Response.json({ cross_conversation_enabled: true, max_tool_rounds: 30 })
  }))

  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  await act(async () => {
    root.render(
      <QueryClientProvider client={qc}>
        <TooltipProvider>
          <AISection />
        </TooltipProvider>
      </QueryClientProvider>,
    )
    await Promise.resolve()
    await Promise.resolve()
  })
  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, 20))
  })

  // Initially active provider is DeepSeek; clicking "检查模型设置" jumps to OpenAI + gpt-4o.
  expect(host.textContent).toContain('对话摘要生成失败')
  await clickButton('检查模型设置')
  expect(host.textContent).toContain('排查「对话摘要与记忆整理」出问题的模型')
  expect(host.textContent).toContain('OpenAI · gpt-4o')
  expect(host.querySelector('[data-highlighted="true"]')?.textContent).toContain('gpt-4o')
  expect(api.testProvider).not.toHaveBeenCalled()
  qc.clear()
  setApiSessionUser(null)
})

it('clears the abnormal highlight and recovers the issue when manual test succeeds, and flags failing models', async () => {
  const mixedProvider: AIProvider = {
    ...provider(),
    provider_name: 'openai',
    display_name: 'ChatGPT / OpenAI',
    api_protocol: 'responses',
    base_url: 'https://relay.example/v1',
    api_key_masked: '••••5678',
    model: 'gpt-6.1-sol',
    available_models: ['gpt-6.1-sol', 'deepseek-v4.1-flash'],
    is_active: true,
  }
  api.testProvider.mockImplementation(async (_provider: string, req: { model?: string }) => {
    if (req.model === 'gpt-6.1-sol') return { success: true, message: 'ok' }
    return { success: false, code: 'provider_request_failed', message: '400' }
  })
  const onRecovered = vi.fn().mockResolvedValue(undefined)

  await act(async () => root.render(
    <TooltipProvider>
      <ModelConnection
        provider={mixedProvider}
        primary={mixedProvider}
        locked={false}
        onLock={vi.fn()}
        onDeleted={vi.fn()}
        onSaved={vi.fn()}
        onIssueRecovered={onRecovered}
        inspectTarget={{
          issueId: 3,
          providerName: 'openai',
          model: 'gpt-6.1-sol',
          scenario: 'conversation_digest',
          scenarioLabel: '对话摘要与记忆整理',
          nonce: 2,
        }}
      />
    </TooltipProvider>,
  ))

  expect(host.querySelector('[data-highlighted="true"]')?.textContent).toContain('当前异常')

  // Manually test gpt-6.1-sol right on the highlighted row -> passes -> abnormal highlight clears & issue recovers.
  const solTestBtn = host.querySelector<HTMLButtonElement>('[aria-label="测试 gpt-6.1-sol"]')!
  await act(async () => {
    solTestBtn.click()
    await Promise.resolve()
    await Promise.resolve()
  })
  expect(onRecovered).toHaveBeenCalledWith(3)
  expect(host.querySelector('[data-highlighted="true"]')).toBeNull()
  expect(host.textContent).not.toContain('当前异常')
  expect(host.querySelector('[data-status="passed"]')?.textContent).toContain('测试正常')
  expect(host.querySelector('[data-state="verified"]')).toBeTruthy()

  // Manually test deepseek-v4.1-flash -> fails -> marked as 测试失败.
  const dsTestBtn = host.querySelector<HTMLButtonElement>('[aria-label="测试 deepseek-v4.1-flash"]')!
  await act(async () => {
    dsTestBtn.click()
    await Promise.resolve()
    await Promise.resolve()
  })
  expect(host.querySelector('[data-status="failed"]')?.textContent).toContain('deepseek-v4.1-flash')
  expect(host.querySelector('[data-status="failed"]')?.textContent).toContain('测试失败')
})

it('places JEV smart routing inside Advanced settings instead of at the top level', async () => {
  const activeProv: AIProvider = {
    ...provider(),
    api_key_masked: '••••1234',
    is_active: true,
  }
  api.getAllProviders.mockResolvedValue([activeProv])
  api.getRoutingSettings.mockResolvedValue([])
  api.getSearchSettings.mockRejectedValue(new Error('skip'))
  api.getRagSettings.mockRejectedValue(new Error('skip'))
  api.getToolRouterSettings.mockResolvedValue({
    enabled: false,
    base_url: null,
    api_key_masked: '',
    has_api_key: false,
    model: null,
    protocol: 'systemone',
    retries: 2,
  })
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ items: [], retry_limit: 3 })))

  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  await act(async () => {
    root.render(
      <QueryClientProvider client={qc}>
        <TooltipProvider>
          <AISection />
        </TooltipProvider>
      </QueryClientProvider>,
    )
    await Promise.resolve()
    await Promise.resolve()
  })

  await vi.waitFor(() => expect(host.textContent).toContain('高级设置'))

  // Collapsed by default: JEV settings are hidden inside 高级设置
  expect(host.textContent).not.toContain('JEV 智能路由')
  const advBtn = [...host.querySelectorAll('button')].find(el => el.textContent?.includes('高级设置'))!
  await act(async () => {
    advBtn.click()
    await Promise.resolve()
    await Promise.resolve()
  })

  const advPanel = host.querySelector('#ai-advanced')!
  expect(advPanel.textContent).toContain('JEV 智能路由')
  expect(advPanel.textContent).not.toContain('JEV 所用连接')
  qc.clear()
})

function searchSettings(overrides: Partial<SearchSettings> = {}): SearchSettings {
  return {
    enabled: true,
    coach_web_search_enabled: true,
    default_mode: 'auto',
    provider: 'auto',
    tavily_api_key_masked: '',
    tavily_search_depth: 'basic',
    tavily_max_results: 5,
    tavily_chunks_per_source: 3,
    tavily_include_answer: false,
    tavily_include_raw_content: false,
    timeout_seconds: 15,
    fallback_enabled: true,
    ...overrides,
  }
}

async function renderWebSearchSection(overrides: Partial<SearchSettings> = {}) {
  const activeProv: AIProvider = {
    ...provider(),
    api_key_masked: '••••1234',
    is_active: true,
  }
  const initialSearch = searchSettings(overrides)
  api.getAllProviders.mockResolvedValue([activeProv])
  api.getRoutingSettings.mockResolvedValue([])
  api.getSearchSettings.mockResolvedValue(initialSearch)
  api.updateSearchSettings.mockImplementation(async (patch: Partial<SearchSettings>) => ({
    ...initialSearch,
    ...patch,
  }))
  api.getRagSettings.mockRejectedValue(new Error('skip'))
  api.getToolRouterSettings.mockResolvedValue({
    enabled: false,
    base_url: null,
    api_key_masked: '',
    has_api_key: false,
    model: null,
    protocol: 'systemone',
    retries: 2,
  })
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (String(url).includes('/api/ai/issues')) return Response.json({ items: [], retry_limit: 3 })
    return Response.json({ cross_conversation_enabled: true, max_tool_rounds: 30 })
  }))

  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  await act(async () => {
    root.render(
      <QueryClientProvider client={qc}>
        <TooltipProvider>
          <AISection />
        </TooltipProvider>
      </QueryClientProvider>,
    )
    await Promise.resolve()
    await Promise.resolve()
  })

  await vi.waitFor(() => expect(host.textContent).toContain('高级设置'))
  await clickButton('高级设置')
  await vi.waitFor(() => expect(host.querySelector('[aria-label="搜索引擎"]')).toBeTruthy())
  return qc
}

async function chooseSelectOption(ariaLabel: string, optionLabel: string) {
  const trigger = host.querySelector<HTMLButtonElement>(`[aria-label="${ariaLabel}"]`)!
  expect(trigger, `missing select ${ariaLabel}`).toBeTruthy()
  await act(async () => {
    trigger.focus()
    trigger.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }))
    await Promise.resolve()
    await Promise.resolve()
  })
  const option = [...document.body.querySelectorAll<HTMLElement>('[role="option"]')].find(
    el => el.textContent?.includes(optionLabel),
  )
  expect(option, `missing option ${optionLabel}`).toBeTruthy()
  await act(async () => {
    option!.click()
    await Promise.resolve()
    await Promise.resolve()
  })
}

it('renders the concise search provider selector and hides redundant depth/limit/fallback controls in WebSearchGroup', async () => {
  const qc = await renderWebSearchSection({ provider: 'random' })
  const trigger = host.querySelector<HTMLButtonElement>('[aria-label="搜索引擎"]')!
  expect(trigger.textContent).toContain('随机轮换')
  expect(trigger.textContent).not.toContain('免 Key')
  expect(host.textContent).not.toContain('搜索深度')
  expect(host.textContent).not.toContain('结果数量')
  expect(host.textContent).not.toContain('失败时使用兜底搜索')
  expect(host.querySelector('[aria-label="默认联网方式"]')).toBeNull()
  const promoLink = host.querySelector<HTMLAnchorElement>('a[href="https://api.xyleisure.site/"]')
  expect(promoLink).toBeTruthy()
  qc.clear()
})

it('updates the search provider and rotating multi-keys when changed and saved in WebSearchGroup', async () => {
  const qc = await renderWebSearchSection({ provider: 'auto' })
  await chooseSelectOption('搜索引擎', 'Exa')

  const keyArea = document.getElementById('search-provider-keys') as HTMLTextAreaElement
  expect(keyArea).toBeTruthy()
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(keyArea, 'exa-key-1\nexa-key-2')
    keyArea.dispatchEvent(new Event('input', { bubbles: true }))
  })

  await clickButton('保存联网设置')
  expect(api.updateSearchSettings).toHaveBeenCalledWith({
    provider: 'exa',
    fallback_enabled: true,
    provider_api_keys: { exa: 'exa-key-1\nexa-key-2' },
  })
  qc.clear()
})

it('selects, tests, and saves the ddgs search provider in WebSearchGroup', async () => {
  api.testSearchSettings.mockResolvedValue({
    success: true,
    message: 'ok',
    provider: 'ddgs',
    result_count: 5,
  })
  const qc = await renderWebSearchSection({ provider: 'auto' })
  const trigger = host.querySelector<HTMLButtonElement>('[aria-label="搜索引擎"]')!
  expect(trigger.textContent).toContain('自动')

  await chooseSelectOption('搜索引擎', 'DDGS')
  expect(document.getElementById('search-provider-keys')).toBeNull()
  await clickButton('测试搜索')

  expect(api.testSearchSettings).toHaveBeenCalledWith({
    provider: 'ddgs',
  })
  expect(host.textContent).toContain('连接测试通过（ddgs，返回 5 条结果）。')

  await clickButton('保存联网设置')
  expect(api.updateSearchSettings).toHaveBeenCalledWith({ provider: 'ddgs', fallback_enabled: true })
  qc.clear()
})

it('passes provider to testSearchSettings and displays returned provider and result count', async () => {
  api.testSearchSettings.mockResolvedValue({
    success: true,
    message: 'ok',
    provider: 'exa',
    result_count: 3,
  })
  const qc = await renderWebSearchSection({ provider: 'auto' })
  await chooseSelectOption('搜索引擎', 'Exa')
  await clickButton('测试搜索')

  expect(api.testSearchSettings).toHaveBeenCalledWith({
    provider: 'exa',
  })
  expect(host.textContent).toContain('连接测试通过（exa，返回 3 条结果）。')
  qc.clear()
})

it('recovers matching AI issues across all locale cache entries when manual model test passes', async () => {
  const stamp = '2026-11-24T12:00:00Z'
  setApiSessionUser(1)
  useAuthStore.setState({
    isAuthenticated: true,
    user: { id: 1, username: 'tester', email: 't@example.com', is_active: true, created_at: stamp },
  })
  const openaiProv: AIProvider = {
    ...provider(),
    provider_name: 'openai',
    display_name: 'OpenAI',
    base_url: 'https://api.openai.com/v1',
    api_key_masked: '••••9999',
    model: 'gpt-4o',
    available_models: ['gpt-4o'],
    is_active: true,
  }
  const issue = {
    id: 99,
    operation: 'conversation_digest',
    title: '对话摘要生成失败',
    code: 'provider_timeout',
    message: 'timeout',
    action: '请在 AI 设置中测试连接。',
    status: 'paused' as const,
    attempts: 3,
    max_attempts: 3,
    retryable: true,
    next_retry_at: null,
    upstream_status: 504,
    provider_name: 'openai',
    model_name: 'gpt-4o',
    created_at: stamp,
    updated_at: stamp,
  }
  api.getAllProviders.mockResolvedValue([openaiProv])
  api.getRoutingSettings.mockResolvedValue([])
  api.getSearchSettings.mockRejectedValue(new Error('skip'))
  api.getRagSettings.mockRejectedValue(new Error('skip'))
  api.getToolRouterSettings.mockResolvedValue({
    enabled: false,
    base_url: null,
    api_key_masked: '',
    has_api_key: false,
    model: null,
    protocol: 'systemone',
    retries: 2,
  })
  api.testProvider.mockResolvedValue({ success: true, message: 'ok' })

  let issues = [issue]
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const path = String(url)
    if (path.includes('/api/ai/issues/99/recover') && init?.method === 'POST') {
      issues = []
      return Response.json({ ok: true })
    }
    if (path.includes('/api/ai/issues')) {
      return Response.json({ items: issues, retry_limit: 3 })
    }
    return Response.json({ cross_conversation_enabled: true, max_tool_rounds: 30 })
  })
  vi.stubGlobal('fetch', fetchMock)

  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  // Seed another locale branch to verify setQueriesData/invalidateQueries updates every locale entry.
  qc.setQueryData(aiIssuesKey(1, 'en-US'), { items: [issue], retry_limit: 3 })

  await act(async () => {
    root.render(
      <QueryClientProvider client={qc}>
        <TooltipProvider>
          <AISection />
        </TooltipProvider>
      </QueryClientProvider>,
    )
    await Promise.resolve()
    await Promise.resolve()
  })
  await vi.waitFor(() => expect(host.textContent).toContain('对话摘要生成失败'))

  const testBtn = host.querySelector<HTMLButtonElement>('[aria-label="测试 gpt-4o"]')!
  expect(testBtn).toBeTruthy()
  await act(async () => {
    testBtn.click()
    await Promise.resolve()
    await Promise.resolve()
  })

  await vi.waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/api/ai/issues/99/recover'),
      expect.objectContaining({ method: 'POST' }),
    )
  })
  await vi.waitFor(() => expect(host.textContent).toContain('当前没有模型问题'))
  expect(qc.getQueryData<{ items: unknown[] }>(aiIssuesKey(1, 'en-US'))?.items).toEqual([])
  expect(qc.getQueryData<{ items: unknown[] }>(aiIssuesKey(1, 'zh-CN'))?.items).toEqual([])
  qc.clear()
  setApiSessionUser(null)
})

it('RagGroup toggles auto_vectorize independently and rolls back on failure', async () => {
  api.getAllProviders.mockResolvedValue([provider()])
  api.getRoutingSettings.mockResolvedValue([])
  api.getSearchSettings.mockRejectedValue(new Error('skip'))
  api.getRagSettings.mockResolvedValue({
    api_key_masked: 'sk-****1234',
    base_url: 'https://api.example.com/v1',
    model: 'text-embedding-3-small',
    auto_vectorize: true,
    initialized: true,
    total_chunks: 12,
    chunk_size: 512,
    chunk_overlap: 64,
    top_k: 5,
    similarity_threshold: 0.3,
    embedding_enabled: true,
    fallback_active: false,
  })
  api.updateRagSettings.mockResolvedValueOnce({
    ok: true,
    api_key_masked: 'sk-****1234',
    base_url: 'https://api.example.com/v1',
    model: 'text-embedding-3-small',
    auto_vectorize: false,
  })
  api.getToolRouterSettings.mockResolvedValue({
    enabled: false,
    base_url: null,
    api_key_masked: '',
    has_api_key: false,
    model: null,
    protocol: 'systemone',
    retries: 2,
  })

  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  await act(async () => {
    root.render(
      <QueryClientProvider client={qc}>
        <TooltipProvider>
          <AISection />
        </TooltipProvider>
      </QueryClientProvider>,
    )
    await Promise.resolve()
    await Promise.resolve()
  })

  await vi.waitFor(() => expect(host.textContent).toContain('高级设置'))
  const advBtn = Array.from(host.querySelectorAll<HTMLButtonElement>('button')).find(b => b.textContent?.includes('高级设置'))!
  expect(advBtn).toBeTruthy()
  await act(async () => {
    advBtn.click()
    await Promise.resolve()
    await Promise.resolve()
  })

  await vi.waitFor(() => expect(host.textContent).toContain('允许导入时自动向量化'))
  const switches = Array.from(host.querySelectorAll<HTMLButtonElement>('button[role="switch"]'))
  const ragSwitch = switches.find(btn => btn.closest('label')?.textContent?.includes('允许导入时自动向量化') || btn.parentElement?.textContent?.includes('允许导入时自动向量化'))
  expect(ragSwitch).toBeTruthy()
  expect(ragSwitch!.getAttribute('aria-checked')).toBe('true')

  // Editing model input before toggling must not lose unsaved text
  const modelInput = host.querySelector<HTMLInputElement>('#rag-model')!
  expect(modelInput).toBeTruthy()
  const nativeSetter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!
  await act(async () => {
    nativeSetter.call(modelInput, 'bge-m3-draft')
    modelInput.dispatchEvent(new Event('input', { bubbles: true }))
  })

  api.getRagSettings.mockResolvedValue({
    api_key_masked: 'sk-****1234',
    base_url: 'https://api.example.com/v1',
    model: 'text-embedding-3-small',
    auto_vectorize: false,
    initialized: true,
    total_chunks: 12,
    chunk_size: 512,
    chunk_overlap: 64,
    top_k: 5,
    similarity_threshold: 0.3,
    embedding_enabled: true,
    fallback_active: false,
  })

  await act(async () => {
    ragSwitch!.click()
    await Promise.resolve()
    await Promise.resolve()
  })

  await vi.waitFor(() => expect(api.updateRagSettings).toHaveBeenCalledWith({ auto_vectorize: false }))
  expect(ragSwitch!.getAttribute('aria-checked')).toBe('false')
  expect(modelInput.value).toBe('bge-m3-draft')

  // Failure rolls switch state back to previous value
  api.updateRagSettings.mockRejectedValueOnce(new Error('network down'))
  await act(async () => {
    ragSwitch!.click()
    await Promise.resolve()
    await Promise.resolve()
  })
  await vi.waitFor(() => expect(ragSwitch!.getAttribute('aria-checked')).toBe('false'))
  qc.clear()
})

it('dims persisted unavailable models and upstream-removed models in ModelConnection, and restores brightness after passing test', async () => {
  const relayProvider: AIProvider = {
    ...provider(),
    provider_name: 'xyleisure',
    display_name: 'XY Relay',
    api_protocol: 'chat_completions',
    base_url: 'https://relay.example/v1',
    api_key_masked: '••••5678',
    model: 'gemini-4-neon-xhigh',
    available_models: ['gemini-4-neon-xhigh', 'gemini-4-neon', 'legacy-dropped'],
    model_statuses: {
      'gemini-4-neon-xhigh': { status: 'unavailable', reason: 'model_not_found' },
    },
    is_active: true,
  }
  api.searchProviderModels.mockResolvedValue({
    provider_name: 'xyleisure',
    models: ['gemini-4-neon', 'gpt-5'],
  })
  api.testProvider.mockResolvedValue({ success: true, message: 'ok' })
  const onAvailabilityChanged = vi.fn()

  await act(async () => root.render(
    <TooltipProvider>
      <ModelConnection
        provider={relayProvider}
        primary={relayProvider}
        locked={false}
        onLock={vi.fn()}
        onDeleted={vi.fn()}
        onSaved={vi.fn()}
        onAvailabilityChanged={onAvailabilityChanged}
      />
    </TooltipProvider>,
  ))

  const rows = () => [...host.querySelectorAll<HTMLLIElement>('ul[aria-label="模型列表"] > li')]
  const findRow = (id: string) => rows().find(li => li.querySelector('span[title]')?.textContent === id)

  // Persisted unavailable model is dimmed with neutral "不可用" badge; healthy model is not dimmed.
  expect(findRow('gemini-4-neon-xhigh')?.dataset.unavailable).toBe('true')
  expect(findRow('gemini-4-neon-xhigh')?.dataset.status).toBe('unavailable')
  expect(findRow('gemini-4-neon-xhigh')?.textContent).toContain('不可用')
  expect(findRow('gemini-4-neon')?.dataset.unavailable).toBeUndefined()

  // Fetching upstream catalog that omits "legacy-dropped" dims it too and notifies availability refresh.
  await clickButton('获取模型')
  expect(findRow('legacy-dropped')?.dataset.unavailable).toBe('true')
  expect(findRow('legacy-dropped')?.textContent).toContain('不可用')
  expect(onAvailabilityChanged).toHaveBeenCalledTimes(1)

  // Re-testing gemini-4-neon-xhigh and passing clears its dimmed unavailable state.
  const testBtn = host.querySelector<HTMLButtonElement>('[aria-label="测试 gemini-4-neon-xhigh"]')!
  await act(async () => {
    testBtn.click()
    await Promise.resolve()
    await Promise.resolve()
  })
  expect(findRow('gemini-4-neon-xhigh')?.dataset.unavailable).toBeUndefined()
  expect(findRow('gemini-4-neon-xhigh')?.dataset.status).toBe('passed')
  expect(findRow('gemini-4-neon-xhigh')?.textContent).toContain('测试正常')
  expect(onAvailabilityChanged).toHaveBeenCalledTimes(2)
})

it('allows renaming display_name on an existing provider while keeping provider_name read-only', async () => {
  const existing: AIProvider = {
    provider_name: 'custom-relay',
    display_name: '中转站 A',
    api_protocol: 'chat_completions',
    api_key_masked: 'sk-***1234',
    base_url: 'https://relay.example.com/v1',
    model: 'gpt-5',
    available_models: ['gpt-5'],
    is_active: true,
    enabled: true,
  }
  const updated: AIProvider = { ...existing, display_name: '我的主力中转站' }
  api.updateProvider.mockResolvedValue(updated)
  const onSaved = vi.fn()

  await act(async () => root.render(
    <TooltipProvider>
      <ModelConnection
        provider={existing}
        primary={existing}
        locked={false}
        onLock={vi.fn()}
        onDeleted={vi.fn()}
        onSaved={onSaved}
      />
    </TooltipProvider>,
  ))

  const nameInput = host.querySelector<HTMLInputElement>('#ai-name')!
  const idInput = host.querySelector<HTMLInputElement>('#ai-identifier')!
  expect(nameInput).toBeTruthy()
  expect(nameInput.value).toBe('中转站 A')
  expect(idInput).toBeTruthy()
  expect(idInput.value).toBe('custom-relay')
  expect(idInput.disabled).toBe(true)

  await setInput('ai-name', '我的主力中转站')
  await clickButton('仅保存')

  expect(api.updateProvider).toHaveBeenCalledWith(
    'custom-relay',
    expect.objectContaining({ display_name: '我的主力中转站' }),
  )
  expect(onSaved).toHaveBeenCalledWith(updated)
})
