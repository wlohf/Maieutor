import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { useLocaleStore } from '../../i18n'
import { listenForHandoffWakeups, type AutoDailyHandoffResponse } from '../../services/learningHandoffApi'
import { TooltipProvider } from '../../ui'
import { LearningHandoff } from './LearningHandoff'

vi.mock('../../stores/authStore', () => ({
  useAuthStore: (select: (state: { user: { id: number } }) => unknown) => select({ user: { id: 7 } }),
}))

const queryKey = ['auto-daily-handoff', 7]
const endpoint = '/api/learning/handoffs/next-step'
const request = vi.fn<typeof fetch>()
const original = {
  status: 'ready', is_today: true, generated_by: 'heuristic', study_date: '2026-12-12',
  scope_key: 'conversation:42', version: 0, next_step_overridden: false,
  goal_id: null, goal_title: null, continue_route: '/conversations/42',
  handoff: {
    stage: '索引', teaching_round: null, next_lesson: '执行计划', next_step: '先看教材',
    completed: [], pending_verification: [], evidence_refs: [{ kind: 'session', id: 42 }],
  },
} satisfies AutoDailyHandoffResponse
const saved = {
  ...original, version: 1, next_step_overridden: true,
  handoff: { ...original.handoff, next_step: '下次先做项目' },
}

let root: Root
let host: HTMLDivElement
let qc: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.stubGlobal('fetch', request.mockReset())
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})

afterEach(async () => {
  await act(async () => root.unmount())
  qc.clear()
  host.remove()
  vi.unstubAllGlobals()
  useLocaleStore.getState().setLocale('zh-CN')
})

async function renderCard(data: AutoDailyHandoffResponse = original) {
  qc.setQueryData(queryKey, data)
  await act(async () => {
    root.render(
      <MemoryRouter>
        <QueryClientProvider client={qc}>
          <TooltipProvider><LearningHandoff /></TooltipProvider>
        </QueryClientProvider>
      </MemoryRouter>,
    )
  })
}

const button = (name: string) => [...host.querySelectorAll('button')]
  .find(btn => btn.textContent === name || btn.getAttribute('aria-label') === name)!
const editor = () => host.querySelector('textarea')!

async function click(name: string) {
  await act(async () => button(name).click())
}

async function type(text: string) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(editor(), text)
    editor().dispatchEvent(new Event('input', { bubbles: true }))
  })
}

async function key(key: string, isComposing = false) {
  await act(async () => {
    editor().dispatchEvent(new KeyboardEvent('keydown', { key, isComposing, bubbles: true, cancelable: true }))
  })
}

it('edits only on demand, keeps IME and Escape local, and cancels without a write', async () => {
  useLocaleStore.getState().setLocale('en-US')
  await renderCard()
  expect(editor()).toBeNull()
  await click('Edit next step')
  expect(editor().getAttribute('aria-label')).toBe('Next step')
  expect(document.activeElement).toBe(editor())
  expect(editor().value).toBe(original.handoff.next_step)
  expect(button('Refresh handoff summary').disabled).toBe(true)
  expect(button('View details').disabled).toBe(true)
  expect(document.querySelector('[role="dialog"]')).toBeNull()
  await type('  ')
  expect(button('Save').disabled).toBe(true)
  await type('先做项目')
  await key('Enter', true)
  await key('Escape')
  expect(document.activeElement).toBe(button('Edit next step'))
  expect(host.textContent).toContain(original.handoff.next_step)
  expect(request).not.toHaveBeenCalled()
})

it('saves and restores a goal-free next step using the returned version and refreshes recommendations', async () => {
  const keys = [['coach', 'focus', 7], ['today', 'primary-action', 7], ['agent', 'brief', false]]
  keys.forEach(key => qc.setQueryData(key, 'old'))
  await renderCard()
  request.mockResolvedValueOnce(Response.json(saved))
  await click('改一句')
  await type('  下次先做项目  ')
  await key('Enter')
  expect(request).toHaveBeenCalledWith(endpoint, expect.objectContaining({ method: 'POST' }))
  const base = { scope_key: original.scope_key, study_date: original.study_date }
  expect(JSON.parse(String(request.mock.calls[0][1]?.body))).toEqual({ ...base, expected_version: 0, next_step: '下次先做项目' })
  expect(host.textContent).toContain('下次先做项目')
  expect(editor()).toBeNull()
  keys.forEach(key => expect(qc.getQueryState(key)?.isInvalidated).toBe(true))

  request.mockResolvedValueOnce(Response.json({ ...original, version: 2 }))
  await click('恢复自动')
  expect(JSON.parse(String(request.mock.calls[1][1]?.body))).toEqual({ ...base, expected_version: 1, next_step: null })
  expect(host.textContent).toContain(original.handoff.next_step)
  expect(button('恢复自动')).toBeUndefined()
})

