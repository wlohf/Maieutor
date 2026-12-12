import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { TooltipProvider } from '../../ui'
import { qk } from '../../app/queryClient'
import * as apiClient from '../../services/apiClient'
import { ReviewPage } from './ReviewPage'
import { StudySession } from '../cards/StudySession'
import { WrongQuestionsPage } from '../wrong/WrongQuestionsPage'
import type { ReviewTaskItem } from '../../services/reviewApi'
import type { WrongQuestionItem } from '../../services/wrongQuestionApi'
import type { StudyCard } from '../cards/cardModel'
import { nextReviewLabel } from './reviewFeedback'

const api = vi.hoisted(() => ({
  listReviewTasks: vi.fn(), getDueReviewCount: vi.fn(), beginReviewTask: vi.fn(), completeReviewTask: vi.fn(),
  getReviewContent: vi.fn(), submitReviewAnswers: vi.fn(), deleteReviewTask: vi.fn(), skipReviewTask: vi.fn(),
  listWrongQuestions: vi.fn(), beginWrongQuestionReview: vi.fn(), reviewWrongQuestion: vi.fn(),
  autoTagUnclassifiedWrongQuestions: vi.fn(),
  updateWrongQuestion: vi.fn(), createWrongQuestion: vi.fn(), deleteWrongQuestion: vi.fn(),
}))
vi.mock('../../services/reviewApi', () => api)
vi.mock('../../services/wrongQuestionApi', () => api)
vi.mock('../../app/shell/shellStore', () => ({ usePageChrome: vi.fn() }))
vi.mock('../../services/ankiApi', () => ({ beginAnkiReview: vi.fn(), reviewAnkiCard: vi.fn(), createAnkiCard: vi.fn() }))
let host: HTMLDivElement
let root: Root
let client: QueryClient
const task = (id: number, date: string, type = 'question'): ReviewTaskItem => ({
  task_id: id, item_id: id, item_type: type, content: `任务${id}`, chapter_title: `章节${id}`,
  status: 'pending', scheduled_date: date, mastery_status: 'partial', wrong_count: 1, review_count: 0,
})
const wrong: WrongQuestionItem = { id: 1, question_id: 1, content: '错题一', answer: '答案', chapter_title: '章节', mastery_status: 'partial', wrong_count: 1, review_count: 0 }
beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  vi.resetAllMocks()
  api.listWrongQuestions.mockResolvedValue([wrong])
  api.autoTagUnclassifiedWrongQuestions.mockResolvedValue(null)
  api.listReviewTasks.mockResolvedValue([])
  vi.spyOn(apiClient, 'scopedApiFetch').mockReturnValue(vi.fn().mockResolvedValue([]))
  host = document.createElement('div'); document.body.append(host); root = createRoot(host)
  client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
})
afterEach(() => { act(() => root.unmount()); host.remove(); client.clear(); vi.restoreAllMocks(); vi.unstubAllGlobals() })
function Location() {
  const location = useLocation()
  return <span data-location={location.pathname + location.search} />
}
async function render(node: React.ReactNode, url = '/') {
  await act(async () => root.render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[url]}><Location /><TooltipProvider>{node}</TooltipProvider></MemoryRouter></QueryClientProvider>))
  await vi.waitFor(async () => { await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) }) })
}
async function click(text: string) {
  const button = [...host.querySelectorAll('button')].find(b => b.textContent?.includes(text))
  expect(button, text).toBeTruthy()
  await act(async () => button!.click())
}
function key(target: EventTarget, value: string, init: KeyboardEventInit = {}) {
  act(() => target.dispatchEvent(new KeyboardEvent('keydown', { key: value, bubbles: true, cancelable: true, ...init })))
}
async function ready(text: string) { await vi.waitFor(() => expect(host.textContent).toContain(text)) }
function answer(value: string) {
  const textarea = host.querySelector<HTMLTextAreaElement>('textarea[aria-label="我的回答"]')!
  act(() => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(textarea, value)
    textarea.dispatchEvent(new Event('input', { bubbles: true }))
  })
}

