import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { TooltipProvider } from '../../ui'
import { useLocaleStore } from '../../i18n'
import type { MemoryConflict, MemoryItem } from '../../services/memoryApi'
import { MemoryPage } from './MemoryPage'

const memoryApi = vi.hoisted(() => ({
  listMemories: vi.fn(),
  listMemoryConflicts: vi.fn(),
  getMemoryCompactionOverview: vi.fn(),
  getLearnerDna: vi.fn(),
  updateLearnerDna: vi.fn(),
  revertLearnerDna: vi.fn(),
  refreshLearnerDna: vi.fn(),
  deleteMemory: vi.fn(),
  batchDeleteMemories: vi.fn(),
  reviewMemoryCandidate: vi.fn(),
  scanMemoryCompaction: vi.fn(),
  updateMemory: vi.fn(),
}))

const coachApi = vi.hoisted(() => ({
  listCoachInsights: vi.fn(),
  refreshCoachInsights: vi.fn(),
  respondToCoachInsight: vi.fn(),
  deleteCoachInsight: vi.fn(),
  batchDeleteCoachInsights: vi.fn(),
}))

const journalApi = vi.hoisted(() => ({
  listCoachJournals: vi.fn(),
  deleteCoachJournal: vi.fn(),
  batchDeleteCoachJournals: vi.fn(),
  undoSleepMemory: vi.fn(),
  restoreSleepMemory: vi.fn(),
}))

vi.mock('../../services/memoryApi', async importOriginal => ({
  ...await importOriginal<typeof import('../../services/memoryApi')>(),
  ...memoryApi,
}))
vi.mock('../../services/coachApi', async importOriginal => ({
  ...await importOriginal<typeof import('../../services/coachApi')>(),
  ...coachApi,
}))
vi.mock('../../services/coachJournalApi', async importOriginal => ({
  ...await importOriginal<typeof import('../../services/coachJournalApi')>(),
  ...journalApi,
}))
vi.mock('../../stores/authStore', () => ({
  useAuthStore: (select: (v: { user: { id: number } }) => unknown) => select({ user: { id: 2 } }),
}))

let root: Root
let host: HTMLDivElement
let client: QueryClient

async function settle() {
  await act(async () => {
    await Promise.resolve()
    await new Promise(resolve => setTimeout(resolve, 20))
  })
}

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.clearAllMocks()
  useLocaleStore.getState().setLocale('zh-CN')
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)

  memoryApi.getMemoryCompactionOverview.mockResolvedValue({ proposals: [], history: [], last_scanned_at: null })
  memoryApi.getLearnerDna.mockResolvedValue({
    ready: true,
    job_status: 'ready',
    item: {
      memory_id: 999,
      version: 2,
      can_revert: true,
      updated_at: '2026-12-20T06:00:00Z',
      rendered_prompt: 'dna',
      dna: {
        version: 2,
        absorption_style: '先事故反例与直观类比，再进机制与代码。',
        voice_and_boundaries: {
          preferred_tone: '直接利落',
          avoid: ['空洞夸奖'],
          visual_preference: '横向对比表',
        },
        recurring_blind_spots: [{ pattern: '混淆窗口扩大与缓存命中', evidence_count: 3, scope: '上下文工程' }],
        study_rhythm: '晚间 21:00–23:00',
        honest_limits: ['仅反映近期记录'],
      },
    },
  })
  memoryApi.updateLearnerDna.mockResolvedValue({ ready: true, job_status: 'ready', item: null })
  memoryApi.revertLearnerDna.mockResolvedValue({ ready: true, job_status: 'ready', item: null })
  memoryApi.refreshLearnerDna.mockResolvedValue({ ready: true, queued: true, job_status: 'pending', item: null })
  coachApi.listCoachInsights.mockResolvedValue({ items: [], last_awakened_at: null, silent_reflection_enabled: true })
  journalApi.listCoachJournals.mockResolvedValue({ items: [], total: 0 })
})

