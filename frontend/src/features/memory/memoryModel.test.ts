import { describe, expect, it } from 'vitest'
import type { MemoryConflict, MemoryDeclaration, MemoryItem } from '../../services/memoryApi'
import { useLocaleStore } from '../../i18n'
import {
  STATE_META,
  categoryLabel,
  confidenceLabel,
  evidenceLines,
  groupMemories,
  isUserFacing,
  readableMemoryValue,
  stagedWithoutConflicts,
  stateOf,
  sourceLabel,
  timeline,
  viewOf,
} from './memoryModel'

function mem(p: Partial<MemoryItem> & { id: number }): MemoryItem {
  return { memory_key: `k${p.id}`, memory_value: `v${p.id}`, category: 'style', confidence: 0.8, status: 'active', review_status: 'confirmed', ...p }
}

describe('state and visibility', () => {
  it('derives a single state from status and review status', () => {
    expect(stateOf({ status: 'active', review_status: 'confirmed' })).toBe('active')
    expect(stateOf({ status: 'staged', review_status: 'staged' })).toBe('staged')
    expect(stateOf({ status: 'active', review_status: 'inaccurate' })).toBe('ignored')
    expect(stateOf({ status: 'expired', review_status: 'confirmed' })).toBe('expired')
    expect(stateOf({ status: 'merged', review_status: 'merged' })).toBe('merged')
    expect(STATE_META.merged.label).toBe('已合并')
    expect(viewOf(mem({ id: 1, status: 'superseded' }))).toBe('archive')
    expect(viewOf(mem({ id: 2, status: 'merged' }))).toBe('archive')
    expect(sourceLabel('memory_compaction')).toBe('记忆精简合并')
  })
  it('hides system rows and the aggregate profile', () => {
    expect(isUserFacing({ category: 'system', memory_type: 'semantic', memory_key: 'x' })).toBe(false)
    expect(isUserFacing({ category: 'system', memory_type: 'profile', memory_key: 'agent_learning_profile' })).toBe(false)
    expect(isUserFacing({ category: 'coach_feedback', memory_type: 'episodic', memory_key: 'coach_feedback_1' })).toBe(false)
    expect(isUserFacing({ category: 'goal', memory_type: 'semantic', memory_key: 'demo_goal' })).toBe(true)
    for (const memory_key of ['agent_recent_learning_activity', 'agent_dominant_learning_category', 'agent_time_investment_pattern']) {
      expect(isUserFacing({ category: 'pattern', memory_type: 'semantic', memory_key })).toBe(false)
    }
    expect(isUserFacing({ category: 'pattern', memory_type: 'semantic', memory_key: 'user_actual_study_habit' })).toBe(true)
  })
})

describe('structured Agent feedback is readable but original data stays intact', () => {
  it('shows a real accepted minimum-plan feedback as a normal sentence, not JSON fields', () => {
    const raw = JSON.stringify({
      action_id: 'make_today_minimum_plan', action_type: 'plan',
      topic: 'AI 应用开发求职学习路线 V1 (JH 驱动)', outcome: 'accepted',
      notes: '已创建任务：完成今日最小行动', recorded_at: '2026-11-13T23:30:29Z',
    })
    const row = mem({ id: 8, category: 'agent_feedback', memory_key: 'agent_feedback_2026-11-13_1', memory_value: raw })
    const display = readableMemoryValue(row)
    expect(display).toContain('制定今日最小行动计划')
    expect(display).toContain('已采纳')
    expect(display).toContain('已创建任务')
    expect(display).not.toContain('action_id')
    expect(display).not.toContain('recorded_at')
    expect(row.memory_value).toBe(raw)
  })
  it('actually localizes Agent feedback to English when the user switches language', () => {
    const row = mem({id: 12, category: 'agent_feedback', memory_key: 'agent_feedback_en',
      memory_value: '{"action_id":"make_today_minimum_plan","outcome":"accepted"}' })
    const previous = useLocaleStore.getState().locale
    try {
      useLocaleStore.getState().setLocale('en-US')
      expect(readableMemoryValue(row)).toBe('Feedback on coach suggestion "Make a minimal plan for today": Accepted.')
      expect(categoryLabel('agent_feedback')).toBe('Coach suggestion feedback (individual events)')
    } finally { useLocaleStore.getState().setLocale(previous) }
  })
  it('describes sparse feedback without inventing absent details, and leaves normal memories unchanged', () => {
    const sparse = mem({ id: 9, category: 'agent_feedback', memory_key: 'agent_feedback_old',
      memory_value: '{"action_id":"make_today_minimum_plan","outcome":"accepted"}' })
    expect(readableMemoryValue(sparse)).toBe('对教练建议「制定今日最小行动计划」的反馈：已采纳。')
    const normal = mem({ id: 10, category: 'goal', memory_value: '我正在学习 RAG 评测' })
    expect(readableMemoryValue(normal)).toBe(normal.memory_value)
    const invalid = mem({ id: 11, category: 'agent_feedback', memory_key: 'agent_feedback_bad', memory_value: '手动写下的感受' })
    expect(readableMemoryValue(invalid)).toBe('手动写下的感受')
  })
})