it('rereads on 409, shows the current step alongside the untouched draft and waits for an explicit retry', async () => {
  const goal = { ...original, scope_key: 'goal:9', goal_id: 9, goal_title: '数据库', version: 3 }
  const other = { ...goal, version: 4, handoff: { ...goal.handoff, next_step: '先试一道题' } }
  await renderCard(goal)
  request.mockResolvedValueOnce(Response.json({ detail: 'conflict' }, { status: 409 }))
    .mockResolvedValueOnce(Response.json(other))
  await click('改一句')
  await type('先调试代码')
  await click('保存')
  expect(request).toHaveBeenCalledTimes(2)
  expect(request.mock.calls[1][0]).toBe('/api/learning/handoffs/auto')
  expect(host.querySelector('[role="alert"]')?.textContent).toContain('输入已保留')
  expect(host.textContent).toContain('先试一道题')
  expect(editor().value).toBe('先调试代码')
  expect(qc.getQueryData(queryKey)).toEqual(other)
  request.mockResolvedValueOnce(Response.json({ ...other, version: 5, next_step_overridden: true,
    handoff: { ...other.handoff, next_step: '先调试代码' } }))
  await click('保存')
  expect(JSON.parse(String(request.mock.calls[2][1]?.body))).toEqual({
    scope_key: goal.scope_key, study_date: goal.study_date, expected_version: 4, next_step: '先调试代码',
  })
  expect(editor()).toBeNull()
})

it.each([{ scope_key: 'conversation:88' }, { study_date: '2026-12-13' }])('does not apply a draft to a different handoff: %o', async change => {
  await renderCard()
  await click('改一句')
  await type('我的草稿')
  await act(async () => {
    qc.setQueryData(queryKey, { ...saved, ...change })
    await new Promise(resolve => setTimeout(resolve, 0))
  })
  expect(editor().value).toBe('我的草稿')
  expect(button('保存').disabled).toBe(true)
  await key('Enter')
  await click('取消')
  expect(host.textContent).toContain(saved.handoff.next_step)
  expect(request).not.toHaveBeenCalled()
})

it('keeps input and cached data when the conflict reread fails', async () => {
  await renderCard()
  request.mockResolvedValueOnce(Response.json({}, { status: 409 }))
    .mockResolvedValueOnce(Response.json({}, { status: 503 }))
  await click('改一句')
  await type('先做项目')
  await click('保存')
  expect(host.querySelector('[role="alert"]')?.textContent).toContain('交接卡已更新')
  expect(editor().value).toBe('先做项目')
  expect(qc.getQueryData(queryKey)).toEqual(original)
})

it('ignores an automatic read that finishes after a successful correction', async () => {
  await renderCard()
  await click('改一句')
  await type(saved.handoff.next_step)
  let finishRead!: (response: Response) => void
  request.mockReturnValueOnce(new Promise<Response>(resolve => { finishRead = resolve }))
    .mockResolvedValueOnce(Response.json(saved))
  const pending = qc.refetchQueries({ queryKey })
  await click('保存')
  await act(async () => {
    finishRead(Response.json(original))
    await pending
  })
  expect(qc.getQueryData(queryKey)).toEqual(saved)
  expect(host.textContent).toContain(saved.handoff.next_step)
})

it('shows a pending verbal instruction and lets the learner cancel before it takes effect', async () => {
  const echo = '明天（2026-12-13）先接「索引项目」（范围：数据库），可撤销'
  await renderCard({ ...original, directive_echo: echo, user_directives: [{ directive_id: 'p', status: 'pending' }] })
  expect(host.querySelector('[role="status"]')?.textContent).toBe(echo)
  expect(host.textContent).toContain(original.handoff.next_step)
  request.mockResolvedValueOnce(Response.json({ ...original, version: 1, directive_echo: '已撤销自定义安排，恢复自动建议' }))
  await click('恢复自动')
  expect(host.textContent).toContain('已撤销')
  expect(host.textContent).not.toContain(echo)
  expect(button('恢复自动')).toBeUndefined()
})

it('preserves an ambiguous draft and displays only one copy of the grounded closure', async () => {
  const progress = '本轮你提交了章节练习的答案。'
  const hook = '下次先花约 60 秒试试：找出一个条件。'
  await renderCard({ ...original, natural_closure: { progress_sentence: progress, next_step_hook: hook },
    handoff: { ...original.handoff, completed: [progress] } })
  expect(host.textContent!.split(progress)).toHaveLength(2)
  expect(host.textContent).toContain(hook)
  request.mockResolvedValueOnce(Response.json({ ...original, needs_clarification: true, directive_echo: '请说明具体任务。' }))
  await click('改一句')
  await type('下次先做那个')
  await click('保存')
  expect(host.querySelector('[role="alert"]')?.textContent).toBe('请说明具体任务。')
  expect(editor().value).toBe('下次先做那个')
})

it('coalesces resume, online and returning to a visible page and detaches on logout', async () => {
  const clock = vi.spyOn(performance, 'now').mockReturnValue(1000)
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
  request.mockImplementation(async () => Response.json({ signalled: true }))
  const stop = listenForHandoffWakeups()
  try {
    document.dispatchEvent(new Event('visibilitychange'))
    expect(request).not.toHaveBeenCalled()
    window.dispatchEvent(new Event('mnemox:resume'))
    window.dispatchEvent(new Event('online'))
    visibility.mockReturnValue('visible')
    document.dispatchEvent(new Event('visibilitychange'))
    expect(request).toHaveBeenCalledTimes(1)
    expect(request).toHaveBeenCalledWith('/api/learning/handoffs/wakeup?reason=resume', expect.objectContaining({ method: 'POST' }))
    await new Promise(resolve => setTimeout(resolve, 0))
    clock.mockReturnValue(2000)
    document.dispatchEvent(new Event('visibilitychange'))
    expect(request).toHaveBeenCalledTimes(2)
    await new Promise(resolve => setTimeout(resolve, 0))
    clock.mockReturnValue(3000)
    stop()
    window.dispatchEvent(new Event('online'))
    expect(request).toHaveBeenCalledTimes(2)
  } finally {
    stop()
    visibility.mockRestore()
    clock.mockRestore()
  }
})
