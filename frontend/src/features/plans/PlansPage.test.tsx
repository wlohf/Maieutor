import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { TooltipProvider } from '../../ui'
import { setApiSessionUser } from '../../services/sessionScope'
import { ApiRequestError } from '../../services/apiClient'
import type { PeriodOverviewResponse } from '../../services/planApi'
import type { OfflineGoalTaskItem } from '../../hooks/useOfflineGoalTasks'
import { GoalWindows, PlansPage } from './PlansPage'

const mocks = vi.hoisted(() => ({
  getPeriodOverview: vi.fn(),
  savePlan: vi.fn(),
  savePeriodPlan: vi.fn(),
  generatePeriodPlan: vi.fn(),
  generateDailyPlan: vi.fn(),
  updateGoalTask: vi.fn(),
  goalTasks: [] as OfflineGoalTaskItem[],
  triggerEditorChange: null as ((next: string) => void) | null,
}))

vi.mock('../../app/shell/shellStore', () => ({ usePageChrome: () => undefined }))
vi.mock('../../services/planApi', async importOriginal => {
  const actual = await importOriginal<typeof import('../../services/planApi')>()
  return {
    ...actual,
    getPeriodOverview: mocks.getPeriodOverview,
    savePlan: mocks.savePlan,
    savePeriodPlan: mocks.savePeriodPlan,
    generatePeriodPlan: mocks.generatePeriodPlan,
  }
})
vi.mock('../../services/learningApi', async importOriginal => {
  const actual = await importOriginal<typeof import('../../services/learningApi')>()
  return {
    ...actual,
    generateDailyPlan: mocks.generateDailyPlan,
  }
})
vi.mock('../../hooks/useOfflineGoalTasks', () => ({
  useOfflineGoalTasks: () => ({
    goalTasks: mocks.goalTasks,
    updateGoalTask: mocks.updateGoalTask,
  }),
}))
vi.mock('../../sync/SyncEngine', () => ({
  syncEngine: { syncAll: vi.fn() },
}))
vi.mock('../learning/EvalDialog', () => ({
  EvalDialog: ({ open, task }: { open: boolean; task: OfflineGoalTaskItem | null }) =>
    open && task ? <div data-testid="eval-dialog">{task.title}</div> : null,
}))
vi.mock('../../ui/MarkdownLiveEditor', async () => {
  const React = await import('react')
  return {
    MarkdownLiveEditor: React.forwardRef(function MockEditor(
      { value, onChange, placeholder }: { value: string; onChange: (v: string) => void; placeholder?: string },
      ref: React.ForwardedRef<any>,
    ) {
      const [md, setMd] = React.useState(value)
      React.useEffect(() => setMd(value), [value])
      mocks.triggerEditorChange = (next: string) => {
        setMd(next)
        onChange(next)
      }
      React.useImperativeHandle(ref, () => ({
        setMarkdown: (next: string) => setMd(next),
      }))
      return (
        <pre data-mock-editor="true" data-placeholder={placeholder}>
          {md}
        </pre>
      )
    }),
  }
})

