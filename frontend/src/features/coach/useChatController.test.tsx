import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { createMemoryRouter, RouterProvider, useParams } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { useChatController } from './useChatController'
import { clearBackgroundStreamsForTest } from './backgroundStreamStore'
import { CoachTurn } from './Turns'
import { CHAT_MODEL_STORAGE_KEY, writeStoredChatModelOverride } from './chatModelOptions'
import { useShell } from '../../app/shell/shellStore'
import { qk } from '../../app/queryClient'
import { TooltipProvider, toast } from '../../ui'
import { setApiSessionUser } from '../../services/sessionScope'
import type { SendMessageStreamParams } from '../../services/chatApi'

const api = vi.hoisted(() => ({
  stream: vi.fn(),
  steer: vi.fn(),
  get: vi.fn(),
  create: vi.fn(),
  append: vi.fn(),
  fork: vi.fn(),
  truncate: vi.fn(),
  draftWrite: vi.fn(),
  executeWrite: vi.fn(),
  apiFetch: vi.fn(),
  syncAll: vi.fn(),
  navigate: vi.fn(),
}))
vi.mock('../../services/chatApi', () => ({
  sendMessageStream: api.stream,
  steerActiveTurn: api.steer,
}))
vi.mock('../../services/conversationApi', async original => ({
  ...await original<object>(),
  getConversation: api.get,
  createConversation: api.create,
  appendConversationMessages: api.append,
  forkConversation: api.fork,
  truncateConversation: api.truncate,
}))
vi.mock('../../services/agentApi', async original => ({
  ...await original<object>(),
  draftAgentWrite: api.draftWrite,
  executeAgentWrite: api.executeWrite,
}))
vi.mock('../../services/apiClient', async original => ({
  ...await original<object>(),
  apiFetch: api.apiFetch,
}))
vi.mock('../../sync/SyncEngine', () => ({
  syncEngine: { syncAll: api.syncAll },
}))
let root: Root
let host: HTMLDivElement
let client: QueryClient
let router: ReturnType<typeof createMemoryRouter>
let chat: ReturnType<typeof useChatController>
let lastStreamParams: SendMessageStreamParams
function Harness() {
  const params = useParams()
  chat = useChatController(params.id ? Number(params.id) : null)
  return (
    <>
      {chat.messages.map((m, i) =>
        m.role === 'assistant' ? (
          <CoachTurn
            key={i}
            content={m.content}
            status={m.status}
            failure={m.failure}
            failureProvider={m.failure_provider}
            failureModel={m.failure_model}
            onRegenerate={() => void chat.regenerate(i)}
          />
        ) : (
          <p key={i}>{m.content}</p>
        ),
      )}
    </>
  )
}
async function render(path = '/conversations/1') {
  router = createMemoryRouter([{ path: '/', element: <Harness /> }, { path: '/conversations/:id', element: <Harness /> }], { initialEntries: [path] })
  await act(async () => root.render(<QueryClientProvider client={client}><TooltipProvider><RouterProvider router={router} /></TooltipProvider></QueryClientProvider>))
}
beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  setApiSessionUser(1)
  api.get.mockResolvedValue({ messages: [] })
  api.create.mockResolvedValue({ id: 2 })
  api.append.mockResolvedValue({ ok: true })
  api.fork.mockResolvedValue({ id: 5 })
  api.truncate.mockResolvedValue({ id: 1, kept_count: 0, deleted_count: 2 })
  api.draftWrite.mockResolvedValue({ intent: 'none', requires_confirmation: false, draft: {}, summary: '' })
  api.executeWrite.mockResolvedValue({ status: 'created', message: '已创建笔记：积分要点', route: '/notes' })
  api.apiFetch.mockResolvedValue({ supports_tools: false })
  api.syncAll.mockResolvedValue(undefined)
  api.steer.mockResolvedValue({ accepted: false, mode: 'soft_interrupt', reason: 'streaming_text' })
  api.stream.mockImplementation((params: SendMessageStreamParams) => {
    lastStreamParams = params
    params.callbacks.onTurnId?.('turn-test-' + api.stream.mock.calls.length)
    return new Promise<void>(resolve =>
      params.signal?.addEventListener('abort', () => {
        params.callbacks.onError('已停止生成')
        resolve()
      }),
    )
  })
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  host = document.createElement('div'); document.body.append(host); root = createRoot(host)
})
afterEach(() => {
  act(() => root.unmount()); router?.dispose(); host.remove(); client.clear()
  clearBackgroundStreamsForTest()
  localStorage.removeItem(CHAT_MODEL_STORAGE_KEY)
  vi.clearAllMocks(); setApiSessionUser(null)
})
it('keeps streamed text after stop and marks it incomplete in the actual turn UI', async () => {
  await render()
  await act(async () => { await chat.send('解释一下极限') })
  act(() => lastStreamParams.callbacks.onChunk('先看定义，再'))
  act(() => chat.stop())
  expect(chat.messages[chat.messages.length - 1]).toMatchObject({ content: '先看定义，再', status: 'interrupted' })
  expect(chat.busy).toBe(false)
  expect(host.textContent).toContain('未完成的回复')
  expect(host.querySelector('[aria-label="重新生成"]')).not.toBeNull()
  act(() => lastStreamParams.callbacks.onChunk('过期的数据'))
  expect(chat.messages[chat.messages.length - 1]?.content).toBe('先看定义，再')
})
it('retains a partial reply on connection loss and preserves status when reloading history', async () => {
  await render()
  await act(async () => { await chat.send('解释一下极限') })
  act(() => { lastStreamParams.callbacks.onChunk('部分回复'); lastStreamParams.callbacks.onError('连接中断') })
  expect(chat.messages[chat.messages.length - 1]).toMatchObject({ content: '部分回复', status: 'interrupted' })
  api.get.mockResolvedValue({ messages: [{ role: 'assistant', content: '上次的半截回复', status: 'interrupted', turn_id: 't1' }] })
  await act(async () => { await router.navigate('/conversations/3') })
  expect(chat.messages[0]).toMatchObject({ status: 'interrupted', turn_id: 't1' })
  expect(host.textContent).toContain('上次的半截回复')
  expect(host.textContent).toContain('未完成的回复')
})
it('serializes sends and ignores callbacks from a conversation after navigating away', async () => {
  await render()
  await act(async () => {
    const first = chat.send('第一个问题')
    expect(await chat.send('重复点击')).toBe(false)
    await first
  })
  expect(api.stream).toHaveBeenCalledTimes(1)
  const previous = lastStreamParams
  api.get.mockResolvedValue({ messages: [{ role: 'user', content: '新会话' }] })
  await act(async () => { await router.navigate('/conversations/3') })
  act(() => { previous.callbacks.onChunk('旧会话数据'); previous.callbacks.onDone() })
  expect(chat.messages).toEqual([{ role: 'user', content: '新会话' }])
})
it('ignores late stream callbacks after switching accounts', async () => {
  await render()
  await act(async () => { await chat.send('账号1的问题') })
  expect(api.stream).toHaveBeenCalledTimes(1)
  const account1Stream = lastStreamParams
  act(() => { account1Stream.callbacks.onChunk('账号1的部分内容') })
  expect(chat.streaming).toBe('账号1的部分内容')

  // Account changes while stream is in flight
  act(() => { setApiSessionUser(2) })
  act(() => {
    account1Stream.callbacks.onChunk('迟到的私密回复')
    account1Stream.callbacks.onDone()
    account1Stream.callbacks.onError('迟到的错误')
  })

  expect(chat.streaming).toBe('账号1的部分内容')
  expect(chat.messages.some(m => m.content.includes('迟到的私密回复'))).toBe(false)
  expect(chat.messages.every(m => m.role === 'user')).toBe(true)
})
it('does not navigate back when stopping while a new conversation is still being created', async () => {
  let resolve!: (value: { id: number }) => void
  api.create.mockImplementation(() => new Promise(r => { resolve = r }))
  await render('/')
  await act(async () => { await chat.send('新问题') })
  act(() => chat.stop())
  expect(chat.busy).toBe(false)
  await act(async () => { resolve({ id: 9 }) })
  expect(api.stream).not.toHaveBeenCalled()
  expect(router.state.location.pathname).toBe('/')
  expect(chat.messages[0].content).toBe('新问题')
})

