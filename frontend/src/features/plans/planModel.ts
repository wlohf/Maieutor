import { dayDiff, formatMonthDay, formatWeekday, localDay } from '../../lib/dates'
import { getLocale, tr, trf } from '../../i18n'

/*
 * Pure helpers for plan documents across Month / Week / Day scopes:
 * checklist parsing and toggling (plans are markdown, tasks are "- [ ]" lines),
 * month calendar grids, ISO-8601 week calculations, and readable period titles.
 */

export interface ChecklistItem {
  line: number
  title: string
  done: boolean
}

const CHECK = /^(\s*[-*+]\s+\[)([ xX])(\]\s+)(.+)$/
// Generated lines carry `<!-- task:<id>:v<version> -->` so ticking them completes
// the linked task on save. Keep it in the content, hide it from readers.
const COMMENT = /<!--.*?-->/g
const TASK_MARKER = /<!--\s*task:(\d+):v\d+\s*-->/

const visibleText = (text: string) => text.replace(COMMENT, '').trim()

export function checklistOf(content: string): ChecklistItem[] {
  const out: ChecklistItem[] = []
  content.split('\n').forEach((raw, line) => {
    const m = CHECK.exec(raw)
    if (m) out.push({ line, title: visibleText(m[4]), done: m[2].toLowerCase() === 'x' })
  })
  return out
}

export interface PlanStats {
  total: number
  done: number
  ratio: number
}

export function statsOf(content: string): PlanStats {
  const items = checklistOf(content)
  const done = items.filter(i => i.done).length
  return { total: items.length, done, ratio: items.length ? done / items.length : 0 }
}

/** Flip one checklist line; returns the content unchanged if the line isn't a task. */
export function toggleLine(content: string, line: number): string {
  const lines = content.split('\n')
  const m = CHECK.exec(lines[line] ?? '')
  if (!m) return content
  lines[line] = `${m[1]}${m[2].trim() ? ' ' : 'x'}${m[3]}${m[4]}`
  return lines.join('\n')
}

/** Append checklist items under the content, keeping one blank line before. */
export function appendTasks(content: string, titles: string[]): string {
  const clean = titles.map(t => t.trim()).filter(Boolean)
  if (clean.length === 0) return content
  const block = clean.map(t => `- [ ] ${t}`).join('\n')
  const base = content.trimEnd()
  return base ? `${base}\n\n${block}\n` : `${block}\n`
}

/**
 * Fold a generated plan into the document without losing anything the learner
 * wrote: an empty plan takes the whole draft; otherwise only checklist items
 * that aren't there yet (same linked task, or same text) are added right after
 * the existing checklist.
 */
export function mergeGenerated(current: string, generated: string): { content: string; added: number } {
  if (!current.trim()) {
    const count = checklistOf(generated).length
    return { content: generated, added: count > 0 ? count : generated.trim() ? 1 : 0 }
  }
  const key = (text: string) => {
    const id = TASK_MARKER.exec(text)?.[1]
    return id ? `task:${id}` : visibleText(text).replace(/\s+/g, ' ').toLowerCase()
  }
  const lines = current.split('\n')
  const seen = new Set<string>()
  let lastCheck = -1
  lines.forEach((raw, i) => {
    const m = CHECK.exec(raw)
    if (m) {
      seen.add(key(m[4]))
      lastCheck = i
    }
  })
  const fresh = generated.split('\n').filter(raw => {
    const m = CHECK.exec(raw)
    if (!m || seen.has(key(m[4]))) return false
    seen.add(key(m[4]))
    return true
  })
  if (fresh.length === 0) return { content: current, added: 0 }
  if (lastCheck >= 0) lines.splice(lastCheck + 1, 0, ...fresh)
  else {
    while (lines.length && !lines[lines.length - 1].trim()) lines.pop()
    lines.push('', ...fresh)
  }
  return { content: lines.join('\n'), added: fresh.length }
}