it('opens just the requested due task, preserves the coach attempt and stops after one answer', async () => {
  const target = { ...task(42, '2020-01-01'), item_id: 1, next_review_at: '2099-01-01' }
  api.listReviewTasks.mockResolvedValue([{ ...task(1, '2020-01-01'), item_id: 42 }, target])
  api.completeReviewTask.mockResolvedValue(target)
  await render(<ReviewPage />, '/review?start=1&task_id=42&coach_attempt=attempt42')
  await ready('1 / 1')
  expect(host.querySelector('[data-location]')?.getAttribute('data-location')).toBe('/review?coach_attempt=attempt42')
  expect(host.textContent).toContain('任务42')
  expect(api.getReviewContent).toHaveBeenCalledWith(42)
  await click('显示答案')
  expect(api.completeReviewTask).not.toHaveBeenCalled()
  await click('想起来了')
  expect(api.completeReviewTask).toHaveBeenCalledWith(42, 4, 'attempt42', '', expect.objectContaining({ answer_revealed_before_attempt: true }))
  await click('继续')
  await ready('这一轮复习做完了')
  await click('返回复习列表')
  await ready('开始复习 2 项')
  expect(api.beginReviewTask).toHaveBeenCalledTimes(1)
})

it('starts a single chapter directly, without submitting its questions', async () => {
  api.listReviewTasks.mockResolvedValue([task(1, '2020-01-01'), task(2, '2020-01-02', 'chapter')])
  api.getReviewContent.mockResolvedValue({ summary: ['指定章节要点'], questions: [] })
  await render(<ReviewPage />, '/review?start=1&task_id=2')
  await ready('指定章节要点')
  expect(host.textContent).toContain('1 / 1')
  expect(api.submitReviewAnswers).not.toHaveBeenCalled()
})

it('finds a later due task even when missing sources shortened the first server page', async () => {
  api.listReviewTasks.mockResolvedValue([task(1, '2020-01-01')])
  const fetch = vi.fn().mockResolvedValue([task(51, '2020-01-02')])
  vi.spyOn(apiClient, 'scopedApiFetch').mockReturnValue(fetch)
  await render(<ReviewPage />, '/review?start=1&task_id=51')
  await ready('1 / 1')
  expect(host.textContent).toContain('任务51')
  expect(fetch).toHaveBeenCalledWith('/api/review/tasks?scope=due&task_id=51', expect.anything())
})

it('never starts from the cached due list after a failed permission check', async () => {
  client.setQueryData(qk.reviewTasks('due', 'all'), [task(1, '2020-01-01')])
  api.listReviewTasks.mockRejectedValue(new Error('Forbidden'))
  await render(<ReviewPage />, '/review?start=1&task_id=1')
  await ready('复习任务没能加载')
  expect(host.textContent).not.toContain('任务1')
  expect(api.beginReviewTask).not.toHaveBeenCalled()
  api.listReviewTasks.mockResolvedValue([task(1, '2020-01-01')])
  await click('重试')
  await ready('开始复习 1 项')
  expect(api.beginReviewTask).not.toHaveBeenCalled()
})

it('rechecks a fresh Today cache and consumes a skipped target without redirecting or attributing another review', async () => {
  const skipped = task(2, '2020-01-02')
  const due = task(1, '2020-01-01')
  const key = qk.reviewTasks('due', 'all')
  client.setQueryDefaults(key, { staleTime: 60_000 })
  client.setQueryData(key, [skipped])
  api.listReviewTasks.mockResolvedValue([due])
  await render(<ReviewPage />, '/review?start=1&task_id=2&coach_attempt=old&coach_nudge=old&from=today')
  await ready('暂时无法开始这条建议')
  expect(api.listReviewTasks).toHaveBeenCalledTimes(1)
  expect(host.querySelector('[data-location]')?.getAttribute('data-location')).toBe('/review?from=today')
  await act(async () => { client.setQueryData(key, [due, skipped]); await new Promise(resolve => setTimeout(resolve, 0)) })
  expect(api.beginReviewTask).not.toHaveBeenCalled()
  await click('开始复习 2 项')
  await click('显示答案')
  await click('想起来了')
  expect(api.completeReviewTask).toHaveBeenCalledWith(1, 4, null, '', expect.anything())
})

it.each(['', '1e0', '1&task_id=2', '2', '3', '4', '999'])('does not substitute another task for an unavailable target %s', async id => {
  api.listReviewTasks.mockResolvedValue([
    task(1, '2020-01-01'), { ...task(2, '2020-01-01'), status: 'skipped' },
    task(3, '2099-01-01'), { ...task(4, '2020-01-01', 'chapter'), content: '' },
  ])
  await render(<ReviewPage />, `/review?start=1&task_id=${id}`)
  await ready('暂时无法开始这条建议')
  expect(api.beginReviewTask).not.toHaveBeenCalled()
  await click('回到今天')
  expect(host.querySelector('[data-location]')?.getAttribute('data-location')).toBe('/today')
})