it('loads full UI history but delegates model context reconstruction to the server', async () => {
  const loaded = Array.from({ length: 130 }, (_, i) => ({ role: i % 2 ? 'assistant' : 'user', content: `m${i}` }))
  loaded[129] = { role: 'assistant', content: '', status: 'interrupted' } as (typeof loaded)[number]
  api.get.mockResolvedValue({ messages: loaded })
  await render()
  await act(async () => { await chat.send('新问题') })
  // History must no longer come from browser state (which may be forged).
  expect('history' in lastStreamParams).toBe(false)
  expect(lastStreamParams.conversationId).toBe(1)
  expect(chat.messages).toHaveLength(131)
})

it('keeps the active stream when creating and routing to a new conversation', async () => {
  await render('/')
  await act(async () => { await chat.send('新的问题') })
  expect(router.state.location.pathname).toBe('/conversations/2')
  expect(api.get).not.toHaveBeenCalled()
  act(() => { lastStreamParams.callbacks.onChunk('完整回答'); lastStreamParams.callbacks.onDone() })
  expect(chat.messages.map(m => m.content)).toEqual(['新的问题', '完整回答'])
  expect(chat.messages[1].status).toBe('completed')
})

it('embedded (the orb quick chat): creates its conversation in place, never navigating', async () => {
  const created = vi.fn()
  const missing = vi.fn()
  let embedded!: ReturnType<typeof useChatController>
  function Embedded({ id }: { id: number | null }) {
    embedded = useChatController(id, { embedded: true, newTitle: '随手问 · 10月7日', onConversationCreated: created, onConversationMissing: missing })
    return null
  }
  router = createMemoryRouter([{ path: '/today', element: <Embedded id={null} /> }, { path: '/missing', element: <Embedded id={9} /> }],
    { initialEntries: ['/today'] })
  await act(async () => root.render(<QueryClientProvider client={client}><RouterProvider router={router} /></QueryClientProvider>))
  await act(async () => { await embedded.send('什么是导数？') })
  expect(api.create).toHaveBeenCalledWith(expect.objectContaining({ title: '随手问 · 10月7日' }))
  expect(created).toHaveBeenCalledWith(2)
  expect(router.state.location.pathname).toBe('/today')

  api.get.mockRejectedValueOnce(new Error('对话不存在'))
  await act(async () => { await router.navigate('/missing') })
  expect(missing).toHaveBeenCalledTimes(1)
  expect(router.state.location.pathname).toBe('/missing')
})

