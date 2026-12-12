import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { GoalOutcomePanel } from './GoalOutcomePanel'
import { listMaterials } from '../../services/materialApi'
import {
  getGoalOutcomePolicy, getGoalOutcomeRetests, saveGoalOutcomePolicy,
  submitOutcomeRetest, type GoalOutcomePolicy, type OutcomeRetest,
} from '../../services/outcomeApi'

vi.mock('../../services/materialApi', () => ({ listMaterials: vi.fn() }))

vi.mock('../../services/outcomeApi', () => ({
  getGoalOutcomePolicy: vi.fn(), getGoalOutcomeRetests: vi.fn(),
  saveGoalOutcomePolicy: vi.fn(), submitOutcomeRetest: vi.fn(), attachOutcomeRetestReview: vi.fn(),
}))

const base: GoalOutcomePolicy = {
  goal_id: 42, mode: 'goal_based', source_material_id: null,
  daily_remediation_limit: 2, auto_schedule: false, retest_delay_days: 2,
  configured: false,
}

let root: Root
let host: HTMLDivElement
beforeEach(() => {
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  vi.mocked(getGoalOutcomePolicy).mockResolvedValue(base)
  vi.mocked(getGoalOutcomeRetests).mockResolvedValue([])
  vi.mocked(listMaterials).mockResolvedValue([{ id: 55, title: '数学真题 2026', created_at: '', updated_at: '' }])
  vi.mocked(saveGoalOutcomePolicy).mockImplementation(async (_id, input) => ({ ...base, ...input, configured: true }))
  vi.mocked(submitOutcomeRetest).mockResolvedValue({} as OutcomeRetest)
})
afterEach(() => {
  act(() => root.unmount())
  host.remove()
  vi.clearAllMocks()
})
async function render() {
  await act(async () => root.render(<GoalOutcomePanel goalId={42} />))
}

it('defaults to general goal assessment, never forces interview on all users', async () => {
  await render()
  expect(getGoalOutcomePolicy).toHaveBeenCalledWith(42)
  expect(host.textContent).toContain('按目标自行验收')
  expect(host.querySelector('select')).toBeNull()
  const toggle = host.querySelector<HTMLButtonElement>('button[aria-expanded="false"]')!
  await act(async () => toggle.click())
  const mode = host.querySelector<HTMLSelectElement>('select')!
  expect(mode.value).toBe('goal_based')
  const modeOptions = Array.from(mode.options).map(opt => opt.value)
  expect(modeOptions).toContain('interview')
  expect(modeOptions).toContain('past_exam')
  expect(modeOptions).toContain('practice')
  expect(host.textContent).toContain('面试题不是全平台默认标准')
})

it('stores per-goal mode and one remediation item a day only with user action', async () => {
  await render()
  await act(async () => host.querySelector<HTMLButtonElement>('button[aria-expanded="false"]')!.click())
  const selects = host.querySelectorAll('select')
  await act(async () => {
    selects[0].value = 'past_exam'
    selects[0].dispatchEvent(new Event('change', { bubbles: true }))
  })
  await act(async () => {
    selects[2].value = '1'
    selects[2].dispatchEvent(new Event('change', { bubbles: true }))
  })
  const auto = host.querySelector<HTMLInputElement>('input[type="checkbox"]')!
  await act(async () => auto.click())
  expect(saveGoalOutcomePolicy).not.toHaveBeenCalled()
  const save = Array.from(host.querySelectorAll('button')).find(node => node.textContent?.includes('保存本目标验收设置'))!
  await act(async () => save.click())
  expect(saveGoalOutcomePolicy).toHaveBeenCalledWith(42, expect.objectContaining({
    mode: 'past_exam', daily_remediation_limit: 1, auto_schedule: true,
  }))
})

it('uses a real due question and does not silently answer a past paper', async () => {
  const question: OutcomeRetest = {
    id: 4, goal_id: 42, task_id: 11, evaluation_id: 7,
    mode: 'past_exam', due_date: '2000-01-01', status: 'scheduled',
    question_id: 99, question_text: '2026 年的统计学真题是哪一个选项？',
    source_ref: { type: 'imported_question', question_id: 99 },
    response_score: null, answer_without_hints: null,
    evidence_kind: null, evidence_quality: null, mastery_status: 'retest_pending',
  }
  vi.mocked(getGoalOutcomeRetests).mockResolvedValue([question])
  await render()
  const record = host.querySelector('details')
  expect(record?.textContent).toContain(question.question_text)
  expect(record?.open).toBe(true)
  expect(host.textContent).toContain(question.question_text)
  const answer = Array.from(host.querySelectorAll('textarea')).find(node => node.placeholder.includes('先独立完成'))!
  await act(async () => {
    const nativeSetter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')?.set
    nativeSetter?.call(answer, 'B')
    answer.dispatchEvent(new Event('input', { bubbles: true }))
  })
  const checkboxes = host.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')
  const consent = checkboxes[checkboxes.length - 1]
  await act(async () => consent.click())
  const submit = Array.from(host.querySelectorAll('button')).find(node => node.textContent?.includes('提交复测回答'))!
  await act(async () => submit.click())
  expect(submitOutcomeRetest).toHaveBeenCalledWith(4, 'B', true, undefined, undefined)
})

it('does not reopen a skipped record in management even when its due date has passed', async () => {
  vi.mocked(getGoalOutcomeRetests).mockResolvedValue([{
    id: 5, goal_id: 42, status: 'skipped', due_date: '2000-01-01', question_text: '已跳过的题目',
    readiness: { ready: true },
  } as unknown as OutcomeRetest])
  await render()
  expect(host.querySelector('details')?.open).toBe(false)
  expect(host.textContent).not.toContain('已跳过的题目')
  expect(host.querySelector('textarea')).toBeNull()
})
