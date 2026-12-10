import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { CheckCircle2, CornerUpLeft, Sparkles, X } from 'lucide-react'
import { tr, trf } from '../../i18n'
import { Badge, Button, toast } from '../../ui'
import {
  getConversationSettlement,
  settleConversation,
  type ConversationSettlement,
  type SessionSettleResult,
} from '../../services/conversationApi'
import { retractAnkiCard } from '../../services/ankiApi'
import { retractWrongQuestion } from '../../services/wrongQuestionApi'
import { getApiErrorMessage } from '../../services/apiClient'
import { syncEngine } from '../../sync/SyncEngine'
import s from './settlement.module.css'

export interface ConversationSettlementController {
  cards: ConversationSettlement['cards']
  wrongQuestions: ConversationSettlement['wrong_questions']
  unsettled: number
  settling: boolean
  lastResult: SessionSettleResult | null
  busyKey: string | null
  retractedCount: number
  hasItems: boolean
  handleSettle: () => Promise<void>
  handleRetractCard: (cardId: number) => Promise<void>
  handleRetractWrongQuestion: (wqId: number) => Promise<void>
}

export function useConversationSettlement({
  conversationId,
  messageCount,
  disabled,
}: {
  conversationId: number | null
  messageCount: number
  disabled?: boolean
}): ConversationSettlementController {
  const qc = useQueryClient()
  const [settling, setSettling] = useState(false)
  const [lastResult, setLastResult] = useState<SessionSettleResult | null>(null)
  const [busyKey, setBusyKey] = useState<string | null>(null)

  const activeConversationId = conversationId && conversationId > 0 ? conversationId : 0

  const settlementQuery = useQuery<ConversationSettlement>({
    queryKey: ['conversation', 'settlement', activeConversationId, messageCount],
    queryFn: () => getConversationSettlement(activeConversationId),
    enabled: activeConversationId > 0 && messageCount >= 2,
    staleTime: 15_000,
  })

  const data = settlementQuery.data
  const cards = data?.cards ?? []
  const wrongQuestions = data?.wrong_questions ?? []
  const unsettled = data?.unsettled_message_count ?? 0

  const handleSettle = async () => {
    if (!activeConversationId || settling || disabled) return
    setSettling(true)
    try {
      const res = await settleConversation(activeConversationId)
      setLastResult(res)
      await qc.invalidateQueries({ queryKey: ['conversation', 'settlement', activeConversationId] })
      await qc.invalidateQueries({ queryKey: ['conversation', 'chapter-handoff', activeConversationId] })
      void syncEngine.syncAll()

      const createdTotal = (res.created_cards?.length ?? 0) + (res.created_wrong_questions?.length ?? 0)
      const retractedTotal = (res.retracted_card_ids?.length ?? 0) + (res.retracted_wrong_question_ids?.length ?? 0)
      if (res.status === 'nothing_to_settle') {
        toast.info(tr('本节最新消息已经结算过了'))
      } else if (createdTotal === 0 && retractedTotal === 0) {
        toast.success(tr('已完成本节小结：本次对话理解清晰，没有新增误判卡'))
      } else if (retractedTotal > 0 && createdTotal === 0) {
        toast.success(trf('已根据你的最新澄清自动撤回 {0} 张早先误判卡', [retractedTotal]))
      } else {
        toast.success(trf('本节小结已生效：沉淀 {0} 条复习卡（可随时溯源或一键移出）', [createdTotal]))
      }
    } catch (error) {
      toast.error(getApiErrorMessage(error, tr('生成本节小结失败，请稍后重试')))
    } finally {
      setSettling(false)
    }
  }

  const handleRetractCard = async (cardId: number) => {
    const key = `card:${cardId}`
    if (busyKey || !activeConversationId) return
    setBusyKey(key)
    try {
      await retractAnkiCard(cardId, '会话沉淀条一键标记误判')
      await qc.invalidateQueries({ queryKey: ['conversation', 'settlement', activeConversationId] })
      void syncEngine.syncAll()
      toast.success(tr('已标记为误判并移出复习队列，后续不再重复沉淀'))
    } catch (error) {
      toast.error(getApiErrorMessage(error, tr('移出失败，请稍后重试')))
    } finally {
      setBusyKey(null)
    }
  }

  const handleRetractWrongQuestion = async (wqId: number) => {
    const key = `wq:${wqId}`
    if (busyKey || !activeConversationId) return
    setBusyKey(key)
    try {
      await retractWrongQuestion(wqId, '会话沉淀条一键标记误判')
      await qc.invalidateQueries({ queryKey: ['conversation', 'settlement', activeConversationId] })
      void syncEngine.syncAll()
      toast.success(tr('已标记为误判并移出错题队列，后续不再重复沉淀'))
    } catch (error) {
      toast.error(getApiErrorMessage(error, tr('移出失败，请稍后重试')))
    } finally {
      setBusyKey(null)
    }
  }

  const retractedCount = (lastResult?.retracted_card_ids?.length ?? 0) + (lastResult?.retracted_wrong_question_ids?.length ?? 0)
  const hasItems = cards.length > 0 || wrongQuestions.length > 0

  return {
    cards,
    wrongQuestions,
    unsettled,
    settling,
    lastResult,
    busyKey,
    retractedCount,
    hasItems,
    handleSettle,
    handleRetractCard,
    handleRetractWrongQuestion,
  }
}