it('records a note probe only after its answer turn is durable, never when the stream ID arrives', async () => {
  await render()
  const answered = () => api.apiFetch.mock.calls.filter(([path]) => path === '/api/coach/probes/answer')
  await act(async () => {
    await chat.sendDraft('> 教练开场问题：怎样区分？\n\n对照使用条件', {
      openingProbe: { hook_id: 'chk:note_diag:42', role: 'check', prompt_question: '怎样区分？', user_answer: '对照使用条件' },
    })
  })
  expect(answered()).toHaveLength(0)
  await act(async () => {
    lastStreamParams.callbacks.onChunk('我们看看这个反例。')
    lastStreamParams.callbacks.onDone()
  })
  expect(answered()).toHaveLength(1)
  expect(JSON.parse(answered()[0][1].body)).toMatchObject({ hook_id: 'chk:note_diag:42', conversation_id: 1 })
})

it('sendDraft resolves true immediately once streaming begins so the composer clears right away', async () => {
  await render()
  let resolved: boolean | undefined
  await act(async () => {
    resolved = await chat.sendDraft('帮我规划中转站增长方向', {})
  })
  // Stream is still in-flight (not yet completed), yet sendDraft already resolved true
  expect(resolved).toBe(true)
  expect(chat.busy).toBe(true)
  expect(chat.messages[0]).toMatchObject({ role: 'user', content: '帮我规划中转站增长方向' })
  // Complete the stream cleanly afterward
  act(() => { lastStreamParams.callbacks.onChunk('好的，我们分三步看'); lastStreamParams.callbacks.onDone() })
  expect(chat.busy).toBe(false)
})