it('retains legacy full-queue review links', async () => {
  api.listReviewTasks.mockResolvedValue([task(1, '2020-01-01'), task(2, '2020-01-02')])
  await render(<ReviewPage />, '/review?start=1')
  await ready('1 / 2')
  expect(host.querySelector('[data-location]')?.getAttribute('data-location')).toBe('/review')
})

it('keeps legacy markers separate from verification during quick recall, feedback and settlement', async () => {
  const due = { ...task(1, '2026-12-01'), mastery_status: 'mastered', honest_status_label: '已独立掌握' }
  api.listReviewTasks.mockResolvedValue([due, task(2, '2026-12-02')])
  api.completeReviewTask.mockResolvedValue({
    ...due, honest_status: 'self_rated', mastery_status_before: 'partial', mastery_status_after: 'mastered',
  })
  await render(<ReviewPage />)
  await ready('开始复习 2 项')
  expect(host.textContent).toContain('历史标记')
  expect(host.textContent).not.toMatch(/已独立掌握|提示后答对/)
  await act(async () => host.querySelector<HTMLButtonElement>('li button')!.click())
  answer('  ')
  key(window, ' ')
  await click('想起来了')
  expect(api.completeReviewTask).toHaveBeenCalledWith(1, 4, null, '', expect.objectContaining({
    used_hint: false, answer_revealed_before_attempt: true,
  }))
  expect(host.querySelector('[role="status"]')?.textContent).toContain('仅自评')
  expect(host.textContent).not.toContain('已独立掌握')
  await click('继续')
  expect(host.textContent).toContain('仅自评')
  expect(host.textContent).not.toMatch(/已独立掌握|提示后答对|答对了|明天再来/)
})

it('sends a written answer without help and respects the server verdict rather than the rating', async () => {
  const due = task(1, '2026-12-01')
  api.listReviewTasks.mockResolvedValue([due])
  api.completeReviewTask.mockResolvedValue({ ...due, honest_status: 'unverified', honest_status_label: '已独立掌握' })
  await render(<ReviewPage />)
  await ready('开始复习 1 项')
  await click('开始复习')
  answer('我的解释')
  await click('显示答案')
  await click('很轻松')
  expect(api.completeReviewTask).toHaveBeenCalledWith(1, 5, null, '我的解释', expect.objectContaining({
    used_hint: false, answer_revealed_before_attempt: false,
  }))
  expect(host.querySelector('[role="status"]')?.textContent).toContain('待核验')
  expect(host.textContent).not.toMatch(/已独立掌握|提示后答对/)
})

it('uses due API boundaries unchanged and starts the complete selected all-time list', async () => {
  // Backend due-count/tasks use pending scheduled_date <= now, not next_review_at or local midnight.
  const now = new Date('2026-11-29T12:00:00Z').getTime()
  vi.spyOn(Date, 'now').mockReturnValue(now)
  const all = [-1, 0, 1, 86_400_000].map((offset, i) => ({
    ...task(i + 1, new Date(now + offset).toISOString()),
    next_review_at: '2026-11-30T00:00:00Z',
  }))
  api.listReviewTasks.mockImplementation(async (scope: string) => scope === 'due' ? all.slice(0, 2) : all)
  await render(<ReviewPage />)
  await ready('开始复习 2 项')
  expect(api.listReviewTasks).toHaveBeenCalledWith('due', 'all')
  expect(host.textContent).not.toContain('任务3')
  await click('全部时间')
  await ready('开始复习 4 项')
  await click('开始复习 4 项')
  expect(host.textContent).toContain('1 / 4')
})

