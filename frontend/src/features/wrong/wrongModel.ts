import type { WrongQuestionItem } from '../../services/wrongQuestionApi'
import { localDay, toLocalDay } from '../../lib/dates'

/*
 * View model for 错题本: labels, filtering, ordering and "is it due" rules.
 * Pure functions only, so the page stays thin and this stays testable.
 */

export type MasteryStatus = 'not_mastered' | 'partial' | 'mastered'
export type StatusFilter = 'all' | MasteryStatus
export type ConsolidationStage =
  | 'unpracticed'
  | 'practiced'
  | 'consolidating'
  | 'awaiting_verification'
  | 'verified_passed'
  | 'needs_recheck'
export type ConsolidationFilter = 'all' | ConsolidationStage
export type SortKey = 'recent' | 'due' | 'wrong'

export interface WrongQuestionProgressFields {
  practice_count?: number | null
  consolidation_stage?: ConsolidationStage | string | null
  progress_summary?: string | null
  verified_attempts?: number | null
  verified_pass_count?: number | null
  latest_verified_outcome?: 'passed' | 'failed' | 'none' | string | null
  latest_verified_passed?: boolean | null
  manual_status?: MasteryStatus | string | null
  manual_source?: string | null
  manual_status_is_not_verification?: boolean | null
}

export type WrongQuestionWithProgress = WrongQuestionItem & WrongQuestionProgressFields

export const STATUS_META: Record<MasteryStatus, { label: string; tone: 'danger' | 'warning' | 'success'; color: string }> = {
  not_mastered: { label: '未掌握', tone: 'danger', color: 'var(--mx-danger)' },
  partial: { label: '部分掌握', tone: 'warning', color: 'var(--mx-warning)' },
  mastered: { label: '已掌握', tone: 'success', color: 'var(--mx-success)' },
}

export const STATUS_ORDER: MasteryStatus[] = ['not_mastered', 'partial', 'mastered']

export const CONSOLIDATION_META: Record<
  ConsolidationStage,
  { label: string; tone: 'muted' | 'info' | 'warning' | 'success' | 'danger'; color: string }
> = {
  unpracticed: { label: '未练习', tone: 'muted', color: 'var(--mx-text-3, var(--mx-text-2))' },
  practiced: { label: '已练习', tone: 'info', color: 'var(--mx-evidence, var(--mx-text-2))' },
  consolidating: { label: '巩固中', tone: 'warning', color: 'var(--mx-warning)' },
  awaiting_verification: { label: '待独立验证', tone: 'warning', color: 'var(--mx-warning)' },
  verified_passed: { label: '本次独立通过', tone: 'success', color: 'var(--mx-success)' },
  needs_recheck: { label: '后续需复核', tone: 'danger', color: 'var(--mx-danger)' },
}

export const CONSOLIDATION_ORDER: ConsolidationStage[] = [
  'needs_recheck',
  'awaiting_verification',
  'consolidating',
  'practiced',
  'unpracticed',
  'verified_passed',
]

export const QUESTION_TYPES: Array<{ value: string; label: string }> = [
  { value: 'short_answer', label: '简答题' },
  { value: 'choice', label: '选择题' },
  { value: 'fill_blank', label: '填空题' },
  { value: 'essay', label: '论述题' },
]

export const ERROR_TYPES: readonly string[] = [
  '概念混淆',
  '边界遗漏',
  '推导疏忽',
  '迁移卡壳',
  '记忆盲区',
]

export const SORTS: Array<{ value: SortKey; label: string }> = [
  { value: 'due', label: '按复习时间' },
  { value: 'recent', label: '最近错的' },
  { value: 'wrong', label: '错得最多' },
]

export function statusOf(item: Pick<WrongQuestionItem, 'mastery_status'>): MasteryStatus {
  return item.mastery_status in STATUS_META ? item.mastery_status : 'not_mastered'
}

export function practiceCountOf(item: WrongQuestionWithProgress): number {
  const raw = item.practice_count ?? item.review_count ?? 0
  return Number.isFinite(Number(raw)) ? Math.max(0, Math.floor(Number(raw))) : 0
}

export function consolidationStageOf(item: WrongQuestionWithProgress): ConsolidationStage {
  const raw = item.consolidation_stage
  if (typeof raw === 'string' && raw in CONSOLIDATION_META) {
    return raw as ConsolidationStage
  }
  const verifiedAttempts = Math.max(0, Number(item.verified_attempts ?? 0) || 0)
  const verifiedPasses = Math.max(0, Number(item.verified_pass_count ?? 0) || 0)
  if (verifiedAttempts > 0) {
    if (item.latest_verified_passed === false || item.latest_verified_outcome === 'failed') {
      return 'needs_recheck'
    }
    if ((item.latest_verified_passed === true || item.latest_verified_outcome === 'passed') && verifiedPasses > 0) {
      return 'verified_passed'
    }
  }
  return practiceCountOf(item) > 0 ? 'practiced' : 'unpracticed'
}

