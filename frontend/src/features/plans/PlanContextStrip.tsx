import { useEffect, useMemo, useState } from 'react'
import { ArrowRight, Check, ChevronDown, Compass, Sparkles, X } from 'lucide-react'
import { formatMonth } from '../../lib/dates'
import { tr, trf } from '../../i18n'
import type { PlanContextSources, PlanScope } from '../../services/planApi'
import { extractSummaryLines, formatWeekHeading, previewOf } from './planModel'
import s from './plans.module.css'

export interface AiAttributionInfo {
  scope: PlanScope
  key: string
  generator: string
  fallbackReason?: string | null
  contextSources?: PlanContextSources
}

export function AiAttributionBanner({
  info,
  onDismiss,
}: {
  info: AiAttributionInfo
  onDismiss: () => void
}) {
  const message = useMemo(() => {
    const src = info.contextSources
    const habitNotes = (src?.habit_notes ?? []).map(n => n.trim()).filter(Boolean)
    if (info.generator === 'rules') {
      const base = tr('已基于当前目标与到期项生成本地草案')
      return habitNotes.length > 0 ? `${base} · ${habitNotes.join(' · ')}` : base
    }
    const sources: string[] = []
    if (src?.has_month_plan) sources.push(tr('本月计划'))
    if (src?.has_week_plan) sources.push(tr('本周计划'))
    if (src?.has_due_reviews) sources.push(tr('到期复习'))
    if (sources.length === 0 && src?.has_goals) sources.push(tr('学习目标'))

    const parts: string[] = []
    if (sources.length > 0) parts.push(trf('已结合 {0}', [sources.join(' · ')]))
    for (const note of habitNotes) parts.push(note)
    return parts.length > 0 ? parts.join(' · ') : tr('已结合你的学习目标与近期节律生成草案')
  }, [info])

  return (
    <div
      className={s.aiBanner}
      role="status"
      data-generator={info.generator === 'rules' ? 'rules' : 'llm'}
    >
      <Sparkles className={s.aiBannerIcon} aria-hidden />
      <span className={s.aiBannerText}>{message}</span>
      <button
        type="button"
        className={s.aiBannerClose}
        aria-label="关闭生成依据提示"
        onClick={onDismiss}
      >
        <X aria-hidden />
      </button>
    </div>
  )
}

export interface NorthStarStripProps {
  scope: PlanScope
  monthKey: string
  monthContent: string
  weekKey: string
  weekContent: string
  onOpenMonth: (monthKey: string) => void
  onOpenWeek: (weekKey: string) => void
}