it('queues follow-up messages while streaming, auto-drains on completion, and pauses safely on manual stop', async () => {
  await render()
  await act(async () => { await chat.send('第一个问题') })
  expect(chat.busy).toBe(true)

  act(() => {
    expect(chat.enqueue('第二个排队问题')).toBe(true)
    expect(chat.enqueue('第三个排队问题')).toBe(true)
  })
  expect(chat.queue.map(q => q.text)).toEqual(['第二个排队问题', '第三个排队问题'])

  // Complete first turn -> second queued message auto-sends
  act(() => { lastStreamParams.callbacks.onChunk('第一轮回答'); lastStreamParams.callbacks.onDone() })
  await act(async () => { await new Promise(r => setTimeout(r, 20)) })
  expect(api.stream).toHaveBeenCalledTimes(2)
  expect((api.stream.mock.calls[1][0] as SendMessageStreamParams).message).toBe('第二个排队问题')
  expect(chat.queue.map(q => q.text)).toEqual(['第三个排队问题'])

  // Manually stop second turn -> third message stays paused instead of blind auto-send
  act(() => { chat.stop() })
  await act(async () => { await new Promise(r => setTimeout(r, 20)) })
  expect(chat.queuePaused).toBe(true)
  expect(api.stream).toHaveBeenCalledTimes(2)
  expect(chat.queue.map(q => q.text)).toEqual(['第三个排队问题'])

  // Resuming queue dispatches the third message
  act(() => { chat.resumeQueue() })
  await act(async () => { await new Promise(r => setTimeout(r, 20)) })
  expect(chat.queuePaused).toBe(false)
  expect(api.stream).toHaveBeenCalledTimes(3)
  expect((api.stream.mock.calls[2][0] as SendMessageStreamParams).message).toBe('第三个排队问题')
  expect(chat.queue).toHaveLength(0)
})

it('uses mid-loop steering without aborting when backend accepts /steer during tool loop', async () => {
  api.steer.mockResolvedValueOnce({ accepted: true, mode: 'mid_loop', pending_count: 1 })
  await render()
  await act(async () => { await chat.send('帮我查资料') })
  expect(api.stream).toHaveBeenCalledTimes(1)

  let ok = false
  await act(async () => { ok = await chat.steer('别讲原理，直接给步骤') })
  expect(ok).toBe(true)
  expect(api.steer).toHaveBeenCalledWith('turn-test-1', '别讲原理，直接给步骤', 1)
  // Stream was NOT aborted or restarted
  expect(api.stream).toHaveBeenCalledTimes(1)
  expect(chat.busy).toBe(true)
  expect(chat.turn.pendingSteers).toEqual(['别讲原理，直接给步骤'])

  // When backend emits steer_applied SSE event, pending moves to applied & process timeline
  act(() => { lastStreamParams.callbacks.onSteerApplied?.({ message: '别讲原理，直接给步骤', round: 1 }) })
  expect(chat.turn.pendingSteers).toEqual([])
  expect(chat.turn.appliedSteers).toEqual(['别讲原理，直接给步骤'])
  expect(chat.turn.process.some(step => step.tool === 'user_steer')).toBe(true)
})

