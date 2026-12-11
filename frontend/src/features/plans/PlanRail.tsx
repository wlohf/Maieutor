import { useMemo, type CSSProperties } from 'react'
import { CalendarPlus, ChevronLeft, ChevronRight } from 'lucide-react'
import { Skeleton } from '../../ui'
import { formatMonth, formatWeekday, addDays } from '../../lib/dates'
import { tr, trf } from '../../i18n'
import type { PeriodOverviewResponse, PlanScope } from '../../services/planApi'
import {
  formatCompactRange,
  formatWeekHeading,
  isoWeekBounds,
  isoWeekKeyForDay,
  monthWeekRows,
  previewOf,
  shiftMonth,
  statsOf,
} from './planModel'
import s from './plans.module.css'

const WEEKDAYS = Array.from({ length: 7 }, (_, i) => formatWeekday(addDays('2026-10-12', i), 'short'))

const SEGMENTS: ReadonlyArray<{ key: PlanScope; label: string }> = [
  { key: 'month', label: '月计划' },
  { key: 'week', label: '周计划' },
  { key: 'day', label: '日计划' },
]

export interface DayCellMeta {
  hasPlan: boolean
  total: number
  done: number
  preview: string
  firstTaskTitle?: string
}

export interface PlanRailProps {
  scope: PlanScope
  month: string
  activeMonthKey: string
  activeWeekKey: string
  activeDay: string
  today: string
  overview: PeriodOverviewResponse | undefined
  dayMetaByDate: Map<string, DayCellMeta>
  loading: boolean
  liveContent: string
  onScopeChange: (scope: PlanScope) => void
  onMonthChange: (nextMonth: string) => void
  onPickDay: (date: string) => void
  onPickWeek: (weekKey: string) => void
  onPickMonth: (monthKey: string) => void
  onJumpToday: () => void
}

