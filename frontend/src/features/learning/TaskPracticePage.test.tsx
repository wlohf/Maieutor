import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { Simulate } from 'react-dom/test-utils'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { useLocaleStore } from '../../i18n'
import { ArtifactReviewer } from './TaskArtifacts'
import type { OutcomeRetest, TaskPractice } from '../../services/outcomeApi'
import { RoadmapPage } from '../roadmap/RoadmapPage'
import { TaskPracticePage } from './TaskPracticePage'
import { useQuestionDisplay } from './useQuestionDisplay'

vi.mock('../../app/shell/shellStore', () => ({ usePageChrome: () => undefined }))
const account = vi.hoisted(() => ({ id: 7, is_admin: false }))
vi.mock('../../stores/authStore', () => ({
  useAuthStore: (select: (state: { user: typeof account }) => unknown) => select({ user: account }),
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
  account.is_admin = false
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

it('starts ungraded C28 only on request and hides old answers while alternating methods', async () => {
  const result = { ...practice, retest: null, latest_attempt: { ...practice.latest_attempt, source_ref: practice.questions[0] } }
  await render('/practice/11', result)
  const button = (label: string) => Array.from(host.querySelectorAll('button')).find(b => b.textContent === label)!
  const prompts = ['只有编号', '没有编号'].map((prompt_text, index) => ({
    prompt_text, evaluation_id: 7 + index, question_id: index + 1, revision: `r${index + 1}`, task_instruction: '说说选择依据与边界',
  }))
  request.mockResolvedValueOnce(Response.json({ mode: 'interleaved_discrimination', prompts, worked_examples: [], grants_mastery: false }))
  await act(async () => button('练习辨析易混方法').click())
  await flushQuery()
  expect(request.mock.calls[1][0]).toBe('/api/learning/outcomes/tasks/11/discrimination')
  expect(host.textContent).toContain('只有编号')
  expect(host.textContent).not.toMatch(/没有编号|原始作答|首次答题解析/)
  expect(button('对照原题解析').disabled).toBe(true)
  const reason = host.querySelector('textarea')!
  await act(async () => { reason.value = '编号唯一，先按编号查找'; Simulate.change(reason) })
  request.mockResolvedValueOnce(Response.json(result))
  await act(async () => button('对照原题解析').click())
  await flushQuery()
  expect(host.textContent).toContain('首次答题解析')
  await act(async () => button('换下一个情境').click())
  expect(host.textContent).toContain('没有编号')
  expect(host.textContent).not.toContain('首次答题解析')
  expect(host.querySelector('textarea')!.value).toBe('')
  expect(request.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false)
})

it('tracks a late-mounted or replaced prompt once and retries a lost receipt with the same id', async () => {
  const observers = new Map<Element, (entries: Partial<IntersectionObserverEntry>[]) => void>()
  vi.stubGlobal('IntersectionObserver', class {
    private node?: Element
    constructor(private cb: (entries: Partial<IntersectionObserverEntry>[]) => void) {}
    observe(node: Element) { this.node = node; observers.set(node, this.cb) }
    disconnect() { if (this.node) observers.delete(this.node) }
  })
  function Prompt({ version }: { version: number }) {
    const display = useQuestionDisplay(11, 99, 'r2')
    return version ? <p key={version} ref={display.ref}>题面</p> : null
  }
  const show = async (version: number) => act(async () => root.render(<Prompt version={version} />))
  await show(0)
  expect(observers.size).toBe(0)
  await show(1)
  const original = host.querySelector('p')!
  expect(observers.has(original)).toBe(true)
  await show(2)
  expect(observers.has(original)).toBe(false)
  request.mockResolvedValueOnce(Response.json({}, { status: 503 }))
    .mockResolvedValueOnce(Response.json({ event_id: 7, solution_exposed: false }))
  const visible = () => observers.get(host.querySelector('p')!)!([{ isIntersecting: true, intersectionRatio: 1 }])
  await act(async () => visible())
  await vi.waitFor(() => expect(request).toHaveBeenCalledTimes(2))
  expect(request.mock.calls[0][1]?.body).toBe(request.mock.calls[1][1]?.body)
  await show(3)
  visible()
  expect(request).toHaveBeenCalledTimes(2)
})

async function renderObservedRetest() {
  let report!: (entries: Partial<IntersectionObserverEntry>[]) => void
  vi.stubGlobal('IntersectionObserver', class {
    constructor(cb: typeof report) { report = cb }
    observe() {}
    disconnect() {}
  })
  await render(practiceUrl, practice)
  return report
}

it('lets a pending display receipt commit before a fast answer, without requiring an extra click', async () => {
  const report = await renderObservedRetest()
  let complete!: (response: Response) => void
  request.mockReturnValueOnce(new Promise(resolve => { complete = resolve }))
    .mockResolvedValueOnce(Response.json({ ...firstParty, status: 'awaiting_review', response_text: '乙' }))
  report([{ isIntersecting: true, intersectionRatio: 1 }])
  await act(async () => host.querySelector<HTMLInputElement>('input[value="乙"]')!.click())
  await act(async () => host.querySelector('button')!.click())
  expect(request).toHaveBeenCalledTimes(2)
  await act(async () => complete(Response.json({ event_id: 8, solution_exposed: false })))
  expect(request.mock.calls[2][0]).toBe('/api/learning/outcomes/retests/4/answer')
  expect(JSON.parse(String(request.mock.calls[2][1]?.body)).display_id)
    .toBe(JSON.parse(String(request.mock.calls[1][1]?.body)).display_id)
})

it('submits once with the original display id when the receipt stalls', async () => {
  const report = await renderObservedRetest()
  request.mockReturnValueOnce(new Promise(() => {}))
    .mockResolvedValueOnce(Response.json({ ...firstParty, status: 'awaiting_review', response_text: '乙' }))
  await act(async () => host.querySelector<HTMLInputElement>('input[value="乙"]')!.click())
  vi.useFakeTimers()
  try {
    report([{ isIntersecting: true, intersectionRatio: 1 }])
    await act(async () => host.querySelector('button')!.click())
    await act(async () => vi.advanceTimersByTimeAsync(850))
    expect(request).toHaveBeenCalledTimes(3)
    expect(JSON.parse(String(request.mock.calls[2][1]?.body)).display_id)
      .toBe(JSON.parse(String(request.mock.calls[1][1]?.body)).display_id)
  } finally {
    vi.useRealTimers()
  }
})

it('records only a visible retest, once, and binds its display identity to the actual submission', async () => {
  const report = await renderObservedRetest()
  expect(request).toHaveBeenCalledTimes(1)
  report([{ isIntersecting: false, intersectionRatio: 0 }])
  expect(request).toHaveBeenCalledTimes(1)
  request.mockResolvedValueOnce(Response.json({ event_id: 9, solution_exposed: false }))
  await act(async () => {
    report([{ isIntersecting: true, intersectionRatio: 1 }])
    report([{ isIntersecting: true, intersectionRatio: 1 }])
  })
  expect(request).toHaveBeenCalledTimes(2)
  expect(request.mock.calls[1][0]).toBe('/api/learning/outcomes/tasks/11/exposures')
  const display = JSON.parse(String(request.mock.calls[1][1]?.body))
  expect(display).toEqual({ display_id: expect.any(String), retest_id: 4, question_ref: { question_id: 99, revision: 'r2' } })
  await act(async () => host.querySelector<HTMLInputElement>('input[value="乙"]')!.click())
  request.mockResolvedValueOnce(Response.json({ ...firstParty, status: 'awaiting_review', response_text: '乙' }))
  await act(async () => host.querySelector('button')!.click())
  expect(JSON.parse(String(request.mock.calls[2][1]?.body)).display_id).toBe(display.display_id)
})

it('links a saved task output without claiming a verdict, then updates after revocation and rebuild', async () => {
  const path = '/api/learning/outcomes/tasks/11/artifacts'
  const uri = 'https://example.org/repo/commit/abc'
  const item = { submission_id: 'abc', artifact_ref: { uri }, criterion_version: 'v1',
    artifact_status: 'artifact_verified_independence_unknown', result_verified: true, verification_passed: true, formal_pass: false }
  const button = (label: string) => Array.from(host.querySelectorAll('button')).find(b => b.textContent === label)!
  await render('/practice/11', { ...practice, retest: null })
  request.mockResolvedValueOnce(Response.json({ items: [] }))
  await act(async () => {
    host.querySelector('summary')!.click()
    await new Promise(resolve => setTimeout(resolve, 0))
  })
  await flushQuery()
  const input = host.querySelector<HTMLInputElement>('input[type="url"]')!
  await act(async () => { input.value = uri; Simulate.change(input) })
  request.mockResolvedValueOnce(Response.json(item)).mockResolvedValueOnce(Response.json({ items: [item] }))
  await act(async () => button('提交作品引用').click())
  await flushQuery()
  const post = request.mock.calls.find(([url, init]) => url === path && init?.method === 'POST')
  expect(JSON.parse(String(post?.[1]?.body))).toEqual({ artifact_ref: uri, evaluation_id: 7 })
  expect(host.textContent).toContain('作品已验证，独立性未知')
  const after = { items: [{ ...item, revoked: true }] }
  request.mockResolvedValueOnce(Response.json({ revoked: true })).mockResolvedValueOnce(Response.json(after))
  await act(async () => button('撤回作品证据').click())
  await flushQuery()
  expect(host.textContent).toContain('已撤回')
  expect(button('撤回作品证据')).toBeUndefined()
  request.mockResolvedValueOnce(Response.json({ projected_evidence_rows: 0, skipped_revoked: 1 })).mockResolvedValueOnce(Response.json(after))
  await act(async () => button('重建作品证据').click())
  await flushQuery()
  expect(host.textContent).toContain('已重建 0 条能力证据')
  expect(request.mock.calls.filter(([, init]) => init?.method === 'POST').map(([url]) => url))
    .toEqual([path, path + '/abc/revoke', path + '/rebuild'])
})

it('only offers manual review to administrators and defaults authorship and assistance to unknown', async () => {
  await act(async () => root.render(<ArtifactReviewer />))
  expect(host.querySelector('form')).toBeNull()
  account.is_admin = true
  await act(async () => root.render(<ArtifactReviewer />))
  const form = host.querySelector('form')!
  const code = 'a'.repeat(64)
  for (const [key, value] of Object.entries({
    submission: code, work: 'https://example.org/work/v1', review: 'https://example.org/review/3', version: 'v1', passed: 'yes',
  })) (form.elements.namedItem(key) as HTMLInputElement).value = value
  form.querySelector<HTMLInputElement>('input[value="task_result"]')!.checked = true
  request.mockResolvedValueOnce(Response.json({ artifact_status: 'unverified_attribution', formal_pass: false }))
  await act(async () => { Simulate.submit(form) })
  expect(request.mock.calls[0][0]).toBe(`/api/learning/outcomes/artifacts/${code}/review`)
  expect(JSON.parse(String(request.mock.calls[0][1]?.body))).toMatchObject({
    author_attribution: 'unknown', assistance_level: 'unknown', covered_criteria: ['task_result'],
    artifact_ref: 'https://example.org/work/v1', verification_passed: true,
  })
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