export function progressSummaryOf(item: WrongQuestionWithProgress): string {
  const explicit = item.progress_summary?.trim()
  if (explicit) return explicit
  const stage = consolidationStageOf(item)
  const practices = practiceCountOf(item)
  const passes = Math.max(0, Number(item.verified_pass_count ?? 0) || 0)
  if (stage === 'unpracticed') return '尚未练习'
  if (stage === 'practiced') return `已练习 ${practices} 次`
  if (stage === 'consolidating') {
    return practices > 0 ? `复习过 ${practices} 次，正在巩固中，待独立验证` : '正在巩固中，待独立验证'
  }
  if (stage === 'awaiting_verification') {
    return practices > 0 ? `复习过 ${practices} 次，最近能解释关键步骤，待独立验证` : '最近能解释关键步骤，待独立验证'
  }
  if (stage === 'verified_passed') {
    return practices > 0
      ? `复习过 ${practices} 次，本次独立通过（累计独立通过 ${passes} 次）`
      : `本次独立通过（累计独立通过 ${passes} 次）`
  }
  const prefix = practices > 0 ? `复习过 ${practices} 次，` : ''
  return passes > 0
    ? `${prefix}历史独立通过 ${passes} 次，最近核验未通过，后续需复核`
    : `${prefix}最近核验未通过，后续需复核`
}

export function isManuallyMarked(item: WrongQuestionWithProgress): boolean {
  if (item.manual_source === 'user_manual') return true
  if (item.manual_source != null) return Boolean(item.manual_source.trim())
  return item.mastery_status === 'mastered' || item.mastery_status === 'partial'
}

export function manualBadgeLabel(item: WrongQuestionWithProgress): string | null {
  if (!isManuallyMarked(item)) return null
  const raw = item.manual_status ?? item.mastery_status
  const key: MasteryStatus = raw && raw in STATUS_META ? (raw as MasteryStatus) : statusOf(item)
  return `手动标记：${STATUS_META[key].label}`
}

export function verifiedBadgeOf(item: WrongQuestionWithProgress): { label: string; color: string } | null {
  const attempts = Math.max(0, Number(item.verified_attempts ?? 0) || 0)
  const passes = Math.max(0, Number(item.verified_pass_count ?? 0) || 0)
  if (attempts === 0) return null
  if (item.latest_verified_passed === true || item.latest_verified_outcome === 'passed') {
    return { label: `独立通过 ${passes} 次`, color: 'var(--mx-success)' }
  }
  if (item.latest_verified_passed === false || item.latest_verified_outcome === 'failed') {
    return {
      label: passes > 0 ? `需复核（历史通过 ${passes} 次）` : '最近核验未通过',
      color: 'var(--mx-danger)',
    }
  }
  return null
}

export function countByConsolidationStage(
  items: WrongQuestionWithProgress[],
): Record<ConsolidationStage, number> {
  const counts: Record<ConsolidationStage, number> = {
    unpracticed: 0,
    practiced: 0,
    consolidating: 0,
    awaiting_verification: 0,
    verified_passed: 0,
    needs_recheck: 0,
  }
  for (const it of items) counts[consolidationStageOf(it)] += 1
  return counts
}

export function summarizeWrongBook(items: WrongQuestionWithProgress[]): {
  total: number
  practicedCount: number
  verifiedCount: number
  latestVerifiedPassCount: number
  manualMarkedCount: number
} {
  let practicedCount = 0
  let verifiedCount = 0
  let latestVerifiedPassCount = 0
  let manualMarkedCount = 0
  for (const it of items) {
    if (practiceCountOf(it) > 0) practicedCount += 1
    const attempts = Math.max(0, Number(it.verified_attempts ?? 0) || 0)
    if (attempts > 0) {
      verifiedCount += 1
      if (it.latest_verified_passed === true || it.latest_verified_outcome === 'passed') {
        latestVerifiedPassCount += 1
      }
    }
    if ((it.manual_status ?? (isManuallyMarked(it) ? it.mastery_status : null)) === 'mastered') {
      manualMarkedCount += 1
    }
  }
  return {
    total: items.length,
    practicedCount,
    verifiedCount,
    latestVerifiedPassCount,
    manualMarkedCount,
  }
}

export function questionTypeLabel(type: string | null | undefined): string {
  return QUESTION_TYPES.find(t => t.value === type)?.label ?? '简答题'
}

/** Due when the next review falls on or before today (local calendar). */
export function isDue(item: Pick<WrongQuestionItem, 'next_review_at'>, today: string = localDay()): boolean {
  const day = toLocalDay(item.next_review_at)
  return day !== null && day <= today
}