function buildOverview(overrides?: Partial<PeriodOverviewResponse>): PeriodOverviewResponse {
  return {
    month: '2026-12',
    month_plan: {
      period_type: 'month',
      period_key: '2026-12',
      label: '2026年12月',
      start_date: '2026-12-01',
      end_date: '2026-12-31',
      content: '## 本月主线\n- [ ] 拿下分布式一致性\n- [x] 完成 Agent 基础篇',
      preview: '拿下分布式一致性',
      checklist_total: 2,
      checklist_done: 1,
      version: 2,
      updated_at: '2026-12-10T08:00:00Z',
    },
    recent_months: [
      {
        period_type: 'month',
        period_key: '2026-12',
        label: '2026年12月',
        start_date: '2026-12-01',
        end_date: '2026-12-31',
        content: '## 本月主线\n- [ ] 拿下分布式一致性\n- [x] 完成 Agent 基础篇',
        preview: '拿下分布式一致性',
        checklist_total: 2,
        checklist_done: 1,
        version: 2,
      },
      {
        period_type: 'month',
        period_key: '2026-11',
        label: '2026年11月',
        start_date: '2026-11-01',
        end_date: '2026-11-30',
        content: '- [x] 完成操作系统导论',
        preview: '完成操作系统导论',
        checklist_total: 1,
        checklist_done: 1,
        version: 3,
      },
    ],
    weeks: [
      {
        period_type: 'week',
        period_key: '2026-W49',
        week_number: 49,
        label: '2026年第49周 (11/30-12/06)',
        start_date: '2026-11-30',
        end_date: '2026-12-06',
        is_current_week: false,
        content: '- [x] 完成前置阅读',
        preview: '完成前置阅读',
        checklist_total: 1,
        checklist_done: 1,
        version: 1,
      },
      {
        period_type: 'week',
        period_key: '2026-W50',
        week_number: 50,
        label: '2026年第50周 (12/07-12/13)',
        start_date: '2026-12-07',
        end_date: '2026-12-13',
        is_current_week: true,
        content: '- [ ] 精读 Raft 论文核心章节\n- [ ] 优化 8 个 maieutor 项目 bug',
        preview: '精读 Raft 论文核心章节',
        checklist_total: 2,
        checklist_done: 0,
        version: 1,
      },
    ],
    days: [
      {
        date: '2026-12-11',
        content: '- [ ] 优化8个maieutor项目bug\n- [ ] 完成第二章agent的学习',
        version: 1,
        preview: '优化8个maieutor项目bug',
        checklist_total: 2,
        checklist_done: 0,
      },
    ],
    ...overrides,
  }
}

let host: HTMLDivElement
let root: Root
let client: QueryClient

const settle = () =>
  act(async () => {
    await new Promise(r => setTimeout(r, 0))
  })

async function mountPlans(initialUrl = '/plans?date=2026-12-11') {
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[initialUrl]}>
          <TooltipProvider>
            <PlansPage />
          </TooltipProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    )
  })
  await settle()
  await settle()
}

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  localStorage.clear()
  setApiSessionUser(12)
  mocks.goalTasks = []
  mocks.triggerEditorChange = null
  mocks.getPeriodOverview.mockReset().mockResolvedValue(buildOverview())
  mocks.savePlan.mockReset().mockImplementation(async (date: string, content: string, version: number) => ({
    date,
    content,
    version: version + 1,
  }))
  mocks.savePeriodPlan.mockReset().mockImplementation(
    async (periodType: 'month' | 'week', periodKey: string, content: string, version: number) => ({
      period_type: periodType,
      period_key: periodKey,
      label: periodKey,
      start_date: '2026-12-07',
      end_date: '2026-12-13',
      content,
      version: version + 1,
    }),
  )
  mocks.generatePeriodPlan.mockReset()
  mocks.generateDailyPlan.mockReset()
  mocks.updateGoalTask.mockReset().mockResolvedValue(undefined)
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
})

afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  client.clear()
  setApiSessionUser(null)
})

it('shows only scoped next steps for unknown budgets and counts shared minutes once', async () => {
  const budget = {
    shared_free_minutes: null, allocated_minutes: null, next_step: '拆解日志',
    allocations: [{ goal_id: 1, goal_title: '系统', next_step: '拆解日志', allocated_minutes: null },
      { goal_id: 2, goal_title: '法语', next_step: '听写', allocated_minutes: null }],
  }
  await act(async () => root.render(<GoalWindows budget={budget} goalId={null} />))
  expect(host.textContent).toContain('听写')
  expect(host.textContent).not.toContain('分钟')
  await act(async () => root.render(<GoalWindows budget={{ ...budget, allocated_minutes: 15, shared_free_minutes: 30 }} goalId={1} />))
  expect(host.textContent).toContain('共享 30 分钟')
  expect(host.textContent).toContain('可另排 15 分钟')
  expect(host.textContent).not.toContain('听写')
})