describe('groupMemories', () => {
  it('orders groups meaningfully and merges synonymous categories', () => {
    const groups = groupMemories([
      mem({ id: 1, category: 'pattern' }),
      mem({ id: 2, category: 'goal' }),
      mem({ id: 3, category: 'preference' }),
      mem({ id: 4, category: 'style', is_locked: 1, confidence: 0.5 }),
    ])
    expect(groups.map(g => g.label)).toEqual(['目标', '偏好与风格', '学习规律'])
    expect(groups[1].items.map(m => m.id)).toEqual([4, 3])
  })
  it('labels unknown categories as other', () => {
    expect(categoryLabel('whatever')).toBe('其他')
  })
})

describe('stagedWithoutConflicts', () => {
  it('does not repeat candidates already shown in a conflict', () => {
    const items = [mem({ id: 1, status: 'staged', review_status: 'staged' }), mem({ id: 2, status: 'staged', review_status: 'staged' })]
    const conflicts = [{ candidate_memory_id: 2 } as MemoryConflict]
    expect(stagedWithoutConflicts(items, conflicts).map(m => m.id)).toEqual([1])
  })
})

describe('provenance helpers', () => {
  it('labels a ChatGPT checkpoint as a readable learning summary', () => {
    expect(sourceLabel('chatgpt_checkpoint')).toBe('ChatGPT 学习摘要')
    expect(sourceLabel('conversation')).toBe('对话')
    expect(sourceLabel('future_source')).toBe('future_source')
  })
  it('describes confidence in words', () => {
    expect(confidenceLabel(0.9)).toBe('很有把握')
    expect(confidenceLabel(0.7)).toBe('比较有把握')
    expect(confidenceLabel(0.2)).toBe('把握不大')
  })
  it('turns aggregate evidence into readable lines', () => {
    expect(evidenceLines([{ kind: 'aggregate', event_type: 'pomodoro.started', duration_seconds: 1500 }])).toEqual(['开始专注累计 25 分钟'])
    expect(evidenceLines([{ kind: 'aggregate', category: 'practice', count: 2 }])).toEqual(['练习活动 2 次'])
    expect(evidenceLines([{ kind: 'aggregate', top_event_type: 'coach.nudge.created', event_count: 6 }])).toEqual(['近期记录 6 条，最多的是教练提醒'])
    expect(evidenceLines('直接引用')).toEqual(['直接引用'])
    expect(evidenceLines(null)).toEqual([])
  })
  it('orders declarations newest first', () => {
    const d = (id: number, at: string) => ({ id, observed_at: at, created_at: at }) as MemoryDeclaration
    expect(timeline([d(1, '2026-09-01'), d(2, '2026-09-20'), d(3, '2026-09-10')]).map(x => x.id)).toEqual([2, 3, 1])
  })
})