afterEach(async () => {
  await act(async () => {
    root.unmount()
  })
  client.clear()
  host.remove()
})

const sampleMemories: MemoryItem[] = [
  { id: 1, memory_key: 'g1', memory_value: '完成上下文工程第二章', category: 'goal', confidence: 0.9, status: 'active', review_status: 'confirmed' },
  { id: 2, memory_key: 's1', memory_value: '偏好先看具体例子再看定义', category: 'style', confidence: 0.85, status: 'active', review_status: 'confirmed' },
  { id: 3, memory_key: 'w1', memory_value: '长对话容易过早压缩丢失报错栈', category: 'weakness', confidence: 0.85, status: 'active', review_status: 'confirmed' },
  { id: 4, memory_key: 'st1', memory_value: '待确认的新发现', category: 'weakness', confidence: 0.65, status: 'staged', review_status: 'staged' },
]

const sampleConflicts: MemoryConflict[] = [
  {
    fact_key: 'agent_dominant_learning_category',
    candidate_memory_id: 99,
    current_memory_id: 98,
    candidate: {
      id: 901, memory_id: 99, subject: 'user:2', predicate: 'pattern', fact_key: 'agent_dominant_learning_category',
      value: '近期学习行为以 interaction 类为主（5/8）。', valid_from: null, valid_to: null, observed_at: '2026-12-10T12:00:00Z',
      confidence: 0.7, review_status: 'staged', source_event_id: null, source_type: 'learning_event_aggregate',
      source_id: 'events:1-8:category', evidence: [], created_by: 'agent', model_version: null, supersedes_id: null,
      conflicts_with_id: 900, resolution_reason: null, created_at: null,
    },
    current: {
      id: 900, memory_id: 98, subject: 'user:2', predicate: 'pattern', fact_key: 'agent_dominant_learning_category',
      value: '近期学习行为以 interaction 类为主（10/14）。', valid_from: null, valid_to: null, observed_at: '2026-12-01T01:00:00Z',
      confidence: 0.7, review_status: 'confirmed', source_event_id: null, source_type: 'learning_event_aggregate',
      source_id: 'events:1-14:category', evidence: [], created_by: 'agent', model_version: null, supersedes_id: null,
      conflicts_with_id: null, resolution_reason: null, created_at: null,
    },
  },
  {
    fact_key: 'study_pace',
    candidate_memory_id: 10,
    current_memory_id: 9,
    candidate: {
      id: 911, memory_id: 10, subject: 'user:2', predicate: 'style', fact_key: 'study_pace',
      value: '改用 25 分钟短番茄钟', valid_from: null, valid_to: null, observed_at: '2026-12-10T12:00:00Z',
      confidence: 0.8, review_status: 'staged', source_event_id: null, source_type: 'conversation_digest',
      source_id: 'digest:1:study_pace', evidence: [], created_by: 'model', model_version: null, supersedes_id: null,
      conflicts_with_id: 910, resolution_reason: null, created_at: null,
    },
    current: {
      id: 910, memory_id: 9, subject: 'user:2', predicate: 'style', fact_key: 'study_pace',
      value: '习惯 45 分钟长番茄钟', valid_from: null, valid_to: null, observed_at: '2026-12-01T01:00:00Z',
      confidence: 0.8, review_status: 'confirmed', source_event_id: null, source_type: 'auto_policy',
      source_id: 'digest:0:study_pace', evidence: [], created_by: 'auto_policy', model_version: null, supersedes_id: null,
      conflicts_with_id: null, resolution_reason: null, created_at: null,
    },
  },
]

function findBtn(label: string): HTMLButtonElement {
  const match = Array.from(host.querySelectorAll('button')).find(b => b.textContent?.includes(label))
  if (!match) throw new Error(`Button containing "${label}" not found`)
  return match
}