it('removes redundant top date nav, probe/coach buttons, and empty task/memo card', async () => {
  await mountPlans('/plans?date=2026-12-11')

  const text = host.textContent || ''
  expect(text).not.toContain('2026-12-11')
  expect(text).not.toContain('明镜追问')
  expect(text).not.toContain('问教练')
  expect(text).not.toContain('要做的事')
  expect(text).not.toContain('这一天还没有任务')
  expect(text).not.toContain('来自目标的任务')
  expect(host.querySelector('input[placeholder*="写一条备忘"]')).toBeNull()

  // Still renders the single focused AI button and breathable live editor
  expect(text).toContain('AI 补充这一天')
  expect(host.querySelector('[data-mock-editor="true"]')?.textContent).toContain('优化8个maieutor项目bug')
})

it('switches across Monthly / Weekly / Daily segmented tabs and highlights active week row in calendar', async () => {
  await mountPlans('/plans?date=2026-12-11')

  const tabs = [...host.querySelectorAll<HTMLButtonElement>('[role="tab"]')]
  expect(tabs.map(t => t.textContent)).toEqual(['月计划', '周计划', '日计划'])

  // Switch to Weekly -> targets 2026-W50 and highlights that entire Monday-Sunday row
  await act(async () => {
    tabs[1].click()
  })
  await settle()

  expect(host.querySelector('h1')?.textContent).toBe('第 50 周')
  const activeWeekRow = host.querySelector('[data-week-key="2026-W50"]')
  expect(activeWeekRow?.getAttribute('data-week-active')).toBe('true')
  expect(host.querySelector('[data-week-key="2026-W49"]')?.getAttribute('data-week-active')).toBeNull()
  expect(host.querySelector('[data-mock-editor="true"]')?.textContent).toContain('精读 Raft 论文核心章节')

  // Switch to Monthly -> targets 2026-12 and lists recent months
  await act(async () => {
    tabs[0].click()
  })
  await settle()

  expect(host.querySelector('h1')?.textContent).toBe('2026年12月')
  expect(host.textContent).toContain('近期月份')
  expect(host.textContent).toContain('2026年11月')
  expect(host.querySelector('[data-mock-editor="true"]')?.textContent).toContain('拿下分布式一致性')

  // Clicking a calendar date cell jumps back to that day's Daily plan
  const dec11Cell = [...host.querySelectorAll<HTMLButtonElement>('[role="gridcell"]')].find(c =>
    c.getAttribute('aria-label')?.startsWith('2026-12-11'),
  )!
  await act(async () => {
    dec11Cell.click()
  })
  await settle()
  expect(tabs[2].getAttribute('aria-selected')).toBe('true')
})

it('shows collapsible upstream North Star context strip and supports jumping to Month / Week', async () => {
  await mountPlans('/plans?date=2026-12-11')

  // Day view shows Week 50 focus first
  const toggleBtn = host.querySelector<HTMLButtonElement>('button[aria-expanded]')!
  expect(toggleBtn.textContent).toContain('本周重点 · 第 50 周')
  expect(toggleBtn.getAttribute('aria-expanded')).toBe('false')

  // Expand to inspect full points
  await act(async () => {
    toggleBtn.click()
  })
  expect(toggleBtn.getAttribute('aria-expanded')).toBe('true')
  expect(host.textContent).toContain('精读 Raft 论文核心章节')

  // Jump straight to Week plan -> Week view displays Monthly North Star direction
  const weekJump = [...host.querySelectorAll<HTMLButtonElement>('section[aria-label="本周重点"] button')].find(
    b => b.textContent?.trim() === '本周',
  )!
  await act(async () => {
    weekJump.click()
  })
  await settle()

  expect(host.querySelector('h1')?.textContent).toBe('第 50 周')
  expect(host.textContent).toContain('本月方向 · 2026年12月')

  // Jump straight to Month plan
  const monthJump = [...host.querySelectorAll<HTMLButtonElement>('button')].find(b =>
    b.textContent?.includes('去月计划'),
  )!
  await act(async () => {
    monthJump.click()
  })
  await settle()
  expect(host.querySelector('h1')?.textContent).toBe('2026年12月')
})

