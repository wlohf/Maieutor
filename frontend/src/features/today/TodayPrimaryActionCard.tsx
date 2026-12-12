import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ArrowRight, BookOpenCheck, Clock, Compass, RotateCcw, SlidersHorizontal, Sparkles } from 'lucide-react'
import { Badge, Button, Skeleton } from '../../ui'
import { tr, trf } from '../../i18n'
import type { TodayPrimaryActionParams, TodayPrimaryActionResponse } from '../../services/todayApi'
import { apiFetch } from '../../services/apiClient'
import s from './today.module.css'

export interface TodayPrimaryActionCardProps {
  data?: TodayPrimaryActionResponse
  loading: boolean
  adjusting?: boolean
  adjustment?: TodayPrimaryActionParams
  onAdjust?: (next: TodayPrimaryActionParams) => void
  onResetAdjustment?: () => void
  onEditNextFocus?: () => void
  onViewBasis?: () => void
}

export function TodayPrimaryActionCard({
  data,
  loading,
  adjusting = false,
  adjustment,
  onAdjust,
  onResetAdjustment,
  onEditNextFocus,
  onViewBasis,
}: TodayPrimaryActionCardProps) {
  const navigate = useNavigate()
  const [adjustOpen, setAdjustOpen] = useState(false)
  const [basisOpen, setBasisOpen] = useState(false)

  if (loading && !data) {
    return (
      <section className={s.primaryHero} aria-busy="true" aria-label={tr('今日主行动')}>
        <Skeleton width={96} height={22} radius={999} />
        <Skeleton width="62%" height={28} style={{ marginTop: 12 }} />
        <Skeleton width="84%" height={16} style={{ marginTop: 10 }} />
        <Skeleton width={160} height={40} radius={10} style={{ marginTop: 18 }} />
      </section>
    )
  }

  const action = data?.primary_action
  if (!action) return null

  const counts = data?.counts
  const actionId = typeof action.meta?.action_id === 'string' ? action.meta.action_id : null
  const applied = data?.adjustment_applied
  const isAdjusted = Boolean(
    applied?.adjusted ||
      adjustment?.available_minutes != null ||
      adjustment?.exclude_action_id ||
      adjustment?.skip_review_today ||
      adjustment?.goal_id != null,
  )
  const isTenMin = adjustment?.available_minutes === 10
  const isSkipReview = Boolean(adjustment?.skip_review_today)
  const basisText = data?.reason || action.handoff
  const briefFocus = data?.evidence?.rolling_brief_focus

  const badgeTone =
    action.kind === 'due_retest'
      ? 'evidence'
      : action.kind === 'continue_chapter'
        ? 'ink'
        : 'neutral'
  const Icon =
    action.kind === 'due_retest'
      ? BookOpenCheck
      : action.kind === 'continue_chapter'
        ? Sparkles
        : Compass

  const handlePrimaryStart = () => {
    if (actionId && typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      const startPayload: Record<string, unknown> = {
        action_id: actionId,
        request_id: crypto.randomUUID(),
      }
      if (typeof adjustment?.available_minutes === 'number') {
        startPayload.available_minutes = adjustment.available_minutes
      }
      if (adjustment?.exclude_action_id) {
        startPayload.exclude_action_id = adjustment.exclude_action_id
      }
      if (adjustment?.skip_review_today) {
        startPayload.skip_review_today = true
      }
      if (typeof adjustment?.goal_id === 'number') {
        startPayload.goal_id = adjustment.goal_id
      }
      void apiFetch('/api/today/primary-action/start', {
        method: 'POST',
        quiet: true,
        body: JSON.stringify(startPayload),
      }).catch(() => undefined)
    }
    if (action.route) {
      navigate(action.route)
    }
  }

  return (
    <section
      className={s.primaryHero}
      data-kind={action.kind}
      data-adjusted={isAdjusted ? 'true' : undefined}
      aria-label={tr('今日唯一主行动')}
    >
      <div className={s.primaryHeroTop}>
        <Badge tone={badgeTone} icon={<Icon aria-hidden />}>
          {action.badge}
        </Badge>
        {typeof action.estimated_minutes === 'number' && action.estimated_minutes > 0 && (
          <span className={s.primaryHeroEta}>
            <Clock size={12} aria-hidden />
            {trf('约 {0} 分钟', [action.estimated_minutes])}
          </span>
        )}
        {counts && counts.total_due > 0 && action.kind === 'due_retest' && (
          <span className={s.primaryHeroCount}>
            {trf('当前到期 {0} 项', [counts.total_due])}
          </span>
        )}
      </div>

      <h2 className={s.primaryHeroTitle}>{action.title}</h2>
      <p className={s.primaryHeroHandoff}>{action.handoff}</p>

      {isAdjusted && (applied?.fallback_note || applied?.summary) && (
        <p
          role="status"
          style={{
            margin: '0.5rem 0 0',
            fontSize: 'var(--mx-type-caption)',
            color: 'var(--mx-text-3)',
          }}
        >
          {applied.fallback_note || applied.summary}
        </p>
      )}

      <div className={s.primaryHeroActions}>
        <Button
          variant="primary"
          size="lg"
          iconRight={<ArrowRight />}
          disabled={adjusting || !action.route}
          onClick={handlePrimaryStart}
        >
          {action.cta}
        </Button>

        <Button
          variant="secondary"
          size="md"
          icon={<SlidersHorizontal size={14} />}
          aria-expanded={adjustOpen}
          aria-controls="today-primary-adjust-panel"
          onClick={() => setAdjustOpen(open => !open)}
        >
          {tr('调整')}
        </Button>

        {isAdjusted && onResetAdjustment && (
          <Button
            variant="ghost"
            size="sm"
            icon={<RotateCcw size={13} />}
            disabled={adjusting}
            onClick={onResetAdjustment}
          >
            {tr('恢复默认')}
          </Button>
        )}
      </div>

      {adjustOpen && (
        <div
          id="today-primary-adjust-panel"
          role="region"
          aria-label={tr('快速调整今日主行动')}
          style={{
            marginTop: '0.85rem',
            paddingTop: '0.75rem',
            borderTop: '1px solid var(--mx-border)',
            display: 'flex',
            flexWrap: 'wrap',
            gap: '0.5rem',
            alignItems: 'center',
          }}
        >
          <Button
            size="sm"
            variant={isTenMin ? 'primary' : 'secondary'}
            aria-pressed={isTenMin}
            disabled={adjusting}
            onClick={() =>
              onAdjust?.({
                ...adjustment,
                available_minutes: isTenMin ? null : 10,
              })
            }
          >
            {tr('只有 10 分钟')}
          </Button>

          <Button
            size="sm"
            variant="secondary"
            disabled={adjusting || !actionId}
            onClick={() => {
              if (!actionId) return
              onAdjust?.({
                ...adjustment,
                exclude_action_id: actionId,
              })
            }}
          >
            {tr('换一个')}
          </Button>

          <Button
            size="sm"
            variant={isSkipReview ? 'primary' : 'secondary'}
            aria-pressed={isSkipReview}
            disabled={adjusting}
            onClick={() =>
              onAdjust?.({
                ...adjustment,
                skip_review_today: !isSkipReview,
              })
            }
          >
            {tr('先不复习')}
          </Button>

          <Button
            size="sm"
            variant="secondary"
            disabled={adjusting}
            onClick={() => {
              onEditNextFocus?.()
            }}
          >
            {tr('改下次重点')}
          </Button>

          <Button
            size="sm"
            variant={basisOpen ? 'primary' : 'ghost'}
            aria-pressed={basisOpen}
            onClick={() => {
              setBasisOpen(open => !open)
              onViewBasis?.()
            }}
          >
            {tr('查看依据')}
          </Button>

          {isAdjusted && onResetAdjustment && (
            <Button
              size="sm"
              variant="ghost"
              icon={<RotateCcw size={13} />}
              disabled={adjusting}
              onClick={onResetAdjustment}
            >
              {tr('恢复默认')}
            </Button>
          )}
        </div>
      )}

      {basisOpen && (
        <div
          role="region"
          aria-label={tr('主行动依据')}
          style={{
            marginTop: '0.75rem',
            padding: '0.7rem 0.85rem',
            borderRadius: 'var(--mx-r-md, 10px)',
            border: '1px solid var(--mx-border)',
            background: 'var(--mx-sunken)',
            fontSize: 'var(--mx-type-meta)',
            color: 'var(--mx-text-2)',
            lineHeight: 1.55,
          }}
        >
          <p style={{ margin: 0 }}>{basisText}</p>
          {briefFocus && briefFocus !== action.handoff && (
            <p style={{ margin: '0.35rem 0 0', color: 'var(--mx-text-3)' }}>
              {briefFocus}
            </p>
          )}
          {counts && counts.total_due > 0 && (
            <p style={{ margin: '0.35rem 0 0', color: 'var(--mx-text-3)' }}>
              {trf('当前共有 {0} 项到期内容；首页只呈现 1 个主行动，不要求清空全部积压后再开始。', [counts.total_due])}
            </p>
          )}
        </div>
      )}
    </section>
  )
}
