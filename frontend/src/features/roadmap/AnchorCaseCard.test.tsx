import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AnchorCaseCard } from './AnchorCaseCard'
import type { AnchorCaseView } from '../../services/anchorCaseApi'

const mockGetGoalAnchorCase = vi.fn()
const mockUpdateAnchorCase = vi.fn()
const mockConfirmAnchorCaseRevision = vi.fn()
const mockDiscardAnchorCaseRevision = vi.fn()
const mockEvolveAnchorCase = vi.fn()

vi.mock('../../services/anchorCaseApi', () => ({
  getGoalAnchorCase: (...args: unknown[]) => mockGetGoalAnchorCase(...args),
  updateAnchorCase: (...args: unknown[]) => mockUpdateAnchorCase(...args),
  confirmAnchorCaseRevision: (...args: unknown[]) => mockConfirmAnchorCaseRevision(...args),
  discardAnchorCaseRevision: (...args: unknown[]) => mockDiscardAnchorCaseRevision(...args),
  evolveAnchorCase: (...args: unknown[]) => mockEvolveAnchorCase(...args),
}))

const SAMPLE_CASE: AnchorCaseView = {
  id: 7,
  owner_type: 'goal',
  owner_id: 3,
  anchor_mode: 'evolving_system',
  anchor_mode_label: '持续演进系统',
  origin: 'pedagogical_sandbox',
  origin_label: '教学推演沙盘（非真实项目）',
  is_hypothetical_sandbox: true,
  title: '个人 AI Agent 助手',
  goal_summary: '围绕个人 AI 助手持续演进，贯通各章架构权衡。',
  current_version: 2,
  version_label: 'V2.0',
  status: 'active',
  revision: 3,
  modules: [
    {
      key: 'tool_calling',
      name: '工具调用 (Tool Calling)',
      case_status: 'assumed',
      case_status_label: '预设具备',
      design_decision: '假设已具备基础工具调度能力',
      alternatives_considered: [],
      concept_names: ['Tool Calling'],
      user_locked: false,
      updated_version: 'V1.0',
      user_mastery_status: 'unlearned',
      user_mastery_label: '未学习',
      direct_evidence_count: 0,
      independent_days: 0,
      matched_concept_ids: [],
    },
    {
      key: 'context',
      name: '上下文管理 (Context)',
      case_status: 'designed',
      case_status_label: '用户参与设计',
      design_decision: '稳定前缀 + 尾部滚动摘要',
      alternatives_considered: ['滑动窗口截断'],
      concept_names: ['Context Management'],
      user_locked: true,
      updated_version: 'V2.0',
      user_mastery_status: 'verified',
      user_mastery_label: '已独立验证',
      direct_evidence_count: 3,
      independent_days: 2,
      matched_concept_ids: [101],
    },
  ],
  open_tensions: ['动态注入长期记忆可能破坏前缀缓存命中率'],
  refactored_decisions: [],
  summary: {
    total_modules: 2,
    case_designed: 1,
    case_assumed: 1,
    case_in_progress: 0,
    case_needs_refactor: 0,
    user_verified: 1,
    user_learning: 0,
    mastery_note: '案例模块状态与用户掌握状态严格分离',
  },
  pending_drafts: [
    {
      id: 91,
      case_id: 7,
      from_version: 2,
      to_version: 3,
      to_version_label: 'V3.0',
      change_kind: 'refactor',
      status: 'draft',
      trigger_problem: '重复系统提示词导致缓存命中率低',
      changes: {},
      user_summary: '建议增加缓存策略模块并重构上下文前缀布局',
      source: 'coach_tool',
      created_at: '2026-12-11T10:00:00Z',
    },
  ],
  history: [
    {
      id: 90,
      case_id: 7,
      from_version: 2,
      to_version: 2,
      to_version_label: 'V2.0',
      change_kind: 'no_case_change',
      status: 'confirmed',
      trigger_problem: '理解 KV Cache 因果掩码机制',
      changes: { no_case_change: true },
      user_summary: '原理深化，案例版本保持不变',
      source: 'user',
      created_at: '2026-12-11T09:00:00Z',
    },
  ],
}

let host: HTMLDivElement
let root: Root

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.clearAllMocks()
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})

afterEach(() => {
  act(() => root.unmount())
  host.remove()
})

async function flush() {
  await act(async () => {
    await Promise.resolve()
    await Promise.resolve()
  })
}