export function PlanRail({
  scope,
  month,
  activeMonthKey,
  activeWeekKey,
  activeDay,
  today,
  overview,
  dayMetaByDate,
  loading,
  liveContent,
  onScopeChange,
  onMonthChange,
  onPickDay,
  onPickWeek,
  onPickMonth,
  onJumpToday,
}: PlanRailProps) {
  const todayMonth = today.slice(0, 7)
  const todayWeek = useMemo(() => isoWeekKeyForDay(today), [today])
  const weekRows = useMemo(() => monthWeekRows(month, today), [month, today])

  const liveStats = useMemo(() => statsOf(liveContent), [liveContent])
  const livePreview = useMemo(() => previewOf(liveContent), [liveContent])

  const showTodayPill =
    month !== todayMonth ||
    (scope === 'day' && activeDay !== today) ||
    (scope === 'week' && activeWeekKey !== todayWeek) ||
    (scope === 'month' && activeMonthKey !== todayMonth)

  const segIndex = scope === 'month' ? 0 : scope === 'week' ? 1 : 2

  const monthCards = useMemo(() => {
    const currentFromOverview = overview?.month === month ? overview.month_plan : undefined
    const primary = currentFromOverview ?? {
      period_type: 'month' as const,
      period_key: month,
      label: formatMonth(month),
      start_date: `${month}-01`,
      end_date: `${month}-28`,
      content: '',
      version: 0,
      preview: '',
      checklist_total: 0,
      checklist_done: 0,
    }
    const recent = (overview?.month === month ? overview.recent_months : [])
      .filter(m => m.period_key !== primary.period_key)
    return { primary, recent }
  }, [overview, month])

  const weekCards = useMemo(() => {
    if (overview?.month === month && overview.weeks.length > 0) {
      return overview.weeks
    }
    // Lightweight fallback while overview is loading or offline.
    const seen = new Set<string>()
    const derived: PeriodOverviewResponse['weeks'] = []
    for (const row of weekRows) {
      if (!row.cells.some(c => c.inMonth) || seen.has(row.weekKey)) continue
      seen.add(row.weekKey)
      const bounds = isoWeekBounds(row.weekKey)
      if (!bounds) continue
      derived.push({
        period_type: 'week',
        period_key: row.weekKey,
        week_number: bounds.weekNumber,
        label: formatWeekHeading(row.weekKey),
        start_date: bounds.start,
        end_date: bounds.end,
        is_current_week: row.weekKey === todayWeek,
        content: '',
        version: 0,
        preview: '',
        checklist_total: 0,
        checklist_done: 0,
      })
    }
    return derived
  }, [overview, month, weekRows, todayWeek])

  const dayEntries = useMemo(() => {
    const dates: string[] = []
    for (const [date, meta] of dayMetaByDate.entries()) {
      if (date.startsWith(month) && meta.hasPlan) dates.push(date)
    }
    return dates.sort((a, b) => b.localeCompare(a))
  }, [dayMetaByDate, month])

  const resolveMonthStats = (periodKey: string, fallbackTotal: number, fallbackDone: number, fallbackPreview: string) => {
    if (scope === 'month' && activeMonthKey === periodKey) {
      return { total: liveStats.total, done: liveStats.done, preview: livePreview }
    }
    return { total: fallbackTotal, done: fallbackDone, preview: fallbackPreview }
  }

  const resolveWeekStats = (periodKey: string, fallbackTotal: number, fallbackDone: number, fallbackPreview: string) => {
    if (scope === 'week' && activeWeekKey === periodKey) {
      return { total: liveStats.total, done: liveStats.done, preview: livePreview }
    }
    return { total: fallbackTotal, done: fallbackDone, preview: fallbackPreview }
  }

  return (
    <aside className={s.rail} aria-label="计划导航">
      <div className={s.railScroll}>
        <section className={s.calendarBox} aria-label="计划日历">
          <div className={s.monthHead}>
            <h2 className={s.monthTitle}>{formatMonth(month)}</h2>
            <div className={s.monthTools}>
              {showTodayPill && (
                <button type="button" className={s.todayPill} onClick={onJumpToday}>
                  今天
                </button>
              )}
              <button
                type="button"
                className={s.monthStepBtn}
                aria-label="上个月"
                onClick={() => onMonthChange(shiftMonth(month, -1))}
              >
                <ChevronLeft aria-hidden />
              </button>
              <button
                type="button"
                className={s.monthStepBtn}
                aria-label="下个月"
                onClick={() => onMonthChange(shiftMonth(month, 1))}
              >
                <ChevronRight aria-hidden />
              </button>
            </div>
          </div>

          <div className={s.weekdays} aria-hidden>
            {WEEKDAYS.map(w => (
              <span key={w}>{w}</span>
            ))}
          </div>

          <div className={s.weekRows} role="grid" aria-label={formatMonth(month)}>
            {weekRows.map(row => {
              const isRowActiveWeek = scope === 'week' && row.weekKey === activeWeekKey
              return (
                <div
                  key={row.weekKey}
                  role="row"
                  className={s.weekRow}
                  data-week-key={row.weekKey}
                  data-week-mode={scope === 'week' || undefined}
                  data-week-active={isRowActiveWeek || undefined}
                >
                  {row.cells.map(cell => {
                    const meta = dayMetaByDate.get(cell.day)
                    const hasPlan = Boolean(meta?.hasPlan)
                    const allDone = Boolean(meta && meta.total > 0 && meta.done === meta.total)
                    const isSelectedDay = scope === 'day' && cell.day === activeDay
                    const statusText = hasPlan
                      ? meta && meta.total > 0
                        ? trf('，完成 {0}/{1}', [meta.done, meta.total])
                        : tr('，有计划')
                      : ''
                    return (
                      <button
                        key={cell.day}
                        type="button"
                        role="gridcell"
                        className={s.cell}
                        data-out={!cell.inMonth || undefined}
                        data-today={cell.isToday || undefined}
                        data-in-week={isRowActiveWeek || undefined}
                        aria-pressed={isSelectedDay}
                        aria-label={`${cell.day}${statusText}`}
                        onClick={() => onPickDay(cell.day)}
                      >
                        <span className={s.cellNum}>{Number(cell.day.slice(8))}</span>
                        <span className={s.dotSlot} aria-hidden>
                          {hasPlan && <span className={s.dot} data-done={allDone || undefined} />}
                        </span>
                      </button>
                    )
                  })}
                </div>
              )
            })}
          </div>
        </section>

        <div className={s.segmentedWrap}>
          <div
            className={s.segmented}
            role="tablist"
            aria-label="计划视图"
            style={{ '--seg-index': segIndex } as CSSProperties}
          >
            <span className={s.segThumb} aria-hidden />
            {SEGMENTS.map(item => (
              <button
                key={item.key}
                type="button"
                role="tab"
                className={s.segBtn}
                aria-selected={scope === item.key}
                onClick={() => onScopeChange(item.key)}
              >
                {item.label}
              </button>
            ))}
          </div>
        </div>

        <section className={s.periodListSection} aria-label="周期列表" key={scope}>
          {loading && !overview ? (
            <div className={s.skel}>
              <Skeleton height={54} radius={11} />
              <Skeleton height={54} radius={11} />
              <Skeleton height={54} radius={11} />
            </div>
          ) : scope === 'month' ? (
            <div className={s.periodGroup}>
              {(() => {
                const m = monthCards.primary
                const st = resolveMonthStats(m.period_key, m.checklist_total, m.checklist_done, m.preview)
                const isCurrent = m.period_key === todayMonth
                const isActive = activeMonthKey === m.period_key
                return (
                  <button
                    type="button"
                    className={s.periodCard}
                    data-featured="true"
                    aria-current={isActive ? 'page' : undefined}
                    onClick={() => onPickMonth(m.period_key)}
                  >
                    <div className={s.periodCardTop}>
                      <span className={s.periodName}>{formatMonth(m.period_key)}</span>
                      {isCurrent && <span className={s.microTag}>本月</span>}
                      {st.total > 0 && (
                        <span className={s.countPill} data-done={st.done === st.total || undefined}>
                          {st.done}/{st.total}
                        </span>
                      )}
                    </div>
                    <p className={s.periodPreview} data-empty={!st.preview || undefined}>
                      {st.preview || tr('写下这个月的主线与节奏')}
                    </p>
                  </button>
                )
              })()}

              {monthCards.recent.length > 0 && (
                <>
                  <h3 className={s.railTitle}>近期月份</h3>
                  <ul className={s.periodList}>
                    {monthCards.recent.map(m => {
                      const st = resolveMonthStats(m.period_key, m.checklist_total, m.checklist_done, m.preview)
                      const isActive = activeMonthKey === m.period_key
                      return (
                        <li key={m.period_key}>
                          <button
                            type="button"
                            className={s.periodCard}
                            aria-current={isActive ? 'page' : undefined}
                            onClick={() => onPickMonth(m.period_key)}
                          >
                            <div className={s.periodCardTop}>
                              <span className={s.periodName}>{formatMonth(m.period_key)}</span>
                              {m.period_key === todayMonth && <span className={s.microTag}>本月</span>}
                              {st.total > 0 && (
                                <span className={s.countPill} data-done={st.done === st.total || undefined}>
                                  {st.done}/{st.total}
                                </span>
                              )}
                            </div>
                            <p className={s.periodPreview} data-empty={!st.preview || undefined}>
                              {st.preview || tr('未填写月计划')}
                            </p>
                          </button>
                        </li>
                      )
                    })}
                  </ul>
                </>
              )}
            </div>
          ) : scope === 'week' ? (
            <div className={s.periodGroup}>
              <h3 className={s.railTitle}>
                当月周计划 <span>{weekCards.length}</span>
              </h3>
              <ul className={s.periodList}>
                {weekCards.map(w => {
                  const st = resolveWeekStats(w.period_key, w.checklist_total, w.checklist_done, w.preview)
                  const isCurrent = w.is_current_week || w.period_key === todayWeek
                  const isActive = activeWeekKey === w.period_key
                  return (
                    <li key={w.period_key}>
                      <button
                        type="button"
                        className={s.periodCard}
                        aria-current={isActive ? 'page' : undefined}
                        onClick={() => onPickWeek(w.period_key)}
                      >
                        <div className={s.periodCardTop}>
                          <span className={s.periodName}>{formatWeekHeading(w.period_key)}</span>
                          <span className={s.periodRange}>{formatCompactRange(w.start_date, w.end_date)}</span>
                          {isCurrent && <span className={s.microTag}>本周</span>}
                          {st.total > 0 && (
                            <span className={s.countPill} data-done={st.done === st.total || undefined}>
                              {st.done}/{st.total}
                            </span>
                          )}
                        </div>
                        <p className={s.periodPreview} data-empty={!st.preview || undefined}>
                          {st.preview || tr('尚未安排本周计划')}
                        </p>
                      </button>
                    </li>
                  )
                })}
              </ul>
            </div>
          ) : (
            <div className={s.periodGroup}>
              <h3 className={s.railTitle}>
                本月日计划 <span>{dayEntries.length}</span>
              </h3>
              {dayEntries.length === 0 ? (
                <div className={s.railEmpty}>
                  <CalendarPlus className={s.railEmptyIcon} aria-hidden />
                  <p className={s.railEmptyTitle}>这个月还没有日计划</p>
                  <p className={s.railEmptyBody}>点击日历上的任意一天开始写，或让 AI 帮你排。</p>
                </div>
              ) : (
                <ul className={s.periodList}>
                  {dayEntries.map(date => {
                    const meta = dayMetaByDate.get(date)
                    const [, mm, dd] = date.split('-').map(Number)
                    const isActive = activeDay === date
                    const isToday = date === today
                    const previewText = meta?.preview || meta?.firstTaskTitle || tr('空白计划')
                    return (
                      <li key={date}>
                        <button
                          type="button"
                          className={s.dayCard}
                          aria-current={isActive ? 'page' : undefined}
                          onClick={() => onPickDay(date)}
                        >
                          <span className={s.dayDate}>
                            <b>
                              {mm}/{dd}
                            </b>
                            <span data-today={isToday || undefined}>
                              {isToday ? '今天' : formatWeekday(date, 'short')}
                            </span>
                          </span>
                          <span className={s.dayPreview}>{previewText}</span>
                          {meta && meta.total > 0 && (
                            <span className={s.countPill} data-done={meta.done === meta.total || undefined}>
                              {meta.done}/{meta.total}
                            </span>
                          )}
                        </button>
                      </li>
                    )
                  })}
                </ul>
              )}
            </div>
          )}
        </section>
      </div>
    </aside>
  )
}