it('includes the actual chapter score, quality zero, feedback and schedule in the completion summary', async () => {
  api.listReviewTasks.mockResolvedValue([task(2, '2026-11-28T12:00:00Z', 'chapter')])
  api.getReviewContent.mockResolvedValue({ summary: ['要点'], questions: [{ id: 1, type: 'choice', question: '选择', options: ['A. 选项'] }] })
  api.submitReviewAnswers.mockResolvedValue({ score: 0, quality: 0, feedback: '需要重新理解概念', next_review_date: '2026-12-01T12:00:00Z' })
  await render(<ReviewPage />)
  await ready('开始复习 1 项')
  await click('开始复习 1 项')
  await ready('开始答题')
  await click('开始答题')
  await click('A. 选项')
  await click('提交答案')
  await ready('需要重新理解概念')
  await click('继续')
  expect(host.textContent).toContain('这一轮复习做完了')
  const summary = host.querySelector('[data-feedback="change"]')!
  expect(summary.textContent).toContain('任务2 · 0/5 · 0分')
  expect(summary.textContent).toContain('需要重新理解概念')
  expect(summary.textContent).toContain(nextReviewLabel('2026-12-01T12:00:00Z'))
})

it('protects ReviewPage grading from Ctrl+number and menus, but allows an unmodified grade', async () => {
  api.listReviewTasks.mockResolvedValue([task(1, '2026-11-28T12:00:00Z')])
  api.completeReviewTask.mockResolvedValue(task(1, '2026-12-01T12:00:00Z'))
  await render(<ReviewPage />)
  await ready('开始复习 1 项')
  await click('开始复习 1 项')
  await click('显示答案')
  key(window, '3', { ctrlKey: true })
  const menu = document.createElement('div'); menu.role = 'menu'; host.append(menu)
  key(window, '3')
  expect(api.completeReviewTask).not.toHaveBeenCalled()
  menu.remove()
  key(window, '3')
  key(window, '3')
  expect(api.completeReviewTask).toHaveBeenCalledOnce()
  await ready('记下了')
})

it('keeps progressive card keyboard behavior and guards rapid repeated grades', async () => {
  let resolve!: () => void
  const onReview = vi.fn(() => new Promise<void>(done => { resolve = done }))
  await render(<StudySession queue={[{ id: 1, front: '正面', back: '背面' } as StudyCard]} onExit={vi.fn()} onReview={onReview} />)
  const card = host.querySelector('article')!
  expect(card.getAttribute('role')).toBeNull()
  key(host.querySelector('button')!, 'Enter')
  expect(host.querySelector('[data-flipped="true"]')).toBeNull()
  key(card, ' ', { repeat: true })
  expect(host.querySelector('[data-flipped="true"]')).toBeNull()
  const overlay = document.createElement('div'); overlay.role = 'dialog'; host.append(overlay)
  key(card, ' ')
  expect(host.querySelector('[data-flipped="true"]')).toBeNull()
  overlay.remove()
  key(card, ' ')
  expect(host.querySelector('[data-flipped="true"]')).toBeTruthy()
  key(card, '3', { ctrlKey: true })
  const dialog = document.createElement('div'); dialog.role = 'dialog'; host.append(dialog)
  key(card, '3')
  expect(onReview).not.toHaveBeenCalled()
  dialog.remove()
  key(card, '3'); key(card, '3')
  expect(onReview).toHaveBeenCalledOnce()
  await act(async () => resolve())
  expect(host.textContent).toContain('这一轮做完了')
})

