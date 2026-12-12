import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { QuestionSetCard, readQuestionSets } from './QuestionSetCard'

let host: HTMLDivElement
let root: Root

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  sessionStorage.clear()
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})

afterEach(async () => {
  await act(async () => root.unmount())
  vi.unstubAllGlobals()
  host.remove()
  sessionStorage.clear()
})

it('keeps a preview in draft mode and retries only uncommitted V2 answers after remount', async () => {
  vi.stubGlobal('IntersectionObserver', undefined)
  const [block] = readQuestionSets([{
    version: 2, action: 'submit_inline', kind: 'question_set', title: '随堂练习',
    block_id: '11111111-2222-4333-8444-555555555555',
    questions: [
      { id: 7, text: '判断', format: 'boolean' },
      { id: 9, text: '复习', format: 'free_text', binding_kind: 'anki_card', requires_self_rating: true },
      { id: 11, text: '未答', format: 'free_text' },
    ],
  }])
  const onAppend = vi.fn(() => true)
  const show = (id: number) => act(async () => {
    root.render(<QuestionSetCard key={id} block={block} userId={1} conversationId={9} messageId={id} onAppend={onAppend} />)
  })
  const button = (label: string) => Array.from(host.querySelectorAll('button')).find(b => b.textContent?.trim() === label)!
  const calls: { question_id: number; attempt_id: string; self_rating?: number }[][] = []
  const send = vi.fn(async (_url: string, init: RequestInit) => {
    const body = JSON.parse(String(init.body))
    calls.push(body.items)
    if (calls.length === 1) throw new Error('中断')
    const results = body.items.map((item: { question_id: number; attempt_id: string }) => {
      if (item.question_id === 9 && calls.length === 2) return { ...item, status: 'failed', committed: false, feedback_error: '仅此题失败' }
      return { ...item, status: 'submitted', committed: true, feedback_text: `反馈${item.question_id}` }
    })
    return Response.json({ ...body, results, committed_count: 1, pending_rating_count: 0, unanswered_question_ids: [11] })
  })
  vi.stubGlobal('fetch', send)
  await show(0)
  expect(button('提交回答')).toBeUndefined()
  expect(button('填入聊天草稿')).toBeDefined()
  await show(21)
  await act(async () => host.querySelector<HTMLButtonElement>('[role="radio"]')!.click())
  const input = host.querySelector('textarea')!
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(input, '我的答案')
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
  await act(async () => host.querySelectorAll<HTMLButtonElement>('[role="group"] button')[2].click())
  const submit = button('提交回答')
  expect(submit).toBeDefined()
  await act(async () => { submit.click(); submit.click() })
  expect(calls).toHaveLength(1)
  expect(calls[0].map(i => i.question_id)).toEqual([7, 9])
  await show(22)
  await show(21)
  await act(async () => button('提交回答').click())
  expect(calls[1]).toEqual(calls[0])
  expect(host.textContent).toContain('反馈7')
  expect(host.textContent).toContain('仅此题失败')
  await show(22)
  await show(21)
  await act(async () => button('提交回答').click())
  expect(calls[2]).toEqual([calls[0][1]])
  expect(calls[2][0].self_rating).toBe(4)
  expect(host.textContent).toContain('反馈7')
  expect(host.textContent).toContain('反馈9')
  expect(button('提交回答').disabled).toBe(true)
  expect(onAppend).not.toHaveBeenCalled()
  await act(async () => button('补充后发送').click())
  expect(onAppend).toHaveBeenCalledWith(expect.stringContaining('我的答案'), expect.any(String))
})