describe('MemoryPage collapsible groups, telemetry conflict filtering, and batch delete', () => {
  it('renders collapsible category sub-headers in active tab and supports collapse/expand all', async () => {
    memoryApi.listMemories.mockResolvedValue(sampleMemories)
    memoryApi.listMemoryConflicts.mockResolvedValue(sampleConflicts)
    memoryApi.batchDeleteMemories.mockResolvedValue({ ok: true, deleted_ids: [1, 2, 3], deleted_count: 3 })

    await act(async () => {
      root.render(
        <MemoryRouter initialEntries={['/memory']}>
          <QueryClientProvider client={client}>
            <TooltipProvider>
              <MemoryPage />
            </TooltipProvider>
          </QueryClientProvider>
        </MemoryRouter>,
      )
    })
    await settle()

    expect(host.textContent).toContain('目标')
    expect(host.textContent).toContain('偏好与风格')
    expect(host.textContent).toContain('薄弱点')
    expect(host.textContent).toContain('完成上下文工程第二章')
    // Only the Decisions tab carries a count badge; active tab omits the compaction panel.
    const tabs = Array.from(host.querySelectorAll<HTMLButtonElement>('[role="tab"]'))
    const tabTexts = tabs.map(t => t.textContent?.trim() ?? '')
    expect(tabTexts.find(t => t.startsWith('已记住'))).toBe('已记住')
    expect(tabTexts.find(t => t.startsWith('需决策'))).toContain('2')
    expect(tabTexts.find(t => t.startsWith('旁观者洞察'))).toBe('旁观者洞察')
    expect(tabTexts.find(t => t.startsWith('手记'))).toBe('手记')
    expect(tabTexts.find(t => t.startsWith('已归档'))).toBe('已归档')
    expect(host.textContent).not.toContain('记忆精简与可逆合并')

    // Collapse the "目标" group independently
    await act(async () => { findBtn('目标').click() })
    await settle()
    expect(host.textContent).not.toContain('完成上下文工程第二章')
    expect(host.textContent).toContain('偏好先看具体例子再看定义')

    // Collapse all, then expand all
    await act(async () => { findBtn('全部收起').click() })
    await settle()
    expect(host.textContent).not.toContain('偏好先看具体例子再看定义')
    expect(host.textContent).not.toContain('长对话容易过早压缩丢失报错栈')

    await act(async () => { findBtn('全部展开').click() })
    await settle()
    expect(host.textContent).toContain('完成上下文工程第二章')
    expect(host.textContent).toContain('长对话容易过早压缩丢失报错栈')

    // Batch select & delete all active items
    await act(async () => { findBtn('批量管理').click() })
    await settle()
    const selectAll = host.querySelector<HTMLButtonElement>('[role="checkbox"]')!
    await act(async () => { selectAll.click() })
    await settle()
    await act(async () => { findBtn('批量删除 (3)').click() })
    await settle()
    const confirmBtn = Array.from(document.body.querySelectorAll('button')).find(
      b => b.textContent?.trim() === '批量删除',
    )!
    await act(async () => { confirmBtn.click() })
    await settle()
    expect(memoryApi.batchDeleteMemories).toHaveBeenCalledWith([1, 2, 3])
  })

  it('filters telemetry conflicts in staged tab and supports batch deleting conflict + staged items', async () => {
    memoryApi.listMemories.mockResolvedValue(sampleMemories)
    memoryApi.listMemoryConflicts.mockResolvedValue(sampleConflicts)
    memoryApi.batchDeleteMemories.mockResolvedValue({ ok: true, deleted_ids: [10, 4], deleted_count: 2 })

    await act(async () => {
      root.render(
        <MemoryRouter initialEntries={['/memory?tab=staged']}>
          <QueryClientProvider client={client}>
            <TooltipProvider>
              <MemoryPage />
            </TooltipProvider>
          </QueryClientProvider>
        </MemoryRouter>,
      )
    })
    await settle()

    // Telemetry conflict must be hidden; genuine conflict + staged item remain visible
    expect(host.textContent).not.toContain('interaction')
    expect(host.textContent).toContain('改用 25 分钟短番茄钟')
    expect(host.textContent).toContain('待确认的新发现')

    await act(async () => { findBtn('批量管理').click() })
    await settle()
    const selectAll = host.querySelector<HTMLButtonElement>('[role="checkbox"]')!
    await act(async () => { selectAll.click() })
    await settle()
    await act(async () => { findBtn('批量删除 (2)').click() })
    await settle()
    const confirmBtn = Array.from(document.body.querySelectorAll('button')).find(
      b => b.textContent?.trim() === '批量删除',
    )!
    await act(async () => { confirmBtn.click() })
    await settle()
    expect(memoryApi.batchDeleteMemories).toHaveBeenCalledWith([10, 4])
  })
})

