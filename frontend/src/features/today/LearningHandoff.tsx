import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { ArrowRight, Bookmark, CheckCircle2, CircleAlert, RefreshCw, Sparkles } from 'lucide-react'
import { Button, Dialog, IconButton, Skeleton } from '../../ui'
import { tr, trf } from '../../i18n'
import { useAuthStore } from '../../stores/authStore'
import { getApiErrorMessage } from '../../services/apiClient'
import {
  getAutoDailyHandoff,
  type AutoDailyHandoffResponse,
  type HandoffEvidence,
} from '../../services/learningHandoffApi'
import s from './handoff.module.css'

const refLabels: Record<HandoffEvidence['kind'], string> = {
  note: '笔记',
  anki_card: '记忆卡',
  concept: '知识点',
  task: '任务',
  evaluation: '评估',
  session: '学习会话',
  roadmap: '学习路线',
}

function References({ refs }: { refs: HandoffEvidence[] }) {
  if (!refs.length) return null
  return (
    <details className={s.references}>
      <summary>{trf('关联证据（{0}）', [refs.length])}</summary>
      <ul>
        {refs.map(ref => (
          <li key={`${ref.kind}:${ref.id}`}>
            {tr(refLabels[ref.kind])} #{ref.id}
          </li>
        ))}
      </ul>
    </details>
  )
}

export function LearningHandoff() {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const owner = useAuthStore(st => st.user?.id)
  const [detailOpen, setDetailOpen] = useState(false)
  const [refreshing, setRefreshing] = useState(false)

  const queryKey = ['auto-daily-handoff', owner] as const
  const autoQuery = useQuery<AutoDailyHandoffResponse>({
    queryKey,
    queryFn: () => getAutoDailyHandoff(false),
    staleTime: 60_000,
    refetchOnWindowFocus: false,
  })

  const handleRefresh = async () => {
    if (refreshing) return
    setRefreshing(true)
    try {
      const fresh = await getAutoDailyHandoff(true)
      qc.setQueryData(queryKey, fresh)
    } finally {
      setRefreshing(false)
    }
  }

  const data = autoQuery.data
  const card = data?.status === 'ready' ? data.handoff : null

  if (autoQuery.isLoading) {
    return (
      <section className={s.card} aria-label={tr('今日学习交接')}>
        <Skeleton height={86} radius={12} />
      </section>
    )
  }

  if (autoQuery.isError) {
    return (
      <section className={s.card} aria-label={tr('今日学习交接')}>
        <div className={s.emptyRow}>
          <span className={s.emptyText}>{getApiErrorMessage(autoQuery.error, '今日学习交接卡暂时无法读取。')}</span>
          <Button size="sm" variant="ghost" onClick={() => void autoQuery.refetch()}>
            {tr('重试')}
          </Button>
        </div>
      </section>
    )
  }

  if (!card || !data) {
    return (
      <section className={s.card} aria-label={tr('今日学习交接')}>
        <div className={s.emptyRow}>
          <div className={s.emptyMain}>
            <span className={s.iconBadge} aria-hidden>
              <Bookmark size={15} />
            </span>
            <div>
              <h3 className={s.cardTitle}>{tr('今日学习交接')}</h3>
              <p className={s.emptyText}>
                {tr('开始一段对话学习后，AI 会在后台自动整理断点与明日续学建议，无需手动填写。')}
              </p>
            </div>
          </div>
          <Button size="sm" variant="editorial" icon={<ArrowRight />} onClick={() => navigate('/')}>
            {tr('去和教练学一会')}
          </Button>
        </div>
      </section>
    )
  }

  const sourceTag =
    data.generated_by === 'ai'
      ? tr('AI 自动整理')
      : data.generated_by === 'heuristic'
        ? tr('后台自动汇总')
        : tr('已同步交接')

  const hasDetail =
    card.completed.length > 2
    || card.pending_verification.length > 2
    || card.evidence_refs.length > 0

  return (
    <section className={s.card} aria-label={tr('今日学习交接')}>
      <header className={s.cardHead}>
        <div className={s.cardHeadLeft}>
          <span className={s.iconBadge} aria-hidden>
            <Bookmark size={15} />
          </span>
          <h3 className={s.cardTitle}>{tr('今日学习交接')}</h3>
          <span className={s.aiPill}>
            <Sparkles size={11} aria-hidden />
            <span>{sourceTag}</span>
          </span>
          <span className={s.dateText}>
            {data.is_today ? tr('今日最新') : data.study_date}
            {data.goal_title ? ` · ${data.goal_title}` : ''}
          </span>
        </div>
        <div className={s.cardHeadActions}>
          <IconButton
            label={tr('重新整理交接卡')}
            size="sm"
            disabled={refreshing}
            onClick={() => void handleRefresh()}
          >
            <RefreshCw className={refreshing ? s.spinning : undefined} />
          </IconButton>
          {hasDetail && (
            <Button size="sm" variant="ghost" onClick={() => setDetailOpen(true)}>
              {tr('查看详情')}
            </Button>
          )}
          <Button
            size="sm"
            variant="editorial"
            icon={<ArrowRight />}
            onClick={() => navigate(data.continue_route || '/')}
          >
            {tr('直接续学')}
          </Button>
        </div>
      </header>

      <div className={s.summaryBody}>
        <div className={s.nextBox}>
          <div className={s.nextMeta}>
            <strong>{card.next_lesson}</strong>
            <span>{card.stage}</span>
          </div>
          <p className={s.nextStep}>{card.next_step}</p>
        </div>

        {(card.completed.length > 0 || card.pending_verification.length > 0) && (
          <div className={s.columns}>
            {card.completed.length > 0 && (
              <div className={s.colBlock}>
                <span className={s.colLabel}>
                  <CheckCircle2 size={13} aria-hidden />
                  <span>{tr('今日拿下')}</span>
                </span>
                <ul className={s.bulletList}>
                  {card.completed.slice(0, 2).map(item => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
              </div>
            )}
            {card.pending_verification.length > 0 && (
              <div className={s.colBlock}>
                <span className={s.colLabel} data-tone="pending">
                  <CircleAlert size={13} aria-hidden />
                  <span>{tr('明日先验收')}</span>
                </span>
                <ul className={s.bulletList}>
                  {card.pending_verification.slice(0, 2).map(item => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        )}
      </div>

      <Dialog
        open={detailOpen}
        onOpenChange={setDetailOpen}
        width={35}
        title={tr('今日学习交接')}
        description={tr('由 AI 根据学习记录在后台自动整理，无需手动填写。')}
      >
        <div className={s.saved}>
          <span className={s.meta}>
            {data.study_date} · {sourceTag}
            {data.goal_title ? ` · ${data.goal_title}` : ''}
          </span>
          <h4>{card.next_lesson}</h4>
          <p className={s.meta}>{card.stage}</p>
          <p>
            <b>{tr('下次从这里继续')}</b>
            <br />
            {card.next_step}
          </p>
          {card.completed.length > 0 && (
            <div>
              <b>{tr('本次已完成')}</b>
              <ul>
                {card.completed.map(x => (
                  <li key={x}>{x}</li>
                ))}
              </ul>
            </div>
          )}
          {card.pending_verification.length > 0 && (
            <div>
              <b>{tr('尚未验收')}</b>
              <ul>
                {card.pending_verification.map(x => (
                  <li key={x}>{x}</li>
                ))}
              </ul>
            </div>
          )}
          <References refs={card.evidence_refs} />
        </div>
      </Dialog>
    </section>
  )
}
