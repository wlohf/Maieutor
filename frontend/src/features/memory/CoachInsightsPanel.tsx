import { useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeftRight, Compass, MessageSquare, Sparkles } from 'lucide-react'
import { Badge, Button, Empty, Notice, Skeleton, toast } from '../../ui'
import { qk } from '../../app/queryClient'
import { coachInsightDiscussRoute, safeInternalRoute } from '../../app/coachRoutes'
import { getConversationPath } from '../../services/conversationRoute'
import {
  listCoachInsights,
  refreshCoachInsights,
  respondToCoachInsight,
  type CoachMetacognitiveInsight,
} from '../../services/coachApi'
import { formatStamp } from '../../lib/dates'
import { tr, trf } from '../../i18n'
import s from './memory.module.css'

const STATUS_BADGE: Record<string, { label: string; tone: 'evidence' | 'success' | 'neutral' }> = {
  pending: { label: '待对话', tone: 'evidence' },
  shown: { label: '待对话', tone: 'evidence' },
  discussed: { label: '已深聊', tone: 'success' },
  inaccurate: { label: '已校准', tone: 'neutral' },
  dismissed: { label: '暂不聊', tone: 'neutral' },
  snoozed: { label: '稍后再聊', tone: 'neutral' },
}

export function CoachInsightsPanel() {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const [refreshing, setRefreshing] = useState(false)
  const [noBlindspotMessage, setNoBlindspotMessage] = useState<string | null>(null)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [draftReplies, setDraftReplies] = useState<Record<string, string>>({})

  const insightsQuery = useQuery({
    queryKey: qk.coachInsights('all'),
    queryFn: () => listCoachInsights('all', 20),
    staleTime: 30_000,
    retry: false,
  })

  const items = insightsQuery.data?.items ?? []
  const lastAwakenedAt = insightsQuery.data?.last_awakened_at ?? null

  const invalidateInsights = () => {
    void qc.invalidateQueries({ queryKey: ['coach', 'insights'] })
    void qc.invalidateQueries({ queryKey: qk.coachPreferences })
  }

  const handleRefresh = async () => {
    setRefreshing(true)
    setNoBlindspotMessage(null)
    try {
      const res = await refreshCoachInsights()
      if (!res) {
        toast.error(tr('暂时无法完成旁观者体检，请稍后重试'))
        return
      }
      if (res.no_blindspot_message) {
        setNoBlindspotMessage(res.no_blindspot_message)
      } else if (res.created > 0) {
        toast.success(trf('已提炼 {0} 条新的旁观者洞察', [res.created]))
      } else {
        setNoBlindspotMessage(tr('最近学习节奏比较平稳，暂未发现明显的新盲区。'))
      }
      invalidateInsights()
    } finally {
      setRefreshing(false)
    }
  }

  const handleDiscuss = async (item: CoachMetacognitiveInsight, replyText?: string) => {
    if (busyId) return
    setBusyId(item.id)
    try {
      const trimmed = replyText?.trim()
      const res = await respondToCoachInsight(item.id, {
        action: 'discuss',
        ...(trimmed ? { reply_text: trimmed } : {}),
      })
      if (!res) {
        toast.error(tr('暂时无法开启反思对话，请稍后重试'))
        return
      }
      setDraftReplies(prev => {
        const next = { ...prev }
        delete next[item.id]
        return next
      })
      invalidateInsights()
      navigate(coachInsightDiscussRoute(res))
    } finally {
      setBusyId(null)
    }
  }

  const handleSimpleAction = async (
    item: CoachMetacognitiveInsight,
    action: 'dismiss' | 'inaccurate',
  ) => {
    if (busyId) return
    setBusyId(item.id)
    try {
      const res = await respondToCoachInsight(item.id, { action })
      if (!res) {
        toast.error(tr('暂时无法保存反馈，请稍后重试'))
        return
      }
      toast.success(action === 'inaccurate' ? tr('已记录校准，教练会修正这类判断') : tr('已收起这条洞察'))
      invalidateInsights()
    } finally {
      setBusyId(null)
    }
  }

  const onSubmitReply = (item: CoachMetacognitiveInsight, e: FormEvent) => {
    e.preventDefault()
    void handleDiscuss(item, draftReplies[item.id] ?? '')
  }

  return (
    <div className={s.insightsPanel}>
      <div className={s.insightsHead}>
        <div>
          <h2 className={s.insightsHeadTitle}>教练旁观者洞察</h2>
          <p className={s.insightsHeadLead}>
            跨对话、错题、复测与番茄钟静默观察学习盲区，并用《高绩效教练》的方式与你一起校准方法。
          </p>
          {lastAwakenedAt && (
            <div className={s.insightsHeadMeta}>
              {trf('最近后台体检：{0}', [formatStamp(lastAwakenedAt)])}
            </div>
          )}
        </div>
        <Button
          size="sm"
          variant="secondary"
          icon={<Sparkles />}
          loading={refreshing}
          onClick={() => void handleRefresh()}
        >
          请教练做一次旁观者体检
        </Button>
      </div>

      {noBlindspotMessage && (
        <Notice tone="ink" title="旁观者体检完成">
          {noBlindspotMessage}
        </Notice>
      )}

      {insightsQuery.isLoading ? (
        <div className={s.skel} aria-busy="true" aria-label="正在加载旁观者洞察">
          {[0, 1].map(i => (
            <Skeleton key={i} height={140} radius={14} />
          ))}
        </div>
      ) : items.length === 0 ? (
        <Empty
          icon={<Compass />}
          title="暂时没有待深聊的旁观者洞察"
          body="会话结算或每日学习结束后，教练会在后台安静梳理学习规律与盲区；也可以随时点击右上角请教练做一次旁观者体检。"
          actions={
            <Button
              size="sm"
              variant="secondary"
              icon={<Sparkles />}
              loading={refreshing}
              onClick={() => void handleRefresh()}
            >
              请教练做一次旁观者体检
            </Button>
          }
        />
      ) : (
        <div className={s.insightsList}>
          {items.map(item => {
            const st = STATUS_BADGE[item.status] ?? { label: '待对话', tone: 'evidence' as const }
            const isTransfer = item.pattern_type === 'cross_domain_transfer' || Boolean(item.transfer_bridge)
            const isActionable = item.status === 'pending' || item.status === 'shown' || item.status === 'snoozed'
            const isBusy = busyId === item.id

            return (
              <article
                key={item.id}
                className={s.insightCard}
                data-severity={item.severity}
                data-pattern={item.pattern_type}
                aria-label={item.title}
              >
                <div className={s.insightMeta}>
                  <span
                    className={s.patternChip}
                    data-transfer={isTransfer || undefined}
                    data-high={item.severity === 'high' || undefined}
                  >
                    {item.pattern_label}
                  </span>
                  <Badge tone={st.tone}>{tr(st.label)}</Badge>
                  <time className={s.insightTime} dateTime={item.created_at}>
                    {formatStamp(item.created_at)}
                  </time>
                </div>

                <h3 className={s.insightTitle}>{item.title}</h3>
                <p className={s.insightObservation}>{item.observation}</p>

                {item.evidence_refs.length > 0 && (
                  <div className={s.insightEvidence} aria-label="观察依据">
                    {item.evidence_refs.map(ref => {
                      const route = safeInternalRoute(ref.route)
                      return route ? (
                        <button
                          key={`${ref.type}:${ref.id}`}
                          type="button"
                          className={s.evidenceChip}
                          onClick={() => navigate(route)}
                        >
                          {ref.label}
                        </button>
                      ) : (
                        <span key={`${ref.type}:${ref.id}`} className={s.evidenceChip}>
                          {ref.label}
                        </span>
                      )
                    })}
                  </div>
                )}

                {item.transfer_bridge && (
                  <div className={s.transferBridge} aria-label="跨学科结构迁移卡">
                    <span className={s.bridgeKicker}>
                      <ArrowLeftRight size={14} aria-hidden />
                      跨学科结构迁移
                    </span>
                    <div className={s.bridgeNodes}>
                      <div className={s.bridgeNode}>
                        <span className={s.bridgeDomain}>{item.transfer_bridge.source_domain}</span>
                        <strong className={s.bridgeConcept}>{item.transfer_bridge.source_concept}</strong>
                        {item.transfer_bridge.source_material_title && (
                          <span className={s.bridgeMaterial}>{item.transfer_bridge.source_material_title}</span>
                        )}
                      </div>
                      <span className={s.bridgeConnector} aria-hidden>
                        <ArrowLeftRight size={16} />
                      </span>
                      <div className={s.bridgeNode}>
                        <span className={s.bridgeDomain}>{item.transfer_bridge.target_domain}</span>
                        <strong className={s.bridgeConcept}>{item.transfer_bridge.target_concept}</strong>
                      </div>
                    </div>
                    <div className={s.bridgeDetails}>
                      <div className={s.bridgeDetail}>
                        <span className={s.bridgeDetailLabel}>底层共通机制</span>
                        <p>{item.transfer_bridge.shared_mechanism}</p>
                      </div>
                      <div className={s.bridgeDetail}>
                        <span className={s.bridgeDetailLabel}>关键边界差异</span>
                        <p>{item.transfer_bridge.key_difference}</p>
                      </div>
                    </div>
                  </div>
                )}

                <div className={s.reflectionBox}>
                  <span className={s.reflectionLabel}>教练追问</span>
                  <p className={s.reflectionQuestion}>{item.reflection_question}</p>
                </div>

                <div className={s.insightFooter}>
                  {item.status === 'discussed' && typeof item.conversation_id === 'number' && item.conversation_id > 0 ? (
                    <div className={s.insightSecondary}>
                      <Button
                        size="sm"
                        variant="secondary"
                        icon={<MessageSquare />}
                        onClick={() => navigate(getConversationPath(item.conversation_id!))}
                      >
                        继续上次复盘对话
                      </Button>
                    </div>
                  ) : isActionable ? (
                    <>
                      {item.quick_replies.length > 0 && (
                        <div className={s.quickReplies}>
                          {item.quick_replies.map(reply => (
                            <button
                              key={reply}
                              type="button"
                              className={s.quickReplyBtn}
                              disabled={isBusy}
                              onClick={() => void handleDiscuss(item, reply)}
                            >
                              {reply}
                            </button>
                          ))}
                        </div>
                      )}
                      <form className={s.replyForm} onSubmit={e => onSubmitReply(item, e)}>
                        <input
                          type="text"
                          className={s.replyInput}
                          aria-label={tr('回复教练反思问题')}
                          placeholder={tr('回复教练，开启 GROW 反思对话…')}
                          value={draftReplies[item.id] ?? ''}
                          disabled={isBusy}
                          onChange={e => setDraftReplies(prev => ({ ...prev, [item.id]: e.target.value }))}
                        />
                        <Button type="submit" size="sm" variant="primary" loading={isBusy}>
                          开启反思对话
                        </Button>
                      </form>
                      <div className={s.insightSecondary}>
                        <Button
                          size="sm"
                          variant="ghost"
                          disabled={isBusy}
                          onClick={() => void handleSimpleAction(item, 'dismiss')}
                        >
                          暂不聊
                        </Button>
                        <Button
                          size="sm"
                          variant="ghost"
                          disabled={isBusy}
                          onClick={() => void handleSimpleAction(item, 'inaccurate')}
                        >
                          这次看偏了
                        </Button>
                      </div>
                    </>
                  ) : null}
                </div>
              </article>
            )
          })}
        </div>
      )}
    </div>
  )
}
