import { describe, expect, it } from 'vitest'
import type { CoachMetacognitiveInsight, CoachNudge } from '../../services/coachApi'
import { localDay } from '../../lib/dates'
import { todayCoachInsight, todayCoachSuggestion } from './CoachSuggestion'

const NOW = new Date(2026, 10, 13, 14, 30)
const today = localDay(NOW)

function nudge(overrides: Partial<CoachNudge> = {}): CoachNudge {
  return {
    id: 'cn_1', skill_id: 'learning_priority', status: 'pending',
    title: '学习建议', body: '今天先做两道练习题。',
    suggested_action: { type: 'open_route', route: '/review' },
    priority: 'medium', channel: 'agent_panel', requires_confirmation: false,
    explainability: { proactive: { window_key: 'midday' } },
    created_at: NOW.toISOString(),
    expires_at: new Date(NOW.valueOf() + 60_000).toISOString(),
    ...overrides,
  } as CoachNudge
}

describe('Today proactive coach suggestion', () => {
  it('selects the first still actionable proactive nudge from today', () => {
    const good = nudge()
    expect(todayCoachSuggestion([nudge({ status: 'dismissed' }), good], today, NOW)?.id).toBe(good.id)
    expect(todayCoachSuggestion([nudge({ status: 'shown' })], today, NOW)?.status).toBe('shown')
  })

  it('excludes ordinary reactive suggestions, dismissed and expired messages', () => {
    expect(todayCoachSuggestion([nudge({ explainability: {} })], today, NOW)).toBeNull()
    expect(todayCoachSuggestion([nudge({ status: 'completed' })], today, NOW)).toBeNull()
    expect(todayCoachSuggestion([nudge({ expires_at: new Date(NOW.valueOf() - 1).toISOString() })], today, NOW)).toBeNull()
  })

  it('never leaks yesterday\'s or next-day suggestions into today', () => {
    const yesterday = new Date(NOW.valueOf() - 86_400_000)
    expect(todayCoachSuggestion([nudge({ created_at: yesterday.toISOString() })], today, NOW)).toBeNull()
    const tomorrow = new Date(NOW.valueOf() + 86_400_000)
    expect(todayCoachSuggestion([nudge({ created_at: tomorrow.toISOString() })], today, NOW)).toBeNull()
  })

  it('excludes silent_prep nudges so today stays focused on L3/L4', () => {
    const silentByChannel = nudge({ id: 'cn_silent_1', channel: 'silent_prep' })
    const silentByMode = nudge({
      id: 'cn_silent_2',
      explainability: { delivery_mode: 'silent_prep', proactive: { window_key: 'midday' } },
    })
    const active = nudge({ id: 'cn_real' })
    expect(todayCoachSuggestion([silentByChannel, silentByMode], today, NOW)).toBeNull()
    expect(todayCoachSuggestion([silentByChannel, silentByMode, active], today, NOW)?.id).toBe('cn_real')
  })

  it('preserves full Chinese starter_prompt over truncated route column', async () => {
    const { coachNudgeRoute } = await import('../../app/coachRoutes')
    const longStarter = '我想接着聊聊：为什么 InnoDB 二级索引只存主键而不是整行数据？结合我上周卡住的 B+ 树节点分裂帮我完整理一遍。'
    const resolved = coachNudgeRoute(nudge({
      route: '/?ask=%E6%88%91%E6%83%B3%E6%8E%A5%E7%9D%80',
      suggested_action: {
        type: 'open_coach_prompt',
        starter_prompt: longStarter,
        context: 'InnoDB 二级索引',
        route: '/?ask=%E6%88%91%E6%83%B3%E6%8E%A5%E7%9D%80',
      },
    }))
    expect(resolved).not.toBeNull()
    const parsed = new URL(resolved!, 'http://localhost')
    expect(parsed.pathname).toBe('/')
    expect(parsed.searchParams.get('ask')).toBe(longStarter)
    expect(parsed.searchParams.get('context')).toBe('InnoDB 二级索引')
  })

  it('fails closed on invalid server timestamps', () => {
    expect(todayCoachSuggestion([nudge({ created_at: 'not-a-date' })], today, NOW)).toBeNull()
    expect(todayCoachSuggestion([nudge({ expires_at: 'not-a-date' })], today, NOW)).toBeNull()
  })

  it('selects the first active non-expired metacognitive insight', () => {
    const base: CoachMetacognitiveInsight = {
      id: 'ci_1',
      pattern_type: 'passive_input_illusion',
      pattern_label: '输入多于输出',
      severity: 'gentle',
      title: '最近看资料多，独立复述偏少',
      observation: '连续 3 次学习都完成了阅读，但没有做复述检验。',
      reflection_question: '下一轮学习结束前，你愿意先用自己的话讲清哪一个核心概念？',
      quick_replies: ['我先试着口述 B+ 树', '给我出一道小测'],
      evidence_refs: [],
      delivery_mode: 'silent_board',
      status: 'pending',
      created_at: NOW.toISOString(),
      expires_at: new Date(NOW.valueOf() + 60_000).toISOString(),
    }
    expect(todayCoachInsight([
      { ...base, id: 'ci_done', status: 'discussed' },
      { ...base, id: 'ci_expired', expires_at: new Date(NOW.valueOf() - 1000).toISOString() },
      base,
    ], NOW)?.id).toBe('ci_1')
    expect(todayCoachInsight([{ ...base, status: 'dismissed' }], NOW)).toBeNull()
    expect(todayCoachInsight(null, NOW)).toBeNull()
  })
})
