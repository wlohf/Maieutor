import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { useLocaleStore } from '../../i18n'
import type { OutcomeRetest, TaskPractice } from '../../services/outcomeApi'
import { RoadmapPage } from '../roadmap/RoadmapPage'
import { TaskPracticePage } from './TaskPracticePage'

vi.mock('../../app/shell/shellStore', () => ({ usePageChrome: () => undefined }))
vi.mock('../../stores/authStore', () => ({
  useAuthStore: (select: (state: { user: { id: number } }) => unknown) => select({ user: { id: 7 } }),
}))

const practiceUrl = '/practice/11?evaluation=7&retest_id=4'
const roadmapUrl = '/roadmap?goal_id=42&retest_id=4'
const ready = {
  id: 4, goal_id: 42, task_id: 11, evaluation_id: 7, mode: 'past_exam',
  due_date: '2000-01-01', status: 'scheduled', question_id: 99, question_text: '指定的复测题',
  source_ref: { type: 'imported_question', question_id: 99, options: ['甲', '乙'] },
  response_score: null, answer_without_hints: null, evidence_kind: null, evidence_quality: null,
  mastery_status: 'retest_pending',
  readiness: { ready: true, pending_remediation: 0, effective_due_date: '2000-01-01', reason: 'ready' },
} satisfies OutcomeRetest
const firstParty = {
  ...ready, source_ref: { ...ready.source_ref, type: 'goal_question_bank', flow: 'first_party_outcome_v1', revision: 'r2' },
}
const practice = {
  task_title: '练习任务', material_id: 12, goal_id: 42, feedback: '首次答题解析',
  questions: [{ question_id: 1, revision: 'r1', question_text: '题库第一题', question_type: 'fill_blank', options: null, has_answer_key: true }],
  next_after_id: 30, remediation_parent_id: null,
  latest_attempt: { evaluation_id: 7, output_text: '原始作答', score: 0, passed: false, hint_exposure: 'none', next_actions: [], source_ref: null },
  retest: firstParty,
} satisfies TaskPractice

const request = vi.fn<typeof fetch>()
let host: HTMLDivElement
let root: Root
let qc: QueryClient
let navigate: ReturnType<typeof useNavigate>

function TestRoutes() {
  navigate = useNavigate()
  return <Routes>
    <Route path="/practice/:taskId" element={<TaskPracticePage />} />
    <Route path="/roadmap" element={<RoadmapPage />} />
    <Route path="/today" element={<p>今天</p>} />
  </Routes>
}

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.stubGlobal('fetch', request.mockReset())
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})
afterEach(() => {
  act(() => root.unmount())
  qc.clear()
  host.remove()
  vi.unstubAllGlobals()
  useLocaleStore.getState().setLocale('zh-CN')
})

async function render(url: string, response?: unknown) {
  if (response) request.mockResolvedValueOnce(Response.json(response))
  await act(async () => root.render(<MemoryRouter initialEntries={[url]}>
    <QueryClientProvider client={qc}><TestRoutes /></QueryClientProvider>
  </MemoryRouter>))
  await flushQuery()
}

async function flushQuery() {
  await act(async () => {
    await vi.waitFor(() => expect(qc.isFetching()).toBe(0))
    await new Promise(resolve => setTimeout(resolve, 0))
  })
}

function expectUnavailable() {
  expect(host.querySelector('[role="alert"]')).toBeTruthy()
  expect(host.querySelector('a[href="/today"]')).toBeTruthy()
  expect(host.querySelector('input,textarea')).toBeNull()
  expect(host.textContent).not.toContain('题库第一题')
  expect(host.textContent).not.toContain('指定的复测题')
}

it('opens the exact earlier evaluation even when the retest is beyond the practice bank page and stops after one answer', async () => {
  const primary = ['today', 'primary-action', 7]
  qc.setQueryData(primary, 'old')
  await render(practiceUrl, practice)
  expect(request).toHaveBeenCalledTimes(1)
  expect(request.mock.calls[0][0]).toBe('/api/learning/outcomes/tasks/11/questions?after_id=0&evaluation_id=7')
  expect(host.textContent).toContain('指定的复测题')
  expect(host.textContent).not.toMatch(/原始作答|首次答题解析|题库第一题|下一批题目/)
  const submit = host.querySelector('button')!
  expect(submit.disabled).toBe(true)
  await act(async () => host.querySelector<HTMLInputElement>('input[value="乙"]')!.click())
  await act(async () => host.querySelector<HTMLInputElement>('input[type="checkbox"]')!.click())
  request.mockResolvedValueOnce(Response.json({ ...firstParty, status: 'passed', response_text: '乙', response_score: 100 }))
  await act(async () => submit.click())
  expect(request.mock.calls[1][0]).toBe('/api/learning/outcomes/retests/4/answer')
  expect(JSON.parse(String(request.mock.calls[1][1]?.body))).toEqual({ answer_text: '乙', without_hints: true })
  expect(host.textContent).toContain('100/100')
  expect(host.querySelector('input,textarea')).toBeNull()
  expect(qc.getQueryState(primary)?.isInvalidated).toBe(true)
  await act(async () => host.querySelector('a')!.click())
  expect(host.textContent).toBe('今天')
})