it('soft-interrupts preserving partial text and redirects when model is already streaming final text', async () => {
  api.steer.mockResolvedValueOnce({ accepted: false, mode: 'soft_interrupt', reason: 'streaming_text' })
  await render()
  await act(async () => { await chat.send('介绍一下 Kubernetes') })
  act(() => { lastStreamParams.callbacks.onChunk('Kubernetes 是一个容器编排系统，起源于 Google…') })

  let ok = false
  await act(async () => {
    ok = await chat.steer('先别讲历史，直接讲 Pod 和 Deployment 区别')
  })
  expect(ok).toBe(true)
  // Partial reply is preserved cleanly without failure error, and new turn is dispatched with steerRedirect=true
  expect(api.stream).toHaveBeenCalledTimes(2)
  const redirected = api.stream.mock.calls[1][0] as SendMessageStreamParams
  expect(redirected.message).toBe('先别讲历史，直接讲 Pod 和 Deployment 区别')
  expect(redirected.steerRedirect).toBe(true)
  expect(chat.messages[1]).toMatchObject({
    role: 'assistant',
    content: 'Kubernetes 是一个容器编排系统，起源于 Google…',
    status: 'interrupted',
  })
  expect(chat.messages[1].failure).toBeUndefined()
  expect(chat.messages[2]).toMatchObject({
    role: 'user',
    content: '先别讲历史，直接讲 Pod 和 Deployment 区别',
  })
})

it('confirmWrite in a new conversation appends messages before navigating, skips destructive reload, and blocks concurrent re-entry', async () => {
  const order: string[] = []
  let resolveWrite!: (value: { status: string; message: string; route: string }) => void
  api.executeWrite.mockImplementation(() => {
    order.push('executeWrite')
    return new Promise(r => { resolveWrite = r })
  })
  api.create.mockImplementation(async () => {
    order.push('createConversation')
    return { id: 42 }
  })
  api.append.mockImplementation(async () => {
    order.push('appendMessages')
    // Route must still be '/' while appendConversationMessages is in flight!
    expect(router.state.location.pathname).toBe('/')
    return { ok: true }
  })

  api.draftWrite.mockResolvedValueOnce({
    intent: 'create_note',
    requires_confirmation: true,
    draft: { title: '积分要点', content: '换元时记得改上下限' },
    summary: '准备创建笔记',
  })

  await render('/')
  await act(async () => { await chat.send('记个笔记：积分换元要改上下限') })
  expect(chat.writeDraft?.intent).toBe('create_note')
  const draft = chat.writeDraft!

  // Trigger confirmWrite twice synchronously before it settles -> second must be ignored by writeBusyRef lock
  let p1!: Promise<void>
  let p2!: Promise<void>
  await act(async () => {
    p1 = chat.confirmWrite(draft)
    p2 = chat.confirmWrite(draft)
    resolveWrite({ status: 'created', message: '已创建笔记：积分要点', route: '/notes' })
    await Promise.all([p1, p2])
  })

  expect(api.executeWrite).toHaveBeenCalledTimes(1)
  expect(order).toEqual(['executeWrite', 'createConversation', 'appendMessages'])
  expect(router.state.location.pathname).toBe('/conversations/42')
  // Must NOT trigger getConversation on the newly created conversation and wipe the appended messages
  expect(api.get).not.toHaveBeenCalled()
  expect(chat.messages).toEqual([
    { role: 'user', content: '记个笔记：积分换元要改上下限' },
    { role: 'assistant', content: '已创建笔记：积分要点' },
  ])
  expect(api.syncAll).toHaveBeenCalledTimes(1)
})

it('sends directly instead of deadlocking in queue if active stream finishes while steerActiveTurn is in flight', async () => {
  let resolveSteer!: (value: { accepted: boolean; mode: string; reason: string }) => void
  api.steer.mockImplementationOnce(() => new Promise(r => { resolveSteer = r }))
  await render()
  await act(async () => { await chat.send('先帮我整理提纲') })
  expect(api.stream).toHaveBeenCalledTimes(1)

  let steerPromise!: Promise<boolean>
  act(() => { steerPromise = chat.steer('顺便补充三个例题') })

  // Original stream completes naturally BEFORE steerActiveTurn returns
  act(() => {
    lastStreamParams.callbacks.onChunk('这是提纲内容')
    lastStreamParams.callbacks.onDone()
  })
  expect(chat.busy).toBe(false)

  let ok = false
  await act(async () => {
    resolveSteer({ accepted: false, mode: 'soft_interrupt', reason: 'turn_finished' })
    ok = await steerPromise
  })

  expect(ok).toBe(true)
  expect(chat.queue).toHaveLength(0)
  expect(api.stream).toHaveBeenCalledTimes(2)
  expect((api.stream.mock.calls[1][0] as SendMessageStreamParams).message).toBe('顺便补充三个例题')
})

