import type { ProgressMaterialItem } from '../../services/learningApi'
import type { Tone } from '../../ui'

/*
 * Pure helpers for the progress engine: the weight model behind the overall
 * figure, the per-material breakdown rows and label mappings.
 */

export interface Weights {
  chapter: number
  quiz: number
  wrong: number
  output: number
}

export const DEFAULT_WEIGHTS: Weights = { chapter: 0.4, quiz: 0.25, wrong: 0.2, output: 0.15 }

export const WEIGHT_FIELDS: Array<{ key: keyof Weights; label: string }> = [
  { key: 'chapter', label: '章节掌握' },
  { key: 'quiz', label: '做题正确率' },
  { key: 'wrong', label: '错题与任务进度' },
  { key: 'output', label: '输出质量' },
]

/** Scale weights so they sum to 1 (two decimals); all-zero weights stay as they are. */
export function normalizeWeights(w: Weights): Weights {
  const total = w.chapter + w.quiz + w.wrong + w.output
  if (total <= 0) return w
  return {
    chapter: Number((w.chapter / total).toFixed(2)),
    quiz: Number((w.quiz / total).toFixed(2)),
    wrong: Number((w.wrong / total).toFixed(2)),
    output: Number((w.output / total).toFixed(2)),
  }
}

export function sameWeights(a: Weights, b: Weights): boolean {
  return WEIGHT_FIELDS.every(({ key }) => a[key] === b[key])
}

export const pct = (v: number | null | undefined) => Math.round(Math.min(Math.max(Number(v) || 0, 0), 100))

/** The breakdown rows shown under each material, in reading order. */
export const METRICS: Array<{ key: keyof ProgressMaterialItem; label: string }> = [
  { key: 'chapter_progress', label: '章节掌握' },
  { key: 'chapter_completion', label: '章节完成率' },
  { key: 'practice_correct_rate', label: '做题正确率' },
  { key: 'question_type_coverage', label: '题型覆盖' },
  { key: 'wrong_fix_rate', label: '错题标记为已掌握的比例' },
  { key: 'task_execution_quality', label: '任务执行质量' },
  { key: 'output_quality', label: '输出质量' },
]

export const PRIORITY_META: Record<string, { label: string; tone: Tone }> = {
  unverified: { label: '待验证', tone: 'neutral' },
  high: { label: '优先', tone: 'danger' },
  medium: { label: '其次', tone: 'warning' },
  low: { label: '可缓', tone: 'success' },
}

export const SOURCE_LABEL: Record<string, string> = {
  ai: 'AI 判定',
  manual: '手动标记',
}

export type ReplanMode = 'balanced' | 'weak_first' | 'output_first'

export const REPLAN_MODES: Array<{ value: ReplanMode; title: string; description: string }> = [
  { value: 'balanced', title: '均衡', description: '按原有优先级把任务均匀排进接下来几天。' },
  { value: 'weak_first', title: '薄弱优先', description: '掌握度低、错题多的章节先安排。' },
  { value: 'output_first', title: '输出优先', description: '先安排讲解、总结这类需要输出的任务。' },
]

export interface Chapter {
  title: string
  keyPoints: string[]
  questionTypes: string[]
}

/** AI-extracted textbook structure, tolerant of partial payloads. */
export function chaptersOf(structure: unknown): Chapter[] {
  const raw = (structure as { chapters?: unknown } | null)?.chapters
  if (!Array.isArray(raw)) return []
  const list = (v: unknown) => (Array.isArray(v) ? v.map(x => String(x).trim()).filter(Boolean) : [])
  return raw
    .filter((c): c is Record<string, unknown> => Boolean(c) && typeof c === 'object')
    .map(c => ({ title: String(c.title ?? '').trim() || '未命名章节', keyPoints: list(c.key_points), questionTypes: list(c.question_types) }))
}