export function NorthStarStrip({
  scope,
  monthKey,
  monthContent,
  weekKey,
  weekContent,
  onOpenMonth,
  onOpenWeek,
}: NorthStarStripProps) {
  const [open, setOpen] = useState(false)

  // Collapse smoothly whenever navigating to another scope or period.
  useEffect(() => {
    setOpen(false)
  }, [scope, monthKey, weekKey])

  const hasMonth = Boolean(monthContent.trim())
  const hasWeek = Boolean(weekContent.trim())

  const monthLines = useMemo(() => extractSummaryLines(monthContent, 8), [monthContent])
  const weekLines = useMemo(() => extractSummaryLines(weekContent, 8), [weekContent])
  const monthPreview = useMemo(() => previewOf(monthContent), [monthContent])
  const weekPreview = useMemo(() => previewOf(weekContent), [weekContent])

  if (scope === 'month') return null

  // Week view -> show owning Month direction
  if (scope === 'week') {
    if (!hasMonth) {
      return (
        <div className={s.northStarEmpty} aria-label="上游月计划引导">
          <Compass className={s.nsIconMuted} aria-hidden />
          <span className={s.nsMutedText}>尚未定本月方向</span>
          <button type="button" className={s.nsLink} onClick={() => onOpenMonth(monthKey)}>
            去写月计划
            <ArrowRight aria-hidden />
          </button>
        </div>
      )
    }

    return (
      <section className={s.northStar} data-open={open || undefined} aria-label="本月方向">
        <div className={s.nsHead}>
          <button
            type="button"
            className={s.nsToggle}
            aria-expanded={open}
            onClick={() => setOpen(v => !v)}
          >
            <Compass className={s.nsIcon} aria-hidden />
            <span className={s.nsKicker}>
              {`本月方向 · ${formatMonth(monthKey)}`}
            </span>
            {!open && (
              <span className={s.nsPreview}>{monthPreview || tr('点击展开查看要点')}</span>
            )}
            <ChevronDown className={s.nsChevron} data-open={open || undefined} aria-hidden />
          </button>
          <button type="button" className={s.nsLink} onClick={() => onOpenMonth(monthKey)}>
            去月计划
            <ArrowRight aria-hidden />
          </button>
        </div>
        <div className={s.nsBodyWrap} data-open={open || undefined}>
          <div className={s.nsBodyInner}>
            <ul className={s.nsList}>
              {monthLines.map((line, i) => (
                <li key={i} className={s.nsItem} data-kind={line.kind} data-done={line.done || undefined}>
                  {line.kind === 'task' && (
                    <span className={s.nsCheck} data-done={line.done || undefined} aria-hidden>
                      {line.done && <Check />}
                    </span>
                  )}
                  <span>{line.text}</span>
                </li>
              ))}
            </ul>
          </div>
        </div>
      </section>
    )
  }

  // Day view -> prioritize Week focus, gracefully fall back to Month direction
  if (!hasWeek && !hasMonth) {
    return (
      <div className={s.northStarEmpty} aria-label="上游计划引导">
        <Compass className={s.nsIconMuted} aria-hidden />
        <span className={s.nsMutedText}>尚未定周计划或月方向</span>
        <span className={s.nsLinks}>
          <button type="button" className={s.nsLink} onClick={() => onOpenWeek(weekKey)}>
            写本周计划
            <ArrowRight aria-hidden />
          </button>
          <span className={s.nsSep} aria-hidden>·</span>
          <button type="button" className={s.nsLink} onClick={() => onOpenMonth(monthKey)}>
            本月
          </button>
        </span>
      </div>
    )
  }

  const showingWeek = hasWeek
  const primaryLines = showingWeek ? weekLines : monthLines
  const primaryPreview = showingWeek ? weekPreview : monthPreview

  return (
    <section
      className={s.northStar}
      data-open={open || undefined}
      aria-label={showingWeek ? '本周重点' : '本月方向'}
    >
      <div className={s.nsHead}>
        <button
          type="button"
          className={s.nsToggle}
          aria-expanded={open}
          onClick={() => setOpen(v => !v)}
        >
          <Compass className={s.nsIcon} aria-hidden />
          <span className={s.nsKicker}>
            {showingWeek
              ? `本周重点 · ${formatWeekHeading(weekKey)}`
              : `本月方向 · ${formatMonth(monthKey)}`}
          </span>
          {!open && (
            <span className={s.nsPreview}>{primaryPreview || tr('点击展开查看要点')}</span>
          )}
          <ChevronDown className={s.nsChevron} data-open={open || undefined} aria-hidden />
        </button>
        <span className={s.nsLinks}>
          <button type="button" className={s.nsLink} onClick={() => onOpenMonth(monthKey)}>
            本月
          </button>
          <span className={s.nsSep} aria-hidden>·</span>
          <button type="button" className={s.nsLink} onClick={() => onOpenWeek(weekKey)}>
            本周
          </button>
        </span>
      </div>
      <div className={s.nsBodyWrap} data-open={open || undefined}>
        <div className={s.nsBodyInner}>
          <ul className={s.nsList}>
            {primaryLines.map((line, i) => (
              <li key={i} className={s.nsItem} data-kind={line.kind} data-done={line.done || undefined}>
                {line.kind === 'task' && (
                  <span className={s.nsCheck} data-done={line.done || undefined} aria-hidden>
                    {line.done && <Check />}
                  </span>
                )}
                <span>{line.text}</span>
              </li>
            ))}
          </ul>
          {showingWeek && hasMonth && monthPreview && (
            <div className={s.nsFoot}>
              <span className={s.nsFootLabel}>本月方向</span>
              <span className={s.nsFootText}>{monthPreview}</span>
            </div>
          )}
        </div>
      </div>
    </section>
  )
}