export function SessionSettlementBar({
  conversationId,
  messageCount,
  disabled,
  onJumpToMessage,
  settlement,
  hideIdleBar = false,
}: {
  conversationId: number
  messageCount: number
  disabled?: boolean
  onJumpToMessage: (messageId: number) => void
  settlement?: ConversationSettlementController
  hideIdleBar?: boolean
}) {
  const internal = useConversationSettlement({
    conversationId: settlement ? null : conversationId,
    messageCount: settlement ? 0 : messageCount,
    disabled,
  })
  const ctrl = settlement ?? internal
  const {
    cards,
    wrongQuestions,
    unsettled,
    settling,
    lastResult,
    busyKey,
    retractedCount,
    hasItems,
    handleSettle,
    handleRetractCard,
    handleRetractWrongQuestion,
  } = ctrl

  if (hideIdleBar && !hasItems && retractedCount === 0) {
    return null
  }

  return (
    <section className={s.settlementWrap} aria-label={tr('本节沉淀条')}>
      {(!hideIdleBar || hasItems) && (
        <div className={s.settlementBar}>
          <div className={s.settlementLeft}>
            <Sparkles size={15} aria-hidden />
            <span className={s.settlementNote}>
              {hasItems
                ? trf('本节已沉淀 {0} 条错因/复习卡（默认已生效）', [cards.length + wrongQuestions.length])
                : tr('学完这一小节后，可按完整终态整理真正需要复习的错因卡')}
            </span>
            {unsettled > 0 && (
              <span className={s.settlementMeta}>
                {trf('{0} 条待整理', [unsettled])}
              </span>
            )}
          </div>
          {(!hideIdleBar || unsettled > 0) && (
            <Button
              size="sm"
              variant="secondary"
              loading={settling}
              disabled={disabled}
              onClick={() => void handleSettle()}
            >
              {hideIdleBar ? tr('更新本节小结') : tr('本节学完了 · 生成小结')}
            </Button>
          )}
        </div>
      )}

      {retractedCount > 0 && (
        <div className={s.retractBanner} role="status">
          <CheckCircle2 size={14} aria-hidden />
          <span>
            {trf('已根据后续澄清自动撤回 {0} 张早先误判卡', [retractedCount])}
            {lastResult?.retract_reason ? `：${lastResult.retract_reason}` : ''}
          </span>
        </div>
      )}

      {hasItems && (
        <ul className={s.settlementList}>
          {cards.map(card => {
            const firstMsgId = card.evidence_message_ids?.[0]
            return (
              <li key={`card-${card.id}`} className={s.settledCard}>
                <div className={s.settledBody}>
                  <div className={s.settledTop}>
                    <Badge tone={card.distill_tier === 'explicit_self_report' ? 'warning' : 'evidence'}>
                      {card.distill_tier === 'explicit_self_report' ? tr('自述误区对比') : tr('复习卡')}
                    </Badge>
                    <span className={s.settledTitle}>{card.front}</span>
                  </div>
                  <p className={s.settledPreview}>{card.back}</p>
                </div>
                <div className={s.settledActions}>
                  {typeof firstMsgId === 'number' && (
                    <button
                      type="button"
                      className={s.inlineActionBtn}
                      onClick={() => onJumpToMessage(firstMsgId)}
                    >
                      <CornerUpLeft size={12} aria-hidden />
                      <span>{tr('溯源原话')}</span>
                    </button>
                  )}
                  <button
                    type="button"
                    className={`${s.inlineActionBtn} ${s.inlineDangerBtn}`}
                    disabled={busyKey === `card:${card.id}`}
                    onClick={() => void handleRetractCard(card.id)}
                  >
                    <X size={12} aria-hidden />
                    <span>{tr('误判，移出')}</span>
                  </button>
                </div>
              </li>
            )
          })}

          {wrongQuestions.map(wq => {
            const firstMsgId = wq.evidence_message_ids?.[0]
            return (
              <li key={`wq-${wq.id}`} className={s.settledCard}>
                <div className={s.settledBody}>
                  <div className={s.settledTop}>
                    <Badge tone="danger">{tr('错题沉淀')}</Badge>
                    <span className={s.settledTitle}>{wq.content}</span>
                  </div>
                  {wq.answer && <p className={s.settledPreview}>{wq.answer}</p>}
                </div>
                <div className={s.settledActions}>
                  {typeof firstMsgId === 'number' && (
                    <button
                      type="button"
                      className={s.inlineActionBtn}
                      onClick={() => onJumpToMessage(firstMsgId)}
                    >
                      <CornerUpLeft size={12} aria-hidden />
                      <span>{tr('溯源原话')}</span>
                    </button>
                  )}
                  <button
                    type="button"
                    className={`${s.inlineActionBtn} ${s.inlineDangerBtn}`}
                    disabled={busyKey === `wq:${wq.id}`}
                    onClick={() => void handleRetractWrongQuestion(wq.id)}
                  >
                    <X size={12} aria-hidden />
                    <span>{tr('误判，移出')}</span>
                  </button>
                </div>
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}