it('reports only visible prompts and skips a natural interleave without submitting', async () => {
  let visible!: (target: Element) => void
  const observed: Element[] = []
  vi.stubGlobal('IntersectionObserver', class {
    constructor(cb: (entries: { isIntersecting: boolean; target: Element }[]) => void) {
      visible = target => cb([{ isIntersecting: true, target }])
    }
    observe(target: Element) { observed.push(target) }
    unobserve() {}
    disconnect() {}
  })
  const send = vi.fn(async (_url: string, _init: RequestInit) => Response.json({ ok: true }))
  vi.stubGlobal('fetch', send)
  const [block] = readQuestionSets([{
    version: 2, action: 'submit_inline', kind: 'question_set', title: '回想一下', natural_interleave: true,
    block_id: '11111111-2222-4333-8444-555555555555',
    questions: [{ id: 7, text: '点积', format: 'free_text', binding_kind: 'anki_card' }],
  }])
  await act(async () => root.render(<QuestionSetCard block={block} userId={1} conversationId={9} messageId={21} onAppend={() => true} />))
  expect(send).not.toHaveBeenCalled()
  await act(async () => visible(observed[0]))
  expect(send.mock.calls[0][0]).toBe('/api/coach/question-sets/display')
  expect(JSON.parse(String(send.mock.calls[0][1].body))).toEqual({
    conversation_id: 9, message_id: 21, block_id: block.block_id, version: 2, question_id: 7,
  })
  await act(async () => Array.from(host.querySelectorAll('button')).find(b => b.textContent === '跳过，回到主线')!.click())
  expect(send).toHaveBeenCalledTimes(1)
  expect(host.querySelector('textarea')).toBeNull()
})

it('renders AI-authored single_choice, boolean, and free_text questions and appends formatted answers to draft', async () => {
  const raw = [
    {
      version: 1,
      block_id: '11111111-2222-4333-8444-555555555555',
      kind: 'question_set',
      title: '特征值快速测漏',
      action: 'append_to_draft',
      source_refs: [],
      questions: [
        { id: 1, text: '若 Av = 3v，则 3 称为什么？', format: 'single_choice', options: ['特征值', '秩'] },
        { id: 2, text: '实对称矩阵不同特征值的特征向量正交。', format: 'boolean', options: ['正确', '错误'] },
        { id: 3, text: '用一句话解释相似矩阵为什么特征值相同。', format: 'free_text' },
      ],
    },
  ]
  const blocks = readQuestionSets(raw)
  expect(blocks).toHaveLength(1)

  const onAppend = vi.fn<(text: string, sourceId: string) => boolean>(() => true)
  await act(async () => {
    root.render(
      <QuestionSetCard
        block={blocks[0]}
        userId={1}
        conversationId={9}
        messageId={21}
        onAppend={onAppend}
      />,
    )
  })

  // Click option A on Q1
  const optA = [...host.querySelectorAll<HTMLButtonElement>('button[role="radio"]')].find(b => b.textContent?.includes('特征值'))!
  await act(async () => { optA.click() })
  expect(optA.getAttribute('aria-checked')).toBe('true')

  // Click 正确 on Q2
  const optTrue = [...host.querySelectorAll<HTMLButtonElement>('button[role="radio"]')].find(b => b.textContent?.trim() === '正确')!
  await act(async () => { optTrue.click() })

  // Type answer on Q3
  const textarea = host.querySelector<HTMLTextAreaElement>('textarea[aria-label="第 3 题答案"]')!
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')?.set?.call(textarea, '它们共享同一个特征多项式。')
    textarea.dispatchEvent(new Event('input', { bubbles: true }))
    textarea.dispatchEvent(new Event('change', { bubbles: true }))
  })

  // Click 填入聊天草稿
  const fillBtn = [...host.querySelectorAll<HTMLButtonElement>('button')].find(b => b.textContent?.includes('填入聊天草稿'))!
  await act(async () => { fillBtn.click() })

  expect(onAppend).toHaveBeenCalledTimes(1)
  const [draft, sourceId] = onAppend.mock.calls[0]
  expect(sourceId).toBe('9:21:11111111-2222-4333-8444-555555555555')
  expect(draft).toContain('A. 特征值')
  expect(draft).toContain('正确')
  expect(draft).toContain('它们共享同一个特征多项式。')

  // Click 清空 clears all answers
  const clearBtn = [...host.querySelectorAll<HTMLButtonElement>('button')].find(b => b.textContent?.trim() === '清空')!
  await act(async () => { clearBtn.click() })
  expect(optA.getAttribute('aria-checked')).toBe('false')
  expect(textarea.value).toBe('')
})