/** First meaningful line of a plan, for list previews. */
export function previewOf(content: string): string {
  for (const raw of content.split('\n')) {
    const line = raw.trim()
    if (!line || line.startsWith('#') || line === '---') continue
    const task = CHECK.exec(raw)
    return visibleText(task ? task[4] : line.replace(/^[-*+>]\s+/, '')).replace(/[*_`]/g, '').trim()
  }
  return ''
}

export interface SummaryLine {
  kind: 'heading' | 'task' | 'text'
  text: string
  done?: boolean
}

/** Concise readable lines extracted from an upstream month/week plan for the North Star strip. */
export function extractSummaryLines(content: string, maxLines = 8): SummaryLine[] {
  const out: SummaryLine[] = []
  for (const raw of content.split('\n')) {
    const trimmed = raw.trim()
    if (!trimmed || trimmed === '---') continue
    const check = CHECK.exec(raw)
    if (check) {
      const text = visibleText(check[4]).replace(/[*_`]/g, '').trim()
      if (text) out.push({ kind: 'task', text, done: check[2].toLowerCase() === 'x' })
    } else if (/^#{1,4}\s+/.test(trimmed)) {
      const text = visibleText(trimmed.replace(/^#{1,4}\s+/, '')).replace(/[*_`]/g, '').trim()
      if (text) out.push({ kind: 'heading', text })
    } else {
      const text = visibleText(trimmed.replace(/^[-*+>]\s+/, '')).replace(/[*_`]/g, '').trim()
      if (text) out.push({ kind: 'text', text })
    }
    if (out.length >= maxLines) break
  }
  return out
}

/* ---------------- Calendar & ISO-8601 Period Helpers ---------------- */

export interface MonthCell {
  day: string
  inMonth: boolean
  isToday: boolean
}

export interface MonthWeekRow {
  weekKey: string
  cells: MonthCell[]
}

/** Six-row Monday-first month grid for a YYYY-MM month. */
export function monthGrid(month: string, today: string = localDay()): MonthCell[] {
  const [y, m] = month.split('-').map(Number)
  const first = new Date(y, m - 1, 1)
  const offset = (first.getDay() + 6) % 7
  const start = new Date(y, m - 1, 1 - offset)
  return Array.from({ length: 42 }, (_, i) => {
    const d = new Date(start.getFullYear(), start.getMonth(), start.getDate() + i)
    const day = localDay(d)
    return { day, inMonth: d.getMonth() === m - 1, isToday: day === today }
  })
}

/** Group the 6-week Monday-first grid into rows annotated with each row's ISO week key. */
export function monthWeekRows(month: string, today: string = localDay()): MonthWeekRow[] {
  const grid = monthGrid(month, today)
  const rows: MonthWeekRow[] = []
  for (let i = 0; i < grid.length; i += 7) {
    const cells = grid.slice(i, i + 7)
    rows.push({
      weekKey: isoWeekKeyForDay(cells[0].day),
      cells,
    })
  }
  return rows
}

export function shiftMonth(month: string, delta: number): string {
  const [y, m] = month.split('-').map(Number)
  const d = new Date(y, m - 1 + delta, 1)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
}

export function monthRange(month: string): { start: string; end: string } {
  const grid = monthGrid(month)
  return { start: grid[0].day, end: grid[grid.length - 1].day }
}

export function monthBounds(month: string): { start: string; end: string } {
  const [y, m] = month.split('-').map(Number)
  const lastDay = new Date(y, m, 0).getDate()
  return {
    start: `${String(y).padStart(4, '0')}-${String(m).padStart(2, '0')}-01`,
    end: `${String(y).padStart(4, '0')}-${String(m).padStart(2, '0')}-${String(lastDay).padStart(2, '0')}`,
  }
}

export function isMonthKey(value: string | null | undefined): value is string {
  return Boolean(value && /^\d{4}-(0[1-9]|1[0-2])$/.test(value))
}

/** ISO-8601 week key (YYYY-Www) for a YYYY-MM-DD local calendar day. */
export function isoWeekKeyForDay(day: string): string {
  const [y, m, d] = day.split('-').map(Number)
  const utc = new Date(Date.UTC(y, m - 1, d))
  const dow = utc.getUTCDay() || 7
  utc.setUTCDate(utc.getUTCDate() + 4 - dow)
  const isoYear = utc.getUTCFullYear()
  const yearStart = new Date(Date.UTC(isoYear, 0, 1))
  const weekNo = Math.ceil(((utc.getTime() - yearStart.getTime()) / 86_400_000 + 1) / 7)
  return `${String(isoYear).padStart(4, '0')}-W${String(weekNo).padStart(2, '0')}`
}

export interface IsoWeekBounds {
  start: string
  end: string
  weekNumber: number
  isoYear: number
}

function formatUtcDay(date: Date): string {
  return `${String(date.getUTCFullYear()).padStart(4, '0')}-${String(date.getUTCMonth() + 1).padStart(2, '0')}-${String(date.getUTCDate()).padStart(2, '0')}`
}

/** Start (Monday) and end (Sunday) calendar days for an ISO-8601 week key. */
export function isoWeekBounds(weekKey: string): IsoWeekBounds | null {
  const m = /^(\d{4})-W(0[1-9]|[1-4]\d|5[0-3])$/.exec(weekKey)
  if (!m) return null
  const isoYear = Number(m[1])
  const weekNumber = Number(m[2])
  const jan4 = new Date(Date.UTC(isoYear, 0, 4))
  const jan4Dow = jan4.getUTCDay() || 7
  const week1Monday = new Date(Date.UTC(isoYear, 0, 4 - (jan4Dow - 1)))
  const startDate = new Date(week1Monday.getTime() + (weekNumber - 1) * 7 * 86_400_000)
  const start = formatUtcDay(startDate)
  if (isoWeekKeyForDay(start) !== weekKey) return null
  const endDate = new Date(startDate.getTime() + 6 * 86_400_000)
  const end = formatUtcDay(endDate)
  return { start, end, weekNumber, isoYear }
}

export function isWeekKey(value: string | null | undefined): value is string {
  return Boolean(value && isoWeekBounds(value) !== null)
}

/** ISO-8601 owning month (Thursday's month) for a week key, matching backend semantics. */
export function primaryMonthForWeek(weekKey: string): string {
  const bounds = isoWeekBounds(weekKey)
  if (!bounds) return localDay().slice(0, 7)
  const [y, m, d] = bounds.start.split('-').map(Number)
  const thursday = new Date(Date.UTC(y, m - 1, d + 3))
  return `${String(thursday.getUTCFullYear()).padStart(4, '0')}-${String(thursday.getUTCMonth() + 1).padStart(2, '0')}`
}

export function formatWeekHeading(weekKey: string): string {
  const bounds = isoWeekBounds(weekKey)
  if (!bounds) return weekKey
  return trf('第 {0} 周', [bounds.weekNumber])
}

export function formatDateRange(start: string, end: string): string {
  return `${formatMonthDay(start)} – ${formatMonthDay(end)}`
}

export function formatCompactRange(start: string, end: string): string {
  return `${start.slice(5, 7)}/${start.slice(8, 10)}–${end.slice(5, 7)}/${end.slice(8, 10)}`
}

/** "今天 · 9月25日 周五", "明天 · …", "9月27日 周日" */
export function dayTitle(day: string, today: string = localDay()): { primary: string; secondary: string } {
  const year = day.slice(0, 4)
  const base = formatMonthDay(day)
  const week = formatWeekday(day, 'short')
  const diff = dayDiff(day, today)
  const rel = diff === 0 ? tr('今天') : diff === 1 ? tr('明天') : diff === -1 ? tr('昨天') : null
  return rel ? { primary: rel, secondary: `${base} ${week}` } : { primary: base, secondary: `${year}${getLocale() === 'zh-CN' ? '年' : ''} · ${week}` }
}

export function isPlainDay(value: string | null | undefined): value is string {
  if (!value || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false
  const [y, m, d] = value.split('-').map(Number)
  const date = new Date(y, m - 1, d)
  return date.getFullYear() === y && date.getMonth() === m - 1 && date.getDate() === d
}
