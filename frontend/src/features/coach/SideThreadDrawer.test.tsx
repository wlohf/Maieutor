import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { TooltipProvider } from '../../ui'

const api = vi.hoisted(() => ({
  askSideThread: vi.fn(),
  askSideThreadStream: vi.fn(),
  settleSideThread: vi.fn(),
  returnSideThread: vi.fn(),
  patchSideThread: vi.fn(),
  convertSideThreadToAnki: vi.fn(),
  deleteSideThread: vi.fn(),
}))
vi.mock('../../services/sideThreadsApi', () => api)

import { SideThreadDrawer } from './SideThreadDrawer'
import type { AskSideThreadStreamCallbacks, SideThreadItem } from '../../services/sideThreadsApi'

const baseThread: SideThreadItem = {
  id: 9,
  conversation_id: 2,
  material_id: null,
  term: 'KV Cache',
  source_excerpt: '解码阶段使用 KV Cache 避免重复计算',
  messages: [
    { role: 'user', content: 'KV Cache 存了啥？' },
    { role: 'assistant', content: '缓存历史 token 的 Key 和 Value 矩阵。' },
  ],
  confusion_point: null,
  resolution_summary: null,
  review_prompt: null,
  review_answer: null,
  distill_model: null,
  status: 'open',
  inject_main_context: true,
  anki_card_id: null,
  anki_dismissed: false,
  created_at: '2026-11-25T00:00:00Z',
  updated_at: '2026-11-25T00:00:00Z',
}

let host: HTMLDivElement
let root: Root

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  api.settleSideThread.mockReset().mockResolvedValue({
    ...baseThread,
    status: 'needs_review',
    confusion_point: '不清楚缓存张量',
    resolution_summary: '缓存历史 token 的 K/V 矩阵避免重复计算',
    review_prompt: 'KV Cache 缓存了哪两个矩阵？',
    review_answer: 'Key 和 Value 矩阵',
  })
  api.convertSideThreadToAnki.mockReset().mockResolvedValue({
    created: true,
    card: { id: 88, front: 'KV Cache 缓存了哪两个矩阵？', back: 'Key 和 Value 矩阵', tags: '概念盲点', note: '' },
    thread: { ...baseThread, status: 'needs_review', resolution_summary: '缓存 K/V 矩阵', anki_card_id: 88 },
  })
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
})

afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
})

it('keeps the original parked question and checkpoint, with separate resume and return actions', async () => {
  const active: SideThreadItem = {
    ...baseThread, status: 'parked', messages: [], parked_question: '顺便比较一下 SRAM 与 HBM',
    return_checkpoint: '方差第二步', return_route: '/conversations/2?highlight_msg=6',
  }
  const onReturn = vi.fn()
  api.returnSideThread.mockResolvedValue({ thread: active, return_to_main: { return_route: active.return_route } })
  api.askSideThreadStream.mockReset()
  await act(async () => root.render(
    <TooltipProvider>
      <SideThreadDrawer open active={active} threads={[active]} onUpdated={vi.fn()} onDeleted={vi.fn()}
        onSelect={vi.fn()} onClose={vi.fn()} onReturn={onReturn} />
    </TooltipProvider>,
  ))
  expect(host.textContent).toContain('方差第二步')
  expect(host.textContent).toContain(active.parked_question)
  const click = (text: string) => [...host.querySelectorAll('button')].find(b => b.textContent === text)!.click()
  await act(async () => click('返回主线'))
  expect(onReturn).toHaveBeenCalledWith(active.return_route)
  expect(api.askSideThreadStream).not.toHaveBeenCalled()
  await act(async () => click('现在深入'))
  expect(api.askSideThreadStream).toHaveBeenCalledWith(9, { question: active.parked_question, prefer_fast: true, deepen: true }, expect.anything())
})

it('settles side thread into summary and converts to an Anki card on click', async () => {
  let current = baseThread
  const onUpdated = vi.fn((next: SideThreadItem) => { current = next })
  const render = async () => {
    await act(async () => {
      root.render(
        <TooltipProvider>
          <SideThreadDrawer
            open
            active={current}
            threads={[current]}
            onSelect={vi.fn()}
            onUpdated={onUpdated}
            onDeleted={vi.fn()}
            onClose={vi.fn()}
          />
        </TooltipProvider>,
      )
    })
  }

  await render()
  expect(host.textContent).toContain('KV Cache')
  expect(host.textContent).toContain('懂了，整理沉淀')
  expect(host.textContent).toContain('加入复习盲点')
  const reviewBtn = [...host.querySelectorAll<HTMLButtonElement>('button')]
    .find(b => b.textContent?.includes('加入复习盲点'))!
  await act(async () => { reviewBtn.click(); await new Promise(r => setTimeout(r, 20)) })
  expect(api.settleSideThread).toHaveBeenCalledWith(9, { status: 'needs_review', inject_main_context: true })

  await render()
  expect(host.textContent).toContain('已沉淀摘要')
  expect(host.textContent).toContain('参考答案与原因：')
  expect(host.textContent).toContain('Key 和 Value 矩阵')
  expect(host.textContent).not.toContain('懂了，整理沉淀')
  expect(host.textContent).not.toContain('加入复习盲点')
  const ankiBtn = [...host.querySelectorAll<HTMLButtonElement>('button')]
    .find(b => b.textContent?.includes('一键制成记忆卡'))!
  await act(async () => { ankiBtn.click(); await new Promise(r => setTimeout(r, 20)) })
  expect(api.convertSideThreadToAnki).toHaveBeenCalledWith(9)
})

