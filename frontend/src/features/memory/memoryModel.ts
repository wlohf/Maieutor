import type { MemoryConflict, MemoryDeclaration, MemoryItem } from '../../services/memoryApi'
import { getLocale, tr, trf } from '../../i18n'

/*
 * View model for 长期记忆. The ledger groups what the coach believes about the
 * learner by kind, separates what is in force from what awaits review, and
 * keeps machine rows (system flags, the aggregate profile) out of the list.
 */

export type MemoryState = 'active' | 'staged' | 'ignored' | 'expired' | 'superseded' | 'merged'

export const CATEGORY_META: Record<string, { label: string; order: number }> = {
  goal: { label: '目标', order: 0 },
  style: { label: '偏好与风格', order: 1 },
  weakness: { label: '薄弱点', order: 2 },
  misconception: { label: '易错理解', order: 3 },
  pattern: { label: '学习规律', order: 4 },
  study: { label: '学习习惯', order: 5 },
  practice: { label: '练习', order: 6 },
  review: { label: '复习', order: 7 },
  note_signal: { label: '笔记线索', order: 8 },
  association_evidence: { label: '知识关联', order: 9 },
  agent_feedback: { label: '教练建议反馈（单次记录）', order: 10 },
  coach_feedback: { label: '对教练的反馈', order: 10 },
  preference: { label: '偏好与风格', order: 1 },
}

export function categoryLabel(category: string | null | undefined): string {
  return tr((category && CATEGORY_META[category]?.label) || '其他')
}

/** These per-batch activity counters are operational summaries, not durable user facts. */
export const ACTIVITY_SUMMARY_KEYS = [
  'agent_recent_learning_activity',
  'agent_dominant_learning_category',
  'agent_time_investment_pattern',
] as const
const ACTIVITY_SUMMARIES = new Set<string>(ACTIVITY_SUMMARY_KEYS)

/** Keep past telemetry rows intact for provenance, but do not mislabel them as long-term facts. */
export function isUserFacing(m: Pick<MemoryItem, 'category' | 'memory_type' | 'memory_key'>): boolean {
  if (m.category === 'system' || m.category === 'coach_feedback') return false
  if (m.memory_type === 'profile') return false
  if (ACTIVITY_SUMMARIES.has(m.memory_key)) return false
  return !m.memory_key.startsWith('agent_learning_profile')
}

export function isUserFacingConflict(c: Pick<MemoryConflict, 'fact_key' | 'candidate'>): boolean {
  return isUserFacing({
    category: c.candidate?.predicate ?? 'pattern',
    memory_type: 'semantic',
    memory_key: c.fact_key,
  })
}

/** The Agent retains structured feedback for routing, but the learner sees a readable record. */
export function readableMemoryValue(m: Pick<MemoryItem, 'memory_key' | 'memory_value' | 'category'>): string {
  const original = m.memory_value
  if (m.category !== 'agent_feedback' || !m.memory_key.startsWith('agent_feedback_')) return original
  let payload: Record<string, unknown>
  try {
    const parsed: unknown = JSON.parse(original)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return original
    payload = parsed as Record<string, unknown>
  } catch { return original }
  if (typeof payload.action_id !== 'string' || typeof payload.outcome !== 'string') return original

  const actionNames: Record<string, string> = {
    make_today_minimum_plan: '制定今日最小行动计划',
    review_due: '复习提醒',
    maintain_rhythm: '保持学习节奏',
  }
  const outcomeNames: Record<string, string> = {
    accepted: '已采纳', completed: '已完成', dismissed: '已拒绝',
    rejected: '已拒绝', later: '稍后处理', snoozed: '稍后处理',
  }
  const action = tr(actionNames[payload.action_id] ?? '学习建议')
  const topic = typeof payload.topic === 'string' && payload.topic.trim()
    ? payload.topic.trim()
    : typeof payload.knowledge_point === 'string' ? payload.knowledge_point.trim() : ''
  const outcome = tr(outcomeNames[payload.outcome] ?? '已记录反馈')
  const notes = typeof payload.notes === 'string' ? payload.notes.trim() : ''
  const reason = typeof payload.reason_label === 'string' ? payload.reason_label.trim() : ''
  const parts = [trf('对教练建议「{0}」的反馈：{1}', [action, outcome])]
  if (topic) parts.push(trf('关联主题：{0}', [topic]))
  if (reason) parts.push(trf('原因：{0}', [reason]))
  if (notes) parts.push(trf('备注：{0}', [notes]))
  const sep = getLocale() === 'en-US' ? '. ' : '。'
  return `${parts.join(sep)}${getLocale() === 'en-US' ? '.' : '。'}`
}