export function countByStatus(items: WrongQuestionItem[]): Record<MasteryStatus, number> {
  const counts: Record<MasteryStatus, number> = { not_mastered: 0, partial: 0, mastered: 0 }
  for (const it of items) counts[statusOf(it)] += 1
  return counts
}

export function wrongTagsOf(it: Pick<WrongQuestionItem, 'tags' | 'knowledge_point'>): string[] {
  const raw = (it.tags ?? '')
    .split(/[,，]/)
    .map(t => t.trim())
    .filter(Boolean)
  const kp = (it.knowledge_point ?? '').trim()
  const out: string[] = []
  for (const t of raw) {
    if (kp && t === kp) continue
    if (!out.includes(t)) out.push(t)
  }
  return out
}

export function errorTypeCounts(items: WrongQuestionItem[]): Array<{ errorType: string; count: number }> {
  const map = new Map<string, number>()
  for (const it of items) {
    const et = (it.error_type ?? '').trim()
    if (!et) continue
    map.set(et, (map.get(et) ?? 0) + 1)
  }
  return [...map.entries()]
    .map(([errorType, count]) => ({ errorType, count }))
    .sort((a, b) => b.count - a.count || a.errorType.localeCompare(b.errorType, 'zh-CN'))
}

export function knowledgePointCounts(items: WrongQuestionItem[]): Array<{ label: string; count: number }> {
  const map = new Map<string, number>()
  for (const it of items) {
    const seen = new Set<string>()
    const kp = (it.knowledge_point ?? '').trim()
    if (kp) seen.add(kp)
    for (const tag of wrongTagsOf(it)) seen.add(tag)
    for (const token of seen) map.set(token, (map.get(token) ?? 0) + 1)
  }
  return [...map.entries()]
    .map(([label, count]) => ({ label, count }))
    .sort((a, b) => b.count - a.count || a.label.localeCompare(b.label, 'zh-CN'))
}

export function isUnclassifiedWrongQuestion(
  it: Pick<WrongQuestionItem, 'knowledge_point' | 'error_type' | 'tags_source'>,
): boolean {
  if (it.tags_source === 'manual') return false
  return !(it.knowledge_point ?? '').trim() || !(it.error_type ?? '').trim()
}

function haystack(it: WrongQuestionWithProgress): string {
  return [
    it.content,
    it.answer,
    it.explanation,
    it.knowledge_point,
    it.error_type,
    it.tags,
    it.chapter_title,
    it.progress_summary,
  ]
    .filter(Boolean)
    .join('\n')
    .toLowerCase()
}

export function filterItems(
  items: WrongQuestionWithProgress[],
  status: StatusFilter,
  query: string,
  errorType: string | null = null,
  topicTag: string | null = null,
  stage: ConsolidationFilter = 'all',
): WrongQuestionWithProgress[] {
  const q = query.trim().toLowerCase()
  return items.filter(it => {
    if (status !== 'all' && statusOf(it) !== status) return false
    if (stage !== 'all' && consolidationStageOf(it) !== stage) return false
    if (errorType && (it.error_type ?? '').trim() !== errorType) return false
    if (topicTag) {
      const kp = (it.knowledge_point ?? '').trim()
      const tags = wrongTagsOf(it)
      if (kp !== topicTag && !tags.includes(topicTag)) return false
    }
    return !q || haystack(it).includes(q)
  })
}

const time = (iso: string | null | undefined, fallback: number) => {
  if (!iso) return fallback
  const t = Date.parse(iso)
  return Number.isNaN(t) ? fallback : t
}

export function sortItems(items: WrongQuestionItem[], sort: SortKey): WrongQuestionItem[] {
  const list = items.slice()
  if (sort === 'due') {
    // Soonest review first; items with no schedule go last.
    list.sort((a, b) => time(a.next_review_at, Infinity) - time(b.next_review_at, Infinity) || b.id - a.id)
  } else if (sort === 'wrong') {
    list.sort((a, b) => (b.wrong_count ?? 0) - (a.wrong_count ?? 0) || time(b.last_wrong_at, 0) - time(a.last_wrong_at, 0) || b.id - a.id)
  } else {
    list.sort((a, b) => time(b.last_wrong_at ?? b.created_at, 0) - time(a.last_wrong_at ?? a.created_at, 0) || b.id - a.id)
  }
  return list
}

/** Back of a flashcard made from a wrong question. */
export function cardBack(item: Pick<WrongQuestionItem, 'answer' | 'explanation'>): string {
  const parts = [item.answer?.trim(), item.explanation?.trim() ? `解析：${item.explanation.trim()}` : null].filter(Boolean)
  return parts.length ? parts.join('\n\n') : '（待补充答案）'
}

/** Short, single-line form of a question for labels and handoffs. */
export function excerpt(text: string, max = 60): string {
  const flat = text.replace(/\s+/g, ' ').trim()
  return flat.length > max ? `${flat.slice(0, max - 1)}…` : flat
}
