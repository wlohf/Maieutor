import { useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeftRight, CheckSquare, Compass, MessageSquare, Sparkles, Trash2 } from 'lucide-react'
import { Badge, Button, Checkbox, Confirm, Empty, IconButton, Notice, Skeleton, toast } from '../../ui'
import { qk } from '../../app/queryClient'
import { coachInsightDiscussRoute, safeInternalRoute } from '../../app/coachRoutes'
import { getConversationPath } from '../../services/conversationRoute'
import {
  batchDeleteCoachInsights,
  deleteCoachInsight,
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
  const [removing, setRemoving] = useState<CoachMetacognitiveInsight | null>(null)
  const [selectMode, setSelectMode] = useState(false)
  const [selectedIds, setSelectedIds] = useState<Set<string>>(() => new Set())
  const [batchConfirmOpen, setBatchConfirmOpen] = useState(false)
  const [batchDeleting, setBatchDeleting] = useState(false)

  const insightsQuery = useQuery({
    queryKey: qk.coachInsights('all'),
    queryFn: () => listCoachInsights('all', 20),
    staleTime: 30_000,
    retry: false,
  })

  const items = insightsQuery.data?.items ?? []
  const lastAwakenedAt = insightsQuery.data?.last_awakened_at ?? null
  const allIds = items.map(i => i.id)
  const selectedCount = allIds.filter(id => selectedIds.has(id)).length
  const allSelected = allIds.length > 0 && selectedCount === allIds.length

  const invalidateInsights = () => {
    void qc.invalidateQueries({ queryKey: ['coach', 'insights'] })
    void qc.invalidateQueries({ queryKey: qk.coachPreferences })
  }

  const toggleSelectMode = () => {
    setSelectMode(v => !v)
    setSelectedIds(new Set())
  }

  const toggleItem = (id: string, checked: boolean) => {
    setSelectedIds(prev => {
      const next = new Set(prev)
      if (checked) next.add(id)
      else next.delete(id)
      return next
    })
  }

  const toggleSelectAll = () => {
    if (allSelected) setSelectedIds(new Set())
    else setSelectedIds(new Set(allIds))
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

  const handleDeleteOne = async () => {
    if (!removing) return
    const ok = await deleteCoachInsight(removing.id)
    if (!ok) {
      toast.error(tr('删除失败，请稍后重试'))
      throw new Error('delete insight failed')
    }
    setSelectedIds(prev => {
      const next = new Set(prev)
      next.delete(removing.id)
      return next
    })
    toast.success(tr('洞察已删除'))
    invalidateInsights()
  }

  const handleBatchDelete = async () => {
    const ids = allIds.filter(id => selectedIds.has(id))
    if (ids.length === 0) return
    setBatchDeleting(true)
    try {
      const res = await batchDeleteCoachInsights(ids)
      if (!res) {
        toast.error(tr('批量删除失败，请稍后重试'))
        throw new Error('batch delete insights failed')
      }
      setSelectedIds(new Set())
      setSelectMode(false)
      toast.success(trf('已删除 {0} 条洞察', [res.deleted_count]))
      invalidateInsights()
    } finally {
      setBatchDeleting(false)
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
          {lastAwakenedAt && (
            <div className={s.insightsHeadMeta}>
              {trf('最近后台体检：{0}', [formatStamp(lastAwakenedAt)])}
            </div>
          )}
        </div>
        <div className={s.toolbarActions}>
          {items.length > 0 && (
            <Button
              size="sm"
              variant={selectMode ? 'primary' : 'ghost'}
              icon={<CheckSquare />}
              onClick={toggleSelectMode}
            >
              {selectMode ? '完成选择' : '批量管理'}
            </Button>
          )}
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
      </div>

      {selectMode && items.length > 0 && (
        <div className={s.batchBar} role="region" aria-label={tr('批量操作栏')}>
          <div className={s.batchBarLeft}>
            <Checkbox
              checked={allSelected}
              indeterminate={selectedCount > 0 && !allSelected}
              onCheckedChange={toggleSelectAll}
              label={allSelected ? tr('取消全选') : tr('全选当前列表')}
            />
            <span className={s.batchCount}>{trf('已选 {0} 条', [selectedCount])}</span>
          </div>
          <div className={s.batchBarRight}>
            <Button size="sm" variant="ghost" onClick={toggleSelectMode}>
              取消
            </Button>
            <Button
              size="sm"
              variant="danger"
              icon={<Trash2 />}
              disabled={selectedCount === 0}
              loading={batchDeleting}
              onClick={() => setBatchConfirmOpen(true)}
            >
              {selectedCount > 0 ? trf('批量删除 ({0})', [selectedCount]) : tr('批量删除')}
            </Button>
          </div>
        </div>
      )}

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
          body={
            lastAwakenedAt
              ? trf('最近一次后台体检（{0}）已完成，暂未发现明显盲区；你可以继续当前节奏，或随时手动请教练重新体检。', [formatStamp(lastAwakenedAt)])
              : tr('会话结算或每日学习结束后，教练会在后台安静梳理学习规律与盲区；也可以随时点击右上角请教练做一次旁观者体检。')
          }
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
            const isSelected = selectedIds.has(item.id)

            return (
              <article
                key={item.id}
                className={s.insightCard}
                data-severity={item.severity}
                data-pattern={item.pattern_type}
                data-selected={isSelected || undefined}
                aria-label={item.title}
              >
                <div className={s.insightMeta}>
                  {selectMode && (
                    <Checkbox
                      checked={isSelected}
                      onCheckedChange={checked => toggleItem(item.id, checked)}
                      label={<span className={s.srOnly}>{item.title}</span>}
                    />
                  )}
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
                  {!selectMode && (
                    <IconButton
                      label={tr('删除这条洞察')}
                      size="sm"
                      disabled={isBusy}
                      onClick={() => setRemoving(item)}
                    >
                      <Trash2 />
                    </IconButton>
                  )}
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

      <Confirm
        open={Boolean(removing)}
        onOpenChange={open => !open && setRemoving(null)}
        tone="danger"
        title={tr('删除这条旁观者洞察？')}
        description={tr('删除后不可恢复，已开启的复盘对话与原始学习记录不受影响。')}
        confirmLabel={tr('删除')}
        onConfirm={handleDeleteOne}
      />

      <Confirm
        open={batchConfirmOpen}
        onOpenChange={setBatchConfirmOpen}
        tone="danger"
        title={trf('删除选中的 {0} 条洞察？', [selectedCount])}
        description={tr('删除后不可恢复，已开启的复盘对话与原始学习记录不受影响。')}
        confirmLabel={tr('批量删除')}
        onConfirm={handleBatchDelete}
      />
    </div>
  )
}