it('falls back to Monthly direction in Day view when Week plan is empty', async () => {
  const emptyWeekOverview = buildOverview({
    weeks: [
      {
        period_type: 'week',
        period_key: '2026-W50',
        week_number: 50,
        label: '2026年第50周 (12/07-12/13)',
        start_date: '2026-12-07',
        end_date: '2026-12-13',
        is_current_week: true,
        content: '',
        preview: '',
        checklist_total: 0,
        checklist_done: 0,
        version: 0,
      },
    ],
  })
  mocks.getPeriodOverview.mockResolvedValue(emptyWeekOverview)

  await mountPlans('/plans?date=2026-12-11')
  expect(host.textContent).toContain('本月方向 · 2026年12月')
})

it('invokes Month / Week / Day AI endpoints and shows dismissible habit_notes attribution banner', async () => {
  const blankOverview = buildOverview({
    month_plan: {
      period_type: 'month',
      period_key: '2026-12',
      label: '2026年12月',
      start_date: '2026-12-01',
      end_date: '2026-12-31',
      content: '',
      preview: '',
      checklist_total: 0,
      checklist_done: 0,
      version: 0,
    },
    weeks: [
      {
        period_type: 'week',
        period_key: '2026-W50',
        week_number: 50,
        label: '2026年第50周 (12/07-12/13)',
        start_date: '2026-12-07',
        end_date: '2026-12-13',
        is_current_week: true,
        content: '',
        preview: '',
        checklist_total: 0,
        checklist_done: 0,
        version: 0,
      },
    ],
    days: [],
  })
  mocks.getPeriodOverview.mockResolvedValue(blankOverview)

  mocks.generatePeriodPlan.mockImplementation(async (periodType: 'month' | 'week', periodKey: string) => ({
    period_type: periodType,
    period_key: periodKey,
    label: periodKey,
    start_date: '2026-12-01',
    end_date: '2026-12-31',
    content: periodType === 'month' ? '- [ ] 夯实系统设计基础' : '- [ ] 周内完成 3 节精读',
    base_version: 0,
    saved: false,
    generator: 'llm',
    fallback_reason: null,
    context_sources: {
      has_month_plan: periodType === 'week',
      has_week_plan: false,
      has_goals: true,
      has_habits: true,
      has_due_reviews: false,
      habit_notes: ['按近期 25–40 分钟番茄节律拆解'],
    },
  }))

  mocks.generateDailyPlan.mockResolvedValue({
    date: '2026-12-11',
    content: '- [ ] 复习 10 张到期卡片',
    item_count: 1,
    base_version: 0,
    saved: false,
    items: [],
    generator: 'rules',
    fallback_reason: 'no_api_key',
    context_sources: {
      has_month_plan: false,
      has_week_plan: false,
      has_goals: true,
      has_habits: false,
      has_due_reviews: true,
      habit_notes: [],
    },
  })

  // 1. Month AI generation
  await mountPlans('/plans?scope=month&period=2026-12')
  const monthAiBtn = [...host.querySelectorAll<HTMLButtonElement>('button')].find(b =>
    b.textContent?.includes('AI 拟定本月计划'),
  )!
  await act(async () => {
    monthAiBtn.click()
  })
  await settle()

  expect(mocks.generatePeriodPlan).toHaveBeenCalledWith('month', '2026-12')
  expect(host.querySelector('[data-mock-editor="true"]')?.textContent).toContain('夯实系统设计基础')
  expect(host.textContent).toContain('按近期 25–40 分钟番茄节律拆解')

  // Dismiss attribution banner
  const closeBannerBtn = host.querySelector<HTMLButtonElement>('button[aria-label="关闭生成依据提示"]')!
  await act(async () => {
    closeBannerBtn.click()
  })
  expect(host.textContent).not.toContain('按近期 25–40 分钟番茄节律拆解')

  // 2. Week AI generation
  const weekTab = [...host.querySelectorAll<HTMLButtonElement>('[role="tab"]')][1]
  await act(async () => {
    weekTab.click()
  })
  await settle()
  const weekAiBtn = [...host.querySelectorAll<HTMLButtonElement>('button')].find(b =>
    b.textContent?.includes('AI 排这一周'),
  )!
  await act(async () => {
    weekAiBtn.click()
  })
  await settle()
  expect(mocks.generatePeriodPlan).toHaveBeenCalledWith('week', '2026-W50')
  expect(host.querySelector('[data-mock-editor="true"]')?.textContent).toContain('周内完成 3 节精读')

  // 3. Day AI generation (rules fallback)
  const dayTab = [...host.querySelectorAll<HTMLButtonElement>('[role="tab"]')][2]
  await act(async () => {
    dayTab.click()
  })
  await settle()
  const dayAiBtn = [...host.querySelectorAll<HTMLButtonElement>('button')].find(b =>
    b.textContent?.includes('AI 排这一天'),
  )!
  await act(async () => {
    dayAiBtn.click()
  })
  await settle()
  const now = new Date()
  const localToday = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`
  expect(mocks.generateDailyPlan).toHaveBeenCalledWith(localToday)
  expect(host.textContent).toContain('已基于当前目标与到期项生成本地草案')
})

it('autosaves period edits via savePeriodPlan and handles 409 conflict safely', async () => {
  mocks.savePeriodPlan.mockRejectedValueOnce(
    new ApiRequestError('计划已变化', {
      status: 409,
      detail: {
        message: '计划已变化',
        version: 5,
        current: {
          period_type: 'week',
          period_key: '2026-W50',
          label: '2026年第50周',
          start_date: '2026-12-07',
          end_date: '2026-12-13',
          content: '- [x] 服务器新版周重点',
          version: 5,
        },
      },
    }),
  )

  await mountPlans('/plans?scope=week&period=2026-W50')
  expect(mocks.triggerEditorChange).not.toBeNull()

  await act(async () => {
    mocks.triggerEditorChange!('- [ ] 我的本地周计划改动')
  })

  // Trigger manual save from the dirty indicator
  const saveNowBtn = [...host.querySelectorAll<HTMLButtonElement>('[role="status"] button')].find(
    b => b.textContent?.trim() === '保存',
  )!
  await act(async () => {
    saveNowBtn.click()
  })
  await settle()

  expect(mocks.savePeriodPlan).toHaveBeenCalledWith('week', '2026-W50', '- [ ] 我的本地周计划改动', 1, 'manual')
  expect(host.textContent).toContain('服务器计划已更新，本机草稿仍保留')
  expect(host.querySelector<HTMLTextAreaElement>('textarea[aria-label="服务器最新计划"]')?.value).toBe(
    '- [x] 服务器新版周重点',
  )

  const mergeBtn = [...host.querySelectorAll<HTMLButtonElement>('button')].find(b =>
    b.textContent?.includes('保留两份并继续编辑'),
  )!
  await act(async () => {
    mergeBtn.click()
  })
  expect(host.querySelector('[data-mock-editor="true"]')?.textContent).toContain('服务器新版周重点')
  expect(host.querySelector('[data-mock-editor="true"]')?.textContent).toContain('我的本地周计划改动')
})

it('renders compact canonical goal tasks card in Day view when goal tasks exist and opens EvalDialog when required', async () => {
  mocks.goalTasks = [
    {
      _localId: 'task-1',
      _serverId: 101,
      goal_id: 1,
      title: '完成线性代数特征值推导',
      status: 'pending',
      planned_date: '2026-12-11',
      task_type: 'study',
    } as unknown as OfflineGoalTaskItem,
    {
      _localId: 'task-2',
      _serverId: 102,
      goal_id: 1,
      title: '复习今日错题卡',
      status: 'pending',
      planned_date: '2026-12-11',
      task_type: 'review',
    } as unknown as OfflineGoalTaskItem,
  ]

  await mountPlans('/plans?date=2026-12-11')

  expect(host.textContent).toContain('来自目标的任务')
  const taskBtns = [...host.querySelectorAll<HTMLButtonElement>('section[aria-labelledby="goal-tasks-title"] button')]
  expect(taskBtns).toHaveLength(2)

  // Clicking study task opens EvalDialog
  await act(async () => {
    taskBtns[0].click()
  })
  expect(host.querySelector('[data-testid="eval-dialog"]')?.textContent).toBe('完成线性代数特征值推导')

  // Clicking non-evaluated task directly toggles completion
  await act(async () => {
    taskBtns[1].click()
  })
  await settle()
  expect(mocks.updateGoalTask).toHaveBeenCalledWith('task-2', { status: 'completed' })
})