it('renders rich markdown answers and explanations via Prose in ReviewPage and WrongQuestionsPage without breaking plain attempt or leaking code hotkeys', async () => {
  const richWrong: WrongQuestionItem = {
    ...wrong,
    answer: '核心公式：$E = mc^2$\n\n```python\nprint(1)\n```\n\n| 列A | 列B |\n| --- | --- |\n| 1 | 2 |',
    explanation: '注意**关键前提**与边界条件。',
  }
  api.listWrongQuestions.mockResolvedValue([richWrong])
  api.listReviewTasks.mockResolvedValue([task(1, '2026-11-28T12:00:00Z')])
  api.completeReviewTask.mockResolvedValue(task(1, '2026-12-01T12:00:00Z'))

  await render(<ReviewPage />)
  await ready('开始复习 1 项')
  await click('开始复习 1 项')

  // Fill raw plain-text user attempt and verify it stays plain text inside <p>.
  const textarea = host.querySelector<HTMLTextAreaElement>('textarea')!
  act(() => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(textarea, '第一行\n**原样显示**')
    textarea.dispatchEvent(new Event('input', { bubbles: true }))
  })
  await click('显示答案')

  expect(host.textContent).toContain('第一行\n**原样显示**')
  expect(host.querySelector('.katex')).toBeTruthy()
  expect(host.querySelector('table')).toBeTruthy()
  // Prose must never be nested inside <p>.
  expect(host.querySelector('p table')).toBeNull()
  expect(host.querySelector('p pre')).toBeNull()
  // Explanation renders bold text cleanly with a dedicated label separate from explanation <strong>.
  const strongs = [...host.querySelectorAll('strong')].map(el => el.textContent)
  expect(strongs).toContain('关键前提')
  expect(strongs).not.toContain('为什么')

  // Number key inside AnswerReveal code block must not grade.
  const copyBtn = [...host.querySelectorAll('button')].find(b => b.textContent?.trim() === '复制')!
  expect(copyBtn).toBeTruthy()
  key(copyBtn, '3')
  expect(api.completeReviewTask).not.toHaveBeenCalled()

  // Also verify WrongQuestionsPage practice drawer renders Prose answer & explanation and blocks code-block hotkeys.
  await render(<WrongQuestionsPage />)
  await ready('错题一')
  await click('错题一')
  await click('对答案')
  expect(host.querySelector('.katex')).toBeTruthy()
  expect(host.querySelector('table')).toBeTruthy()
  const wrongCopyBtn = [...host.querySelectorAll('button')].find(b => b.textContent?.trim() === '复制')!
  expect(wrongCopyBtn).toBeTruthy()
  wrongCopyBtn.focus()
  key(wrongCopyBtn, '3')
  expect(api.reviewWrongQuestion).not.toHaveBeenCalled()
})

async function openPractice() {
  await render(<WrongQuestionsPage />)
  await ready('错题一')
  await click('错题一')
  await click('对答案')
  const button = host.querySelector<HTMLButtonElement>('[data-g="good"]')!
  button.focus()
  return button
}
it('locks wrong-question grading synchronously until success and allows an explicit new practice', async () => {
  let resolve!: (value: WrongQuestionItem) => void
  api.reviewWrongQuestion.mockImplementation(() => new Promise<WrongQuestionItem>(done => { resolve = done }))
  const button = await openPractice()
  key(button, '3', { ctrlKey: true })
  key(button, '3', { repeat: true })
  const dialog = document.createElement('div'); dialog.role = 'dialog'; host.append(dialog)
  key(button, '3')
  expect(api.reviewWrongQuestion).not.toHaveBeenCalled()
  dialog.remove()
  act(() => { button.click(); button.click(); button.click() })
  expect(api.reviewWrongQuestion).toHaveBeenCalledOnce()
  expect(api.reviewWrongQuestion).toHaveBeenCalledWith(1, 4, 'hard', {
    user_answer: '', used_hint: false, answer_revealed_before_attempt: true,
  })
  await act(async () => resolve({ ...wrong, mastery_status: 'mastered', honest_status: 'self_rated' }))
  expect(host.querySelector('[role="status"]')?.textContent).toContain('仅自评')
  expect(host.querySelector('[role="status"]')?.textContent).not.toContain('已掌握')
  await click('再练一次')
  answer('B')
  await click('对答案')
  await click('想起来了')
  expect(api.reviewWrongQuestion).toHaveBeenCalledTimes(2)
  expect(api.reviewWrongQuestion).toHaveBeenLastCalledWith(1, 4, 'hard', {
    user_answer: 'B', used_hint: false, answer_revealed_before_attempt: false,
  })
  await act(async () => resolve({ ...wrong, honest_status: 'independent_mastered' }))
  expect(host.querySelector('[role="status"]')?.textContent).toContain('历史标记：已掌握')
})
it('releases the wrong-question lock after errors and ignores responses after unmount', async () => {
  api.reviewWrongQuestion.mockRejectedValueOnce(new Error('失败'))
  const button = await openPractice()
  await act(async () => button.click())
  let resolve!: (value: WrongQuestionItem) => void
  api.reviewWrongQuestion.mockImplementationOnce(() => new Promise<WrongQuestionItem>(done => { resolve = done }))
  await act(async () => button.click())
  expect(api.reviewWrongQuestion).toHaveBeenCalledTimes(2)
  const updateCache = vi.spyOn(client, 'setQueryData')
  act(() => root.render(<div>已离开</div>))
  await act(async () => resolve(wrong))
  expect(updateCache).not.toHaveBeenCalled()
  expect(host.textContent).toBe('已离开')
})