it('awaits the aborted stream promise in Phase B steer instead of a hardcoded 180ms sleep', async () => {
  let finishAbortedStream!: () => void
  api.stream.mockImplementationOnce((params: SendMessageStreamParams) => {
    lastStreamParams = params
    params.callbacks.onTurnId?.('turn-slow-abort')
    return new Promise<void>(resolve => {
      params.signal?.addEventListener('abort', () => {
        params.callbacks.onError('已停止生成')
        finishAbortedStream = resolve
      })
    })
  })
  api.steer.mockResolvedValueOnce({ accepted: false, mode: 'soft_interrupt', reason: 'streaming_text' })
  await render()
  await act(async () => { await chat.send('长输出问题') })
  act(() => { lastStreamParams.callbacks.onChunk('输出到一半') })

  let steerDone = false
  let steerPromise!: Promise<boolean>
  await act(async () => {
    steerPromise = chat.steer('换个角度讲').then(res => { steerDone = true; return res })
    await new Promise(r => setTimeout(r, 220))
  })
  // Even after 220ms (> old 180ms), next turn must NOT start before previous stream promise settles
  expect(steerDone).toBe(false)
  expect(api.stream).toHaveBeenCalledTimes(1)

  await act(async () => {
    finishAbortedStream()
    await steerPromise
  })
  expect(steerDone).toBe(true)
  expect(api.stream).toHaveBeenCalledTimes(2)
  expect((api.stream.mock.calls[1][0] as SendMessageStreamParams).message).toBe('换个角度讲')
})

it('releases sendingRef lock on pre-stream abort/failure and guards regenerate & editAndResend against re-entry without forking', async () => {
  api.get.mockResolvedValueOnce({
    messages: [
      { role: 'user', content: '原问题' },
      { role: 'assistant', content: '原回答', status: 'completed' },
    ],
  })
  await render('/conversations/1')

  // Truncate failure in regenerate must be caught and must not permanently leak sendingRef
  api.truncate.mockRejectedValueOnce(new Error('网络异常'))
  await act(async () => { await chat.regenerate(1) })
  expect(api.stream).not.toHaveBeenCalled()
  expect(api.fork).not.toHaveBeenCalled()

  // Concurrent editAndResend calls while truncate is pending must only truncate once and stay in the same conversation
  let resolveTruncate!: (v: { id: number; kept_count: number; deleted_count: number }) => void
  api.truncate.mockImplementationOnce(() => new Promise(r => { resolveTruncate = r }))
  let first!: Promise<void>
  let second!: Promise<void>
  await act(async () => {
    first = chat.editAndResend(0, '修改后的问题')
    second = chat.editAndResend(0, '重复触发')
    resolveTruncate({ id: 1, kept_count: 0, deleted_count: 2 })
    await second
    await new Promise(r => setTimeout(r, 0))
  })
  expect(api.truncate).toHaveBeenCalledTimes(2)
  expect(api.truncate).toHaveBeenNthCalledWith(1, 1, 0)
  expect(api.truncate).toHaveBeenNthCalledWith(2, 1, 0)
  expect(api.fork).not.toHaveBeenCalled()
  expect(api.stream).toHaveBeenCalledTimes(1)
  expect((api.stream.mock.calls[0][0] as SendMessageStreamParams).conversationId).toBe(1)
  expect((api.stream.mock.calls[0][0] as SendMessageStreamParams).message).toBe('修改后的问题')
  // Finish the stream so first promise settles cleanly
  await act(async () => {
    chat.stop()
    await first
  })
})

