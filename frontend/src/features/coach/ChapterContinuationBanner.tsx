import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowRight, ChevronDown, ChevronRight, CornerUpLeft, History, Sparkles } from 'lucide-react'
import { tr, trf } from '../../i18n'
import { Button, toast } from '../../ui'
import {
  continueChapterInNewWindow,
  getChapterHandoff,
  type ChapterHandoffInfo,
} from '../../services/conversationApi'
import { getConversationPath } from '../../services/conversationRoute'
import { getApiErrorMessage } from '../../services/apiClient'
import { qk } from '../../app/queryClient'
import s from './settlement.module.css'

export function ChapterContinuationBanner({
  conversationId,
  chapterId,
  messageCount,
}: {
  conversationId: number
  chapterId: number
  messageCount: number
}) {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const [expanded, setExpanded] = useState(false)
  const [openingNew, setOpeningNew] = useState(false)

  const handoffQuery = useQuery<ChapterHandoffInfo>({
    queryKey: ['conversation', 'chapter-handoff', conversationId, messageCount],
    queryFn: () => getChapterHandoff(conversationId),
    enabled: conversationId > 0 && chapterId > 0,
    staleTime: 20_000,
  })

  const info = handoffQuery.data
  if (!info) return null

  const showLongNudge = Boolean(info.should_suggest_fresh_window || messageCount >= 40)
  const showHandoff = Boolean(info.has_handoff && (info.handoff || info.source_conversation_id))
  if (!showLongNudge && !showHandoff) return null

  const handleOpenFreshWindow = async () => {
    if (openingNew) return
    setOpeningNew(true)
    try {
      const res = await continueChapterInNewWindow(conversationId)
      await qc.invalidateQueries({ queryKey: qk.conversations() })
      await qc.invalidateQueries({ queryKey: ['conversations', 'chapter', chapterId] })
      toast.success(tr('已为你开启清爽新窗口，并自动继承本章进度与原话上下文'))
      navigate(getConversationPath(res.conversation.id))
    } catch (error) {
      toast.error(getApiErrorMessage(error, tr('开启新窗口失败，请稍后重试')))
    } finally {
      setOpeningNew(false)
    }
  }

  const handoff = info.handoff

  return (
    <div className={s.continuationStack}>
      {showLongNudge && (
        <div className={s.nudgeBanner} role="region" aria-label={tr('开启清爽新窗口继续学本章')}>
          <div className={s.nudgeText}>
            <Sparkles size={15} aria-hidden />
            <span>
              {tr('当前对话较长，开启清爽新窗口继续学本章（自动继承全部进度与上下文）')}
            </span>
          </div>
          <Button
            size="sm"
            variant="secondary"
            loading={openingNew}
            onClick={() => void handleOpenFreshWindow()}
          >
            <span>{tr('开启清爽新窗口')}</span>
            <ArrowRight size={13} aria-hidden />
          </Button>
        </div>
      )}

      {showHandoff && (
        <section className={s.handoffCard} aria-label={tr('已自动衔接上次进度')}>
          <button
            type="button"
            className={s.handoffToggle}
            aria-expanded={expanded}
            onClick={() => setExpanded(v => !v)}
          >
            <span className={s.handoffHeadLeft}>
              <History size={14} aria-hidden />
              <strong>{tr('已自动衔接上次进度')}</strong>
              {handoff?.current_stop_point && (
                <span className={s.handoffStopPreview}>{handoff.current_stop_point}</span>
              )}
            </span>
            {expanded ? <ChevronDown size={14} aria-hidden /> : <ChevronRight size={14} aria-hidden />}
          </button>

          {expanded && (
            <div className={s.handoffBody}>
              {handoff?.current_stop_point && (
                <div className={s.handoffRow}>
                  <span className={s.handoffLabel}>{tr('当前停点：')}</span>
                  <span>{handoff.current_stop_point}</span>
                </div>
              )}
              {handoff?.mastered_points && handoff.mastered_points.length > 0 && (
                <div className={s.handoffRow}>
                  <span className={s.handoffLabel}>{tr('已掌握：')}</span>
                  <span>{handoff.mastered_points.join(' · ')}</span>
                </div>
              )}
              {handoff?.pending_checks && handoff.pending_checks.length > 0 && (
                <div className={s.handoffRow}>
                  <span className={s.handoffLabel}>{tr('待验证点：')}</span>
                  <span>{handoff.pending_checks.join(' · ')}</span>
                </div>
              )}
              {handoff?.unresolved_confusions && handoff.unresolved_confusions.length > 0 && (
                <div className={s.handoffRow}>
                  <span className={s.handoffLabel}>{tr('未解疑惑：')}</span>
                  <div className={s.handoffLinks}>
                    {handoff.unresolved_confusions.map((item, idx) => {
                      const targetConv = item.conversation_id ?? info.source_conversation_id
                      const targetMsg = item.message_ids?.[0]
                      return targetConv ? (
                        <button
                          key={`${item.topic}-${idx}`}
                          type="button"
                          className={s.inlineActionBtn}
                          onClick={() =>
                            navigate(
                              `${getConversationPath(targetConv)}${targetMsg ? `?highlight_msg=${targetMsg}` : ''}`,
                            )
                          }
                        >
                          <CornerUpLeft size={11} aria-hidden />
                          <span>{item.topic}</span>
                        </button>
                      ) : (
                        <span key={`${item.topic}-${idx}`}>{item.topic}</span>
                      )
                    })}
                  </div>
                </div>
              )}
              {info.source_conversation_id && (
                <div className={s.handoffLinks}>
                  <button
                    type="button"
                    className={s.inlineActionBtn}
                    onClick={() => navigate(getConversationPath(info.source_conversation_id!))}
                  >
                    <CornerUpLeft size={12} aria-hidden />
                    <span>
                      {info.verbatim_tail_count > 0
                        ? trf('查看上一窗口原话（已热加载最近 {0} 条）', [info.verbatim_tail_count])
                        : tr('查看上一窗口原话')}
                    </span>
                  </button>
                </div>
              )}
            </div>
          )}
        </section>
      )}
    </div>
  )
}