it('binds a signed suggestion to the submission and closes on a source conflict', async () => {
  const suggestion = { ...practice.questions[0], question_id: 88, question_text: '新的变式', revision: 'r3', options: ['甲', '乙'] }
  await render(practiceUrl, { ...practice, retest: {
    ...firstParty, status: 'needs_question', question_id: null, question_text: null,
    source_ref: { flow: firstParty.source_ref.flow }, suggested_question: suggestion,
  } })
  expect(host.textContent).toContain('新的变式')
  await act(async () => host.querySelector<HTMLInputElement>('input[value="甲"]')!.click())
  request.mockResolvedValueOnce(Response.json({ detail: '题目已更新' }, { status: 409 }))
  await act(async () => host.querySelector('button')!.click())
  expect(JSON.parse(String(request.mock.calls[1][1]?.body)).question_ref).toEqual({ question_id: 88, revision: 'r3' })
  expectUnavailable()
})

it.each([
  { retest: null }, { retest: ready }, { retest: { ...firstParty, id: 5 } },
  { retest: { ...firstParty, task_id: 12 } }, { retest: { ...firstParty, evaluation_id: 8 } },
  { goal_id: 43 }, { latest_attempt: { ...practice.latest_attempt, evaluation_id: 8 } },
  { latest_attempt: { ...practice.latest_attempt, source_ref: { question_id: 99 } } },
  { retest: { ...firstParty, status: 'needs_question', question_id: null, question_text: null } },
  { questions: [{ ...practice.questions[0], question_id: 99, revision: 'changed' }] },
])('never substitutes a practice question for a stale or mismatched link %#', async override => {
  await render(practiceUrl, { ...practice, ...override })
  expectUnavailable()
  expect(request).toHaveBeenCalledTimes(1)
})

it('opens only the requested goal retest without a map, settings or other pending questions', async () => {
  useLocaleStore.getState().setLocale('en-US')
  await render(roadmapUrl, { retests: [{ ...ready, id: 3, question_text: '其他复测' }, ready] })
  expect(request).toHaveBeenCalledTimes(1)
  const url = new URL(String(request.mock.calls[0][0]), location.origin)
  expect(url.pathname).toBe('/api/learning/outcomes/retests')
  expect(url.searchParams.get('goal_id')).toBe('42')
  expect(url.searchParams.get('retest_id')).toBe('4')
  expect(host.textContent).toContain('指定的复测题')
  expect(host.textContent).toContain('Submit retest answer')
  expect(host.textContent).not.toContain('其他复测')
  expect(host.querySelector('details,select,[role="dialog"]')).toBeNull()
  await act(async () => host.querySelector<HTMLInputElement>('input[value="甲"]')!.click())
  request.mockResolvedValueOnce(Response.json({ retests: [ready] }))
  await act(async () => navigate('/roadmap?goal_id=42&retest_id=5'))
  expect(host.querySelector('input:checked')).toBeNull()
  await flushQuery()
  expectUnavailable()
})

it.each([
  { status: 'passed' }, { status: 'skipped' }, { status: 'expired' }, { status: 'awaiting_review' },
  { status: 'needs_question' }, { question_text: '  ' }, { question_id: null }, { readiness: undefined },
  { readiness: { ...ready.readiness, ready: false } }, { goal_id: 43 }, { id: 3 }, { response_text: '已答' },
  { source_ref: firstParty.source_ref }, { source_ref: { question_id: 13 } },
])('rejects an unavailable or unrelated roadmap retest %#', async override => {
  await render(roadmapUrl, { retests: [{ ...ready, ...override }, { ...ready, id: 6 }] })
  expectUnavailable()
})

it.each([
  '/practice/11?retest_id=4', '/practice/11?evaluation=7&retest_id=', '/practice/11?evaluation=7&retest_id=4&retest_id=5',
  '/practice/1e2?evaluation=7&retest_id=4', '/roadmap?retest_id=4', '/roadmap?goal_id=42&retest_id=9007199254740993',
])('rejects malformed links without falling back to normal navigation: %s', async url => {
  await render(url)
  expectUnavailable()
  expect(request).not.toHaveBeenCalled()
})

it('keeps ordinary practice available without a retest link', async () => {
  await render('/practice/11', { ...practice, latest_attempt: null, retest: null })
  expect(host.textContent).toContain('题库第一题')
  expect(host.textContent).toContain('下一批题目')
  expect(host.textContent).toContain('导入自己的题库')
})

it('does not revive a previously loaded question after leaving and reopening a skipped link', async () => {
  await render(roadmapUrl, { retests: [ready] })
  expect(host.textContent).toContain(ready.question_text)
  await act(async () => navigate('/today'))
  let resolve!: (response: Response) => void
  request.mockReturnValueOnce(new Promise(done => { resolve = done }))
  await act(async () => navigate(roadmapUrl))
  expect(host.querySelector('input,textarea')).toBeNull()
  expect(host.textContent).not.toContain(ready.question_text)
  resolve(Response.json({ retests: [{ ...ready, status: 'skipped' }] }))
  await flushQuery()
  expectUnavailable()
})