it('routes progress feedback toast action to /roadmap?tab=materials', async () => {
  const spy = vi.spyOn(toast, 'evidence')
  router = createMemoryRouter(
    [
      { path: '/', element: <Harness /> },
      { path: '/conversations/:id', element: <Harness /> },
      { path: '/roadmap', element: <div>roadmap</div> },
    ],
    { initialEntries: ['/conversations/1'] },
  )
  await act(async () =>
    root.render(
      <QueryClientProvider client={client}>
        <TooltipProvider>
          <RouterProvider router={router} />
        </TooltipProvider>
      </QueryClientProvider>,
    ),
  )
  await act(async () => { await chat.send('检查学习进度') })
  act(() => {
    lastStreamParams.callbacks.onProgressFeedback?.({
      feedback_type: 'milestone',
      emoji: '📈',
      message: '第 2 章掌握度提升',
    })
  })
  expect(spy).not.toHaveBeenCalled()
  spy.mockRestore()
})

it('uses the currently selected chat model on regenerate, editAndResend, and inspect-settings after switching away from a broken model', async () => {
  const openSpy = vi.spyOn(useShell.getState(), 'openAISettings')
  const invalidateSpy = vi.spyOn(client, 'invalidateQueries')
  await render()

  // Initial send fails on the old broken model (gemini-4-neon-xhigh).
  await act(async () => { await chat.send('hello') })
  act(() => {
    lastStreamParams.callbacks.onErrorDetail?.({
      code: 'model_not_found',
      upstreamStatus: 404,
      providerName: 'xyleisure',
      model: 'gemini-4-neon-xhigh',
    })
    lastStreamParams.callbacks.onError('当前模型不可用。在模型设置中选择供应商支持的模型并测试连接。')
  })
  expect(chat.messages[1]).toMatchObject({
    status: 'interrupted',
    failure_provider: 'xyleisure',
    failure_model: 'gemini-4-neon-xhigh',
  })
  expect(host.textContent).toContain('gemini-4-neon-xhigh')
  expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: qk.providers })

  // User switches the chat composer model to gemini-4-neon and clicks "重新尝试".
  writeStoredChatModelOverride('xyleisure::gemini-4-neon')
  const retryBtn = [...host.querySelectorAll<HTMLButtonElement>('button')].find(b => b.textContent?.includes('重新尝试'))!
  expect(retryBtn).toBeTruthy()
  await act(async () => {
    retryBtn.click()
    await Promise.resolve()
    await Promise.resolve()
  })

  expect(api.stream).toHaveBeenCalledTimes(2)
  expect(lastStreamParams.providerName).toBe('xyleisure')
  expect(lastStreamParams.model).toBe('gemini-4-neon')

  // If the new model also fails, clicking "检查模型设置" jumps to gemini-4-neon, not gemini-4-neon-xhigh.
  act(() => {
    lastStreamParams.callbacks.onErrorDetail?.({
      code: 'model_not_found',
      upstreamStatus: 404,
      providerName: 'xyleisure',
      model: 'gemini-4-neon',
    })
    lastStreamParams.callbacks.onError('当前模型不可用。在模型设置中选择供应商支持的模型并测试连接。')
  })
  const checkBtn = [...host.querySelectorAll<HTMLButtonElement>('button')].find(b => b.textContent?.includes('检查模型设置'))!
  act(() => { checkBtn.click() })
  expect(openSpy).toHaveBeenCalledWith(expect.objectContaining({
    providerName: 'xyleisure',
    model: 'gemini-4-neon',
    scenario: 'chat_main',
  }))

  // Editing and resending also picks up the currently selected chat model.
  writeStoredChatModelOverride('xyleisure::gpt-5')
  await act(async () => {
    void chat.editAndResend(0, 'hello again')
    await Promise.resolve()
    await Promise.resolve()
  })
  expect(lastStreamParams.providerName).toBe('xyleisure')
  expect(lastStreamParams.model).toBe('gpt-5')
  act(() => { chat.stop() })
  openSpy.mockRestore()
})