it('shows optimistic question, waiting state, streaming reply, stop control, and re-shows settle buttons', async () => {
  let current: SideThreadItem = {
    ...baseThread,
    status: 'resolved',
    resolution_summary: '已理清 KV Cache 的核心作用',
  }
  const onUpdated = vi.fn((next: SideThreadItem) => { current = next })
  let capturedCallbacks!: AskSideThreadStreamCallbacks
  api.askSideThreadStream.mockReset().mockImplementation(async (_id: number, _body: unknown, cbs: AskSideThreadStreamCallbacks) => {
    capturedCallbacks = cbs
  })

  const render = async () => {
    await act(async () => {
      root.render(
        <TooltipProvider>
          <SideThreadDrawer
            open
            active={current}
            threads={[current]}
            onSelect={vi.fn()}
            onUpdated={onUpdated}
            onDeleted={vi.fn()}
            onClose={vi.fn()}
          />
        </TooltipProvider>,
      )
    })
  }

  await render()
  expect(host.textContent).not.toContain('懂了，整理沉淀')

  const textarea = host.querySelector<HTMLTextAreaElement>('textarea')!
  expect(textarea).toBeTruthy()
  const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!
  await act(async () => {
    setter.call(textarea, '那 GQA 怎么省显存？')
    textarea.dispatchEvent(new Event('input', { bubbles: true }))
  })
  await act(async () => {
    textarea.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }))
  })

  expect(api.askSideThreadStream).toHaveBeenCalledWith(
    9,
    { question: '那 GQA 怎么省显存？', prefer_fast: true },
    expect.objectContaining({ onChunk: expect.any(Function), onThread: expect.any(Function), onDone: expect.any(Function) }),
  )
  // Optimistic user question & waiting status appear immediately before first token
  expect(host.textContent).toContain('那 GQA 怎么省显存？')
  expect(host.textContent).toContain('正在思考并生成回答…')
  expect(host.querySelector('button[aria-label="停止生成"]')).not.toBeNull()

  // Stream chunks arrive
  await act(async () => {
    capturedCallbacks.onChunk('多个 Query 头共享同一组 Key/Value 头。')
  })
  expect(host.textContent).toContain('多个 Query 头共享同一组 Key/Value 头。')
  expect(host.textContent).not.toContain('正在思考并生成回答…')

  await act(async () => {
    capturedCallbacks.onThread({
      ...current,
      status: 'open',
      messages: [
        ...current.messages,
        { role: 'user', content: '那 GQA 怎么省显存？' },
        { role: 'assistant', content: '多个 Query 头共享同一组 Key/Value 头。' },
      ],
    })
    capturedCallbacks.onDone()
  })

  await render()
  expect(host.textContent).toContain('懂了，整理沉淀')
  expect(host.textContent).toContain('加入复习盲点')
})

it('uses an auto-growing textarea up to 3 lines and respects Enter / Shift+Enter / IME', async () => {
  api.askSideThreadStream.mockReset()

  await act(async () => {
    root.render(
      <TooltipProvider>
        <SideThreadDrawer
          open
          active={baseThread}
          threads={[baseThread]}
          onSelect={vi.fn()}
          onUpdated={vi.fn()}
          onDeleted={vi.fn()}
          onClose={vi.fn()}
        />
      </TooltipProvider>,
    )
  })

  const textarea = host.querySelector<HTMLTextAreaElement>('textarea')!
  expect(textarea).toBeTruthy()
  expect(textarea.getAttribute('rows')).toBe('1')
  expect(host.querySelector('form input[type="text"]')).toBeNull()

  const valueSetter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!
  Object.defineProperty(textarea, 'scrollHeight', { configurable: true, get: () => 140 })

  await act(async () => {
    valueSetter.call(textarea, '第一行\n第二行\n第三行\n第四行')
    textarea.dispatchEvent(new Event('input', { bubbles: true }))
  })
  expect(textarea.style.overflowY).toBe('auto')
  expect(parseFloat(textarea.style.height)).toBeGreaterThan(0)
  expect(parseFloat(textarea.style.height)).toBeLessThan(140)

  // Shift+Enter does not submit
  await act(async () => {
    textarea.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', shiftKey: true, bubbles: true, cancelable: true }))
  })
  expect(api.askSideThreadStream).not.toHaveBeenCalled()

  // IME composing Enter does not submit
  await act(async () => {
    textarea.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', isComposing: true, bubbles: true, cancelable: true }))
  })
  expect(api.askSideThreadStream).not.toHaveBeenCalled()
})
