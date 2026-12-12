import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { TooltipProvider } from '../../ui'
import { ReviewPage } from './ReviewPage'
import type { ReviewTaskItem } from '../../services/reviewApi'

const api = vi.hoisted(() => ({
  listReviewTasks: vi.fn(),
  beginReviewTask: vi.fn(),
  completeReviewTask: vi.fn(),
  getReviewContent: vi.fn(),
  submitReviewAnswers: vi.fn(),
  deleteReviewTask: vi.fn(),
  skipReviewTask: vi.fn(),
  listWrongQuestions: vi.fn(),
  retractWrongQuestion: vi.fn(),
}))

vi.mock('../../services/reviewApi', () => api)
vi.mock('../../services/wrongQuestionApi', () => api)
vi.mock('../../app/shell/shellStore', () => ({ usePageChrome: vi.fn() }))

let host: HTMLDivElement
let root: Root
let client: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  vi.clearAllMocks()
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})

afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  client.clear()
})

async function flush() {
  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, 15))
  })
}

function clickButton(label: string) {
  const btn = Array.from(host.querySelectorAll('button')).find(b => (b.textContent ?? '').includes(label))
  if (!btn) throw new Error(`Button not found: ${label}`)
  btn.click()
}

describe('Phase 4 T4.1 ConceptLineageBar + two-step variant review + honest mastery', () => {
  it('renders lineage bar with clickable explanation, variant prompt, hint toggle, and honest status', async () => {
    const dueTask: ReviewTaskItem = {
      task_id: 11,
      item_id: 101,
      item_type: 'question',
      content: '连续给两张订单加备注，为什么第二张里还有第一张的备注？',
      chapter_title: '第2章 可变默认参数',
      status: 'pending',
      scheduled_date: '2026-12-08T10:00:00Z',
      mastery_status: 'not_mastered',
      honest_status: 'pending_independent_retest',
      honest_status_label: '待 48h 独立复测',
      wrong_count: 1,
      review_count: 0,
    }
    api.listReviewTasks.mockResolvedValue([dueTask])
    api.listWrongQuestions.mockResolvedValue([
      {
        id: 101,
        question_id: 501,
        content: dueTask.content,
        answer: '默认列表在函数定义时只创建一次',
        explanation: '应改为 None 默认值',
        chapter_title: dueTask.chapter_title,
        mastery_status: 'not_mastered',
        wrong_count: 1,
        review_count: 0,
      },
    ])
    api.getReviewContent.mockResolvedValue({
      item_type: 'question',
      concept_lineage: {
        current: { id: 2, name: '可变默认参数', description: 'def 执行时仅求值一次' },
        prerequisites: [{ id: 1, name: '对象引用共享', relation_hint: '理解引用共享才能看懂默认列表串数据' }],
        related_or_next: [{ id: 3, name: '闭包晚绑定', relation_hint: '与默认参数定义时绑定刚好相反' }],
        lineage_prompt: '先用一句话说清「可变默认参数」和「闭包晚绑定」的区别。',
      },
      lineage_step: {
        prompt: '先用一句话说清「可变默认参数」和「闭包晚绑定」的区别。',
        current_concept: '可变默认参数',
      },
      variant_question: {
        id: 1,
        type: 'short_answer',
        is_variant: true,
        question: '【新场景】批处理队列函数默认参数 batch=[] 为什么让下一批任务继承了上一批数据？',
        hint: '想想 batch=[] 在函数定义还是调用时创建。',
        reference_answer: 'def 定义时只创建了一次列表对象。',
        explanation: '应改为 batch=None。',
      },
      summary: [],
      questions: [],
    })
    api.completeReviewTask.mockResolvedValue({
      ...dueTask,
      mastery_status: 'partial',
      mastery_status_after: 'partial',
      honest_status: 'assisted',
      honest_status_label: '辅助练习',
      next_review_at: '2026-12-11T10:00:00Z',
    })

    await act(async () => {
      root.render(
        <MemoryRouter initialEntries={['/review?start=1']}>
          <QueryClientProvider client={client}>
            <TooltipProvider>
              <ReviewPage />
            </TooltipProvider>
          </QueryClientProvider>
        </MemoryRouter>,
      )
    })
    await flush()
    await flush()

    // Auto-started via ?start=1 and displays lineage bar + variant question (NOT original wording)
    expect(host.textContent).toContain('对象引用共享')
    expect(host.textContent).toContain('可变默认参数')
    expect(host.textContent).toContain('闭包晚绑定')
    expect(host.textContent).toContain('批处理队列函数默认参数 batch=[]')
    expect(host.textContent).not.toContain('掌握度 ')

    // Clicking upstream concept expands 1-sentence relation hint
    await act(async () => { clickButton('对象引用共享') })
    expect(host.textContent).toContain('理解引用共享才能看懂默认列表串数据')

    // Click hint button -> reveals hint & flags used_hint=true
    await act(async () => { clickButton('我卡住了，给我一点提示') })
    expect(host.textContent).toContain('想想 batch=[] 在函数定义还是调用时创建')

    // A hint and high self-rating cannot establish a correct answer.
    await act(async () => { clickButton('显示答案') })
    await act(async () => { clickButton('很轻松') })
    await flush()

    expect(api.completeReviewTask).toHaveBeenCalledWith(
      11,
      5,
      null,
      '',
      expect.objectContaining({ used_hint: true, answer_revealed_before_attempt: true }),
    )
    expect(host.textContent).toContain('辅助练习')
    expect(host.textContent).not.toMatch(/提示后答对|已独立掌握/)
  })
})