describe('AnchorCaseCard', () => {
  it('renders nothing without nagging opt-in button when backend returns null', async () => {
    mockGetGoalAnchorCase.mockResolvedValue(null)

    await act(async () => {
      root.render(<AnchorCaseCard goalId={3} goalTitle="已完成目标" />)
    })
    await flush()

    expect(host.textContent).toBe('')
  })

  it('renders slim framework_only bar without empty module table when auto-routed to framework_only', async () => {
    mockGetGoalAnchorCase.mockResolvedValue({
      ...SAMPLE_CASE,
      anchor_mode: 'framework_only',
      anchor_mode_label: '仅全局知识框架',
      title: '高频词汇速查 · 全局知识框架',
      modules: [],
      pending_drafts: [],
      open_tensions: [],
    })

    await act(async () => {
      root.render(<AnchorCaseCard goalId={3} />)
    })
    await flush()

    expect(host.textContent).toContain('自动路由')
    expect(host.textContent).toContain('仅全局知识框架')
    expect(host.textContent).toContain('不强行编造案例')
    expect(host.querySelector('table')).toBeNull()
  })

  it('renders paused bar and resumes with optimistic revision when clicked', async () => {
    mockGetGoalAnchorCase.mockResolvedValue({ ...SAMPLE_CASE, status: 'paused' })
    mockUpdateAnchorCase.mockResolvedValue({ ...SAMPLE_CASE, status: 'active', revision: 4 })

    await act(async () => {
      root.render(<AnchorCaseCard goalId={3} />)
    })
    await flush()

    expect(host.textContent).toContain('已暂停自动跟随')
    const resumeBtn = Array.from(host.querySelectorAll('button')).find(btn =>
      btn.textContent?.includes('恢复自动跟随'),
    )
    expect(resumeBtn).toBeTruthy()

    await act(async () => {
      resumeBtn!.click()
    })
    await flush()

    expect(mockUpdateAnchorCase).toHaveBeenCalledWith(
      7,
      expect.objectContaining({ status: 'active', expected_revision: 3 }),
    )
    expect(host.textContent).toContain('个人 AI Agent 助手')
  })

  it('renders orthogonal Layer-2 case status vs Layer-3 mastery and confirms pending draft', async () => {
    mockGetGoalAnchorCase.mockResolvedValue(SAMPLE_CASE)
    mockConfirmAnchorCaseRevision.mockResolvedValue({
      ...SAMPLE_CASE,
      current_version: 3,
      version_label: 'V3.0',
      pending_drafts: [],
    })

    await act(async () => {
      root.render(<AnchorCaseCard goalId={3} goalTitle="深入理解Agent" />)
    })
    await flush()

    const text = host.textContent ?? ''
    expect(text).toContain('个人 AI Agent 助手')
    expect(text).toContain('V2.0')
    expect(text).toContain('自动路由')
    expect(text).toContain('教学沙盘 · 非真实项目')
    expect(text).toContain('案例预设/已推演 ≠ 本人已独立掌握')
    expect(text).toContain('工具调用 (Tool Calling)')
    expect(text).toContain('未学习')
    expect(text).toContain('已独立验证')
    expect(text).toContain('重复系统提示词导致缓存命中率低')

    const acceptBtn = Array.from(host.querySelectorAll('button')).find(btn =>
      btn.textContent?.includes('采纳演进'),
    )
    expect(acceptBtn).toBeTruthy()
    await act(async () => {
      acceptBtn!.click()
    })
    await flush()

    expect(mockConfirmAnchorCaseRevision).toHaveBeenCalledWith(7, 91)
    expect(host.textContent).toContain('V3.0')
  })

  it('sends optimistic lock revision when cycling module case status', async () => {
    mockGetGoalAnchorCase.mockResolvedValue(SAMPLE_CASE)
    mockUpdateAnchorCase.mockResolvedValue({ ...SAMPLE_CASE, revision: 4 })

    await act(async () => {
      root.render(<AnchorCaseCard goalId={3} />)
    })
    await flush()

    const select = host.querySelector<HTMLSelectElement>('select[aria-label*="工具调用"]')
    expect(select).toBeTruthy()
    expect(select!.value).toBe('assumed')

    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')?.set
      setter?.call(select, 'designed')
      select!.dispatchEvent(new Event('change', { bubbles: true }))
    })
    await flush()

    expect(mockUpdateAnchorCase).toHaveBeenCalledWith(
      7,
      expect.objectContaining({ expected_revision: 3 }),
    )
  })
})
