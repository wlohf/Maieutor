import { useNavigate } from 'react-router-dom'
import { ArrowRight, BookOpenCheck, Clock, Compass, Sparkles } from 'lucide-react'
import { Badge, Button, Skeleton } from '../../ui'
import { tr, trf } from '../../i18n'
import type { TodayPrimaryActionResponse } from '../../services/todayApi'
import { apiFetch } from '../../services/apiClient'
import s from './today.module.css'

export function TodayPrimaryActionCard({
  data,
  loading,
}: {
  data?: TodayPrimaryActionResponse
  loading: boolean
}) {
  const navigate = useNavigate()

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

  return (
    <section
      className={s.primaryHero}
      data-kind={action.kind}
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

      <div className={s.primaryHeroActions}>
        <Button
          variant="primary"
          size="lg"
          iconRight={<ArrowRight />}
          onClick={() => {
            const actionId = action.meta?.action_id
            if (typeof actionId === 'string' && crypto.randomUUID) {
              void apiFetch('/api/today/primary-action/start', {
                method: 'POST', quiet: true,
                body: JSON.stringify({ action_id: actionId, request_id: crypto.randomUUID() }),
              }).catch(() => undefined)
            }
            navigate(action.route)
          }}
        >
          {action.cta}
        </Button>
      </div>
    </section>
  )
}