describe('MemoryPage Option A Learner DNA gating, mental-model shifts, and auto-habit badge', () => {
  it('hides Learner DNA card, manual distill button, and export button when not ready and idle (Option A)', async () => {
    memoryApi.listMemories.mockResolvedValue(sampleMemories)
    memoryApi.listMemoryConflicts.mockResolvedValue([])
    memoryApi.getLearnerDna.mockResolvedValue({
      ready: false,
      eligible: false,
      turn_count: 2,
      min_turns: 8,
      job_status: 'idle',
      item: null,
    })

    await act(async () => {
      root.render(
        <MemoryRouter initialEntries={['/memory']}>
          <QueryClientProvider client={client}>
            <TooltipProvider>
              <MemoryPage />
            </TooltipProvider>
          </QueryClientProvider>
        </MemoryRouter>,
      )
    })
    await settle()

    expect(host.textContent).not.toContain('我的学习 DNA')
    expect(host.textContent).not.toContain('立即提纯')
    expect(host.textContent).not.toContain('待提纯')
    expect(host.textContent).not.toContain('导出学习 DNA')
  })

  it('shows quiet background distillation status card without manual refresh or export buttons when running', async () => {
    memoryApi.listMemories.mockResolvedValue(sampleMemories)
    memoryApi.listMemoryConflicts.mockResolvedValue([])
    memoryApi.getLearnerDna.mockResolvedValue({
      ready: false,
      eligible: true,
      turn_count: 10,
      min_turns: 8,
      job_status: 'running',
      item: null,
    })

    await act(async () => {
      root.render(
        <MemoryRouter initialEntries={['/memory']}>
          <QueryClientProvider client={client}>
            <TooltipProvider>
              <MemoryPage />
            </TooltipProvider>
          </QueryClientProvider>
        </MemoryRouter>,
      )
    })
    await settle()

    expect(host.textContent).toContain('我的学习 DNA')
    expect(host.textContent).toContain('提纯中…')
    expect(host.textContent).not.toContain('立即提纯')
    expect(host.textContent).not.toContain('重新提纯')
    expect(host.textContent).not.toContain('导出学习 DNA')
  })

  it('renders ready Learner DNA with refresh/export controls and mental_model_shifts inside expanded details', async () => {
    memoryApi.listMemories.mockResolvedValue(sampleMemories)
    memoryApi.listMemoryConflicts.mockResolvedValue([])
    memoryApi.getLearnerDna.mockResolvedValue({
      ready: true,
      eligible: true,
      turn_count: 14,
      min_turns: 8,
      job_status: 'ready',
      item: {
        memory_id: 999,
        version: 3,
        can_revert: true,
        updated_at: '2026-12-26T03:00:00Z',
        rendered_prompt: 'dna',
        dna: {
          version: 3,
          absorption_style: '先事故反例与直观类比，再进机制与代码。',
          voice_and_boundaries: {
            preferred_tone: '直接利落',
            avoid: ['空洞夸奖'],
            visual_preference: '横向对比表',
          },
          recurring_blind_spots: [{ pattern: '混淆窗口扩大与缓存命中', evidence_count: 3, scope: '上下文工程' }],
          mental_model_shifts: [
            {
              current_habit: '倾向先套经验模板直接下结论',
              gentle_shift: '先用边界反例检验前提假设再收敛结论',
              scope: '系统设计',
            },
          ],
          study_rhythm: '晚间 21:00–23:00',
          honest_limits: ['仅反映近期记录'],
        },
      },
    })

    await act(async () => {
      root.render(
        <MemoryRouter initialEntries={['/memory']}>
          <QueryClientProvider client={client}>
            <TooltipProvider>
              <MemoryPage />
            </TooltipProvider>
          </QueryClientProvider>
        </MemoryRouter>,
      )
    })
    await settle()

    expect(host.textContent).toContain('我的学习 DNA')
    expect(host.textContent).toContain('重新提纯')
    expect(host.textContent).not.toContain('立即提纯')
    expect(host.textContent).toContain('导出学习 DNA')

    await act(async () => { findBtn('查看详情').click() })
    await settle()

    expect(host.textContent).toContain('思维模型潜移默化升级')
    expect(host.textContent).toContain('倾向先套经验模板直接下结论')
    expect(host.textContent).toContain('系统设计')
    expect(host.textContent).toContain('先用边界反例检验前提假设再收敛结论')
  })

  it('shows cross-chapter auto-habit badge only on active non-episodic auto-confirmed style/habit/preference memories', async () => {
    const habitMemories: MemoryItem[] = [
      {
        id: 21,
        memory_key: 'style_auto',
        memory_value: '先给反例再讲正式定义',
        category: 'style',
        confidence: 0.9,
        status: 'active',
        review_status: 'confirmed',
        confirmed_by: 'auto',
        memory_type: 'semantic',
      },
      {
        id: 22,
        memory_key: 'style_episodic',
        memory_value: '仅本次对话临时要求简洁回复',
        category: 'style',
        confidence: 0.85,
        status: 'active',
        review_status: 'confirmed',
        confirmed_by: 'auto',
        memory_type: 'episodic',
      },
      {
        id: 23,
        memory_key: 'style_user',
        memory_value: '手动确认的表格对比偏好',
        category: 'style',
        confidence: 0.92,
        status: 'active',
        review_status: 'confirmed',
        confirmed_by: 'user',
      },
      {
        id: 24,
        memory_key: 'goal_auto',
        memory_value: '本周完成第四章',
        category: 'goal',
        confidence: 0.9,
        status: 'active',
        review_status: 'confirmed',
        confirmed_by: 'auto',
      },
    ]
    memoryApi.listMemories.mockResolvedValue(habitMemories)
    memoryApi.listMemoryConflicts.mockResolvedValue([])

    await act(async () => {
      root.render(
        <MemoryRouter initialEntries={['/memory']}>
          <QueryClientProvider client={client}>
            <TooltipProvider>
              <MemoryPage />
            </TooltipProvider>
          </QueryClientProvider>
        </MemoryRouter>,
      )
    })
    await settle()

    const listItems = Array.from(host.querySelectorAll('li'))
    const autoStyleLi = listItems.find(li => li.textContent?.includes('先给反例再讲正式定义'))
    const episodicStyleLi = listItems.find(li => li.textContent?.includes('仅本次对话临时要求简洁回复'))
    const userStyleLi = listItems.find(li => li.textContent?.includes('手动确认的表格对比偏好'))
    const autoGoalLi = listItems.find(li => li.textContent?.includes('本周完成第四章'))

    expect(autoStyleLi?.textContent).toContain('跨章自动沿用')
    expect(episodicStyleLi?.textContent).not.toContain('跨章自动沿用')
    expect(userStyleLi?.textContent).not.toContain('跨章自动沿用')
    expect(autoGoalLi?.textContent).not.toContain('跨章自动沿用')
  })
})