export function stateOf(m: Pick<MemoryItem, 'status' | 'review_status'>): MemoryState {
  if (m.review_status === 'staged' || m.status === 'staged') return 'staged'
  if (m.status === 'merged' || m.review_status === 'merged') return 'merged'
  if (m.status === 'ignored' || m.review_status === 'ignored' || m.review_status === 'inaccurate') return 'ignored'
  if (m.status === 'expired' || m.review_status === 'expired') return 'expired'
  if (m.status === 'superseded' || m.review_status === 'superseded') return 'superseded'
  return 'active'
}

export const STATE_META: Record<MemoryState, { label: string; tone: 'success' | 'evidence' | 'neutral' | 'warning' }> = {
  active: { label: '生效中', tone: 'success' },
  staged: { label: '待你确认', tone: 'evidence' },
  ignored: { label: '已忽略', tone: 'neutral' },
  expired: { label: '已过期', tone: 'warning' },
  superseded: { label: '已被取代', tone: 'neutral' },
  merged: { label: '已合并', tone: 'neutral' },
}

export type MemoryView = 'active' | 'staged' | 'insights' | 'journal' | 'archive'

export function viewOf(m: MemoryItem): MemoryView {
  const st = stateOf(m)
  if (st === 'active') return 'active'
  if (st === 'staged') return 'staged'
  return 'archive'
}

export interface MemoryGroup {
  category: string
  label: string
  items: MemoryItem[]
}

/** Group by category (in a stable, meaningful order), locked items first. */
export function groupMemories(items: MemoryItem[]): MemoryGroup[] {
  const byLabel = new Map<string, MemoryGroup>()
  for (const m of items) {
    const label = categoryLabel(m.category)
    const g = byLabel.get(label)
    if (g) g.items.push(m)
    else byLabel.set(label, { category: m.category, label, items: [m] })
  }
  const order = (g: MemoryGroup) => CATEGORY_META[g.category]?.order ?? 99
  return [...byLabel.values()]
    .map(g => ({
      ...g,
      items: g.items.slice().sort((a, b) => (b.is_locked ?? 0) - (a.is_locked ?? 0) || (b.confidence ?? 0) - (a.confidence ?? 0) || b.id - a.id),
    }))
    .sort((a, b) => order(a) - order(b) || a.label.localeCompare(b.label, 'zh-CN'))
}

/** Candidates that are already shown as part of a conflict are not repeated. */
export function stagedWithoutConflicts(items: MemoryItem[], conflicts: MemoryConflict[]): MemoryItem[] {
  const inConflict = new Set(conflicts.map(c => c.candidate_memory_id))
  return items.filter(m => stateOf(m) === 'staged' && !inConflict.has(m.id))
}

export function confidenceLabel(c: number | null | undefined): string {
  const v = Number(c ?? 0)
  if (v >= 0.85) return '很有把握'
  if (v >= 0.65) return '比较有把握'
  if (v >= 0.4) return '推测'
  return '把握不大'
}

/* ---------------- Provenance ---------------- */

const CREATOR: Record<string, string> = { user: '你', model: '对话提炼', agent: '教练', system: '系统' }

export function creatorLabel(createdBy: string | null | undefined): string {
  return (createdBy && CREATOR[createdBy]) || createdBy || '未知'
}

