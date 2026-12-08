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
  host.remove()
  sessionStorage.clear()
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