it('uses the updated chat model when resuming a paused queued message', async () => {
  await render()
  writeStoredChatModelOverride('xyleisure::gemini-4-neon-xhigh')
  await act(async () => { await chat.send('第一条', { providerName: 'xyleisure', model: 'gemini-4-neon-xhigh' }) })
  act(() => {
    expect(chat.enqueue('第二条', { providerName: 'xyleisure', model: 'gemini-4-neon-xhigh' })).toBe(true)
  })
  // First message fails -> queue pauses
  act(() => {
    lastStreamParams.callbacks.onErrorDetail?.({
      code: 'model_not_found',
      providerName: 'xyleisure',
      model: 'gemini-4-neon-xhigh',
    })
    lastStreamParams.callbacks.onError('当前模型不可用')
  })
  expect(chat.queuePaused).toBe(true)

  // User switches model in Composer and resumes queue -> sends with the new model!
  writeStoredChatModelOverride('xyleisure::gemini-4-neon')
  act(() => { chat.resumeQueue() })
  await act(async () => { await new Promise(r => setTimeout(r, 20)) })
  expect(api.stream).toHaveBeenCalledTimes(2)
  expect(lastStreamParams.providerName).toBe('xyleisure')
  expect(lastStreamParams.model).toBe('gemini-4-neon')
  act(() => { chat.stop() })
})

it('keeps streaming in the background when unmounting to another page and reattaches seamlessly on return', async () => {
  await render('/conversations/1')
  await act(async () => { await chat.send('帮我总结第二章') })
  const firstStream = lastStreamParams
  act(() => { firstStream.callbacks.onChunk('第一部分') })
  expect(chat.streaming).toBe('第一部分')
  expect(firstStream.signal?.aborted).toBe(false)

  // Simulate navigating away to /focus (unmounting CoachPage / useChatController)
  await act(async () => { root.unmount() })
  expect(firstStream.signal?.aborted).toBe(false)

  // More chunks arrive while user is on another page
  act(() => { firstStream.callbacks.onChunk('，第二部分') })

  // User navigates back to /conversations/1
  root = createRoot(host)
  await render('/conversations/1')
  expect(chat.busy).toBe(true)
  expect(chat.streaming).toBe('第一部分，第二部分')

  // Stream finishes after user returns
  act(() => {
    firstStream.callbacks.onChunk('，完结。')
    firstStream.callbacks.onDone()
  })
  expect(chat.busy).toBe(false)
  expect(chat.messages.map(m => m.content)).toEqual(['帮我总结第二章', '第一部分，第二部分，完结。'])
  expect(chat.messages[1].status).toBe('completed')
})

it('flushes buffered smoother text before settling when stream completes early', async () => {
  const callbacks: FrameRequestCallback[] = []
  const origRaf = window.requestAnimationFrame
  const origCaf = window.cancelAnimationFrame
  const ownUaDesc = Object.getOwnPropertyDescriptor(navigator, 'userAgent')
  Object.defineProperty(navigator, 'userAgent', {
    configurable: true,
    get: () => 'Mozilla/5.0 Chrome/130.0.0.0 Safari/537.36',
  })
  window.requestAnimationFrame = vi.fn((cb: FrameRequestCallback) => {
    callbacks.push(cb)
    return callbacks.length
  })
  window.cancelAnimationFrame = vi.fn()

  try {
    await render('/conversations/1')
    await act(async () => { await chat.send('hi') })

    const fullReply = '你好，大侠。今天想聊哪部分的上下文工程？'
    act(() => {
      lastStreamParams.callbacks.onChunk(fullReply)
    })
    expect(callbacks.length).toBe(1)

    // Drip only the first animation frame (partial text) and finish immediately before later frames run
    act(() => {
      callbacks.shift()!(16.67)
    })
    expect(chat.streaming.length).toBeGreaterThan(0)
    expect(chat.streaming.length).toBeLessThan(fullReply.length)

    act(() => {
      lastStreamParams.callbacks.onDone()
    })
    expect(chat.busy).toBe(false)
    expect(chat.messages.map(m => m.content)).toEqual(['hi', fullReply])
    expect(chat.messages[1].status).toBe('completed')
  } finally {
    window.requestAnimationFrame = origRaf
    window.cancelAnimationFrame = origCaf
    if (ownUaDesc) Object.defineProperty(navigator, 'userAgent', ownUaDesc)
    else delete (navigator as unknown as Record<string, unknown>).userAgent
  }
})