const SOURCE: Record<string, string> = {
  learning_event_aggregate: '学习记录汇总',
  learning_event: '学习活动记录',
  conversation: '对话',
  chatgpt_checkpoint: 'ChatGPT 学习摘要',
  chat: '对话',
  note: '笔记',
  wrong_question: '错题',
  review: '复习',
  pomodoro: '专注记录',
  manual: '手动填写',
  memory_compaction: '记忆精简合并',
  agent_feedback: '你对建议的反馈',
  showcase_seed: '示例数据',
  demo_seed: '示例数据',
}

export function sourceLabel(sourceType: string | null | undefined): string {
  if (!sourceType) return '早期记录'
  return tr(SOURCE[sourceType] ?? sourceType)
}

const EVENT_LABELS: Record<string, string> = {
  'pomodoro.started': '开始专注',
  'pomodoro.completed': '完成专注',
  'pomodoro.interrupted': '中断专注',
  pomodoro_complete: '完成专注',
  'coach.nudge.created': '教练提醒',
  'coach.nudge.shown': '展示教练提醒',
  'coach.nudge.expired': '教练提醒过期',
  'coach.nudge.snoozed': '延后教练提醒',
  'ai.question.asked': '向教练提问',
  'review.scheduled': '安排复习',
  'review.completed': '完成复习',
  'agent.action_feedback': '教练建议反馈',
  'agent.feedback': '教练建议反馈',
  'goal.created': '创建目标',
  'goal.updated': '更新目标',
  'note.created': '创建笔记',
  'note.updated': '更新笔记',
  note_created: '创建笔记',
  'practice.answered': '练习作答',
  'question.wrong': '记录错题',
  material_uploaded: '上传资料',
}
const LEARNING_CATEGORIES: Record<string, string> = {
  interaction: '互动', study: '学习', practice: '练习',
  review: '复习', planning: '计划', feedback: '反馈',
}

/** Readable lines from a declaration's evidence payload; unknown events stay traceable. */
export function evidenceLines(evidence: unknown): string[] {
  if (!evidence) return []
  const list = Array.isArray(evidence) ? evidence : [evidence]
  return list
    .map(e => {
      if (typeof e === 'string') return e
      if (e && typeof e === 'object') {
        const o = e as Record<string, unknown>
        if (typeof o.excerpt === 'string') return o.excerpt
        if (typeof o.text === 'string') return o.text
        if (o.kind === 'aggregate') {
          if (typeof o.event_type === 'string' && typeof o.duration_seconds === 'number')
            return trf('{0}累计 {1} 分钟', [tr(EVENT_LABELS[o.event_type] ?? '学习活动'), Math.round(o.duration_seconds / 60)])
          if (typeof o.category === 'string' && typeof o.count === 'number')
            return trf('{0}活动 {1} 次', [tr(LEARNING_CATEGORIES[o.category] ?? '学习'), o.count])
          if (typeof o.top_event_type === 'string' && typeof o.event_count === 'number')
            return trf('近期记录 {0} 条，最多的是{1}', [o.event_count, tr(EVENT_LABELS[o.top_event_type] ?? '学习活动')])
        }
        if (typeof o.event_type === 'string' && typeof o.event_id === 'number')
          return trf('{0}（事件 #{1}）', [tr(EVENT_LABELS[o.event_type] ?? '学习活动'), o.event_id])
        return Object.entries(o)
          .filter(([k]) => k !== 'kind')
          .map(([k, v]) => `${k}: ${typeof v === 'object' ? JSON.stringify(v) : String(v)}`)
          .join(' · ')
      }
      return String(e)
    })
    .filter(Boolean)
    .slice(0, 6)
}

/** Declarations newest first, so the history reads as a timeline. */
export function timeline(declarations: MemoryDeclaration[]): MemoryDeclaration[] {
  return declarations
    .slice()
    .sort((a, b) => (b.observed_at ?? b.created_at ?? '').localeCompare(a.observed_at ?? a.created_at ?? '') || b.id - a.id)
}
