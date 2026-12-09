import { useEffect, useRef, useState, type FormEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { ArrowLeftRight, Bot, Compass, Ellipsis } from 'lucide-react'
import { Button, Dialog, toast } from '../../ui'
import { tr } from '../../i18n'
import { localDay, parseServerTime, toLocalDay } from '../../lib/dates'
import { useAuthStore } from '../../stores/authStore'
import { useShell } from '../../app/shell/shellStore'
import { qk } from '../../app/queryClient'
import { coachInsightDiscussRoute, coachNudgeRoute, routeWithCoachAttempt, safeInternalRoute } from '../../app/coachRoutes'
import {
  isSilentPrepNudge, listCoachNudges, markCoachNudgeShown,
  recordCoachNudgeFeedback, startCoachNudgeAction,
  getCoachNudgeDraft, confirmCoachNudgeDraft, getCoachPersonas,
  listCoachInsights, markCoachInsightShown, respondToCoachInsight,
  type CoachFeedbackOutcome, type CoachMetacognitiveInsight, type CoachNudge,
} from '../../services/coachApi'
import s from './coachSuggestion.module.css'

/** Top active metacognitive insight that has not expired yet. */
export function todayCoachInsight(
  rows: CoachMetacognitiveInsight[] | null | undefined,
  now = new Date(),
): CoachMetacognitiveInsight | null {
  return (rows ?? []).find(item => {
    if (item.status !== 'pending' && item.status !== 'shown') return false
    if (!item.expires_at) return true
    const expires = parseServerTime(item.expires_at)
    return expires !== null && expires > now
  }) ?? null
}

/** Only unhandled user-facing proactive suggestions from the user's current local day. */
export function todayCoachSuggestion(rows: CoachNudge[] | null, today = localDay(), now = new Date()): CoachNudge | null {
  return (rows ?? []).find(item => {
    if (item.status !== 'pending' && item.status !== 'shown') return false
    if (isSilentPrepNudge(item)) return false
    const proactive = item.explainability?.proactive
    if (!proactive || !item.created_at) return false
    if (toLocalDay(item.created_at) !== today) return false
    const expires = parseServerTime(item.expires_at)
    return !item.expires_at || (expires !== null && expires > now)
  }) ?? null
}

function evidenceLabel(value: string | number): string {
  const [kind, id] = String(value).split(':')
  const names: Record<string, string> = {
    goal: '目标', task: '任务', evaluation: '评估记录', chapter_quiz: '章节小测', concept: '知识点',
    review_due_count: '到期复习', hypothesis: '学习经验', activity: '学习活动', event: '学习事件',
    memory: '学习记忆',
  }
  if (kind === 'review_due_count') return `${tr('到期复习')} ${id}`
  return names[kind] ? tr(names[kind]) : tr('学习依据')
}

const RESPONSES: Record<'later' | 'irrelevant' | 'too_disruptive', string> = {
  later: '好的，稍后再提醒你',
  irrelevant: '好的，14 天内不再提这个概念',
  too_disruptive: '已记录，之后会减少打扰',
}

export function CoachSuggestion() {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const userId = useAuthStore(state => state.user?.id)
  const [busy, setBusy] = useState(false)
  const [menu, setMenu] = useState(false)
  const [replyText, setReplyText] = useState('')
  const [draftPreview, setDraftPreview] = useState<{ nudgeId: string; draft: Record<string, any> } | null>(null)
  const [handled, setHandled] = useState<{ id: string; message: string } | null>(null)
  const insights = useQuery({
    queryKey: qk.coachInsights('active'),
    queryFn: () => (typeof listCoachInsights === 'function' ? listCoachInsights('active', 5) : Promise.resolve(null)),
    enabled: userId != null,
    staleTime: 20_000,
    refetchOnWindowFocus: true,
    retry: false,
  })
  const list = useQuery({
    queryKey: ['today', 'coach-suggestion', userId],
    queryFn: () => listCoachNudges(undefined, 30),
    enabled: userId != null,
    staleTime: 20_000,
    refetchOnWindowFocus: true,
  })
  const insight = todayCoachInsight(insights.data?.items ?? null)
  const nudge = todayCoachSuggestion(list.data ?? null)
  const personas = useQuery({
    queryKey: ['coach', 'personas', userId],
    queryFn: getCoachPersonas,
    enabled: userId != null && Boolean(nudge || insight),
    staleTime: 60_000,
  })
  const persona = personas.data?.find(item => item.active)?.name
  const reportedShown = useRef(new Set<string>())
  const reportedInsightShown = useRef(new Set<string>())
  useEffect(() => {
    if (!insight || insight.status !== 'pending' || handled || reportedInsightShown.current.has(insight.id)) return
    reportedInsightShown.current.add(insight.id)
    if (typeof markCoachInsightShown === 'function') {
      void markCoachInsightShown(insight.id).then(ok => {
        if (!ok) reportedInsightShown.current.delete(insight.id)
      })
    }
  }, [insight?.id, insight?.status, handled])
  useEffect(() => {
    if (insight || !nudge || nudge.status !== 'pending' || handled || reportedShown.current.has(nudge.id)) return
    reportedShown.current.add(nudge.id)
    void markCoachNudgeShown(nudge.id).then(updated => {
      if (!updated) reportedShown.current.delete(nudge.id)
    })
  }, [insight, nudge?.id, nudge?.status, handled])
  useEffect(() => {
    if (!handled) return
    const id = window.setTimeout(() => setHandled(null), 3000)
    return () => window.clearTimeout(id)
  }, [handled])

  if (!insight && !nudge && !handled) return null

  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ['today', 'coach-suggestion', userId] })
    void qc.invalidateQueries({ queryKey: ['coach', 'insights'] })
    void qc.invalidateQueries({ queryKey: ['agent', 'nudges'] })
    void qc.invalidateQueries({ queryKey: ['notifications'] })
  }

  const discussInsight = async (text?: string) => {
    if (!insight || busy || typeof respondToCoachInsight !== 'function') return
    setBusy(true)
    const trimmed = text?.trim()
    const res = await respondToCoachInsight(insight.id, {
      action: 'discuss',
      ...(trimmed ? { reply_text: trimmed } : {}),
    })
    setBusy(false)
    if (!res) {
      toast.error(tr('暂时无法开启反思对话，请重试'))
      return
    }
    setReplyText('')
    setMenu(false)
    invalidate()
    navigate(coachInsightDiscussRoute(res))
  }

  const insightFeedback = async (action: 'dismiss' | 'inaccurate') => {
    if (!insight || busy || typeof respondToCoachInsight !== 'function') return
    setBusy(true)
    const res = await respondToCoachInsight(insight.id, { action })
    setBusy(false)
    if (!res) {
      toast.error(tr('暂时无法保存反馈，请重试'))
      return
    }
    setHandled({
      id: insight.id,
      message: action === 'inaccurate' ? '已记录校准，教练会修正这类观察' : '好的，先收起这条思考',
    })
    setMenu(false)
    invalidate()
  }

  const onInsightSubmit = (e: FormEvent) => {
    e.preventDefault()
    void discussInsight(replyText)
  }

  const feedback = async (outcome: 'later' | 'irrelevant' | 'too_disruptive') => {
    if (!nudge || busy) return
    setBusy(true)
    const result = await recordCoachNudgeFeedback(nudge.id, { outcome: outcome as CoachFeedbackOutcome })
    setBusy(false)
    if (!result) {
      toast.error(tr('暂时无法保存反馈，请重试'))
      return
    }
    setHandled({ id: nudge.id, message: RESPONSES[outcome] })
    setMenu(false)
    invalidate()
    if (outcome === 'too_disruptive') useShell.getState().openSettings('coach')
  }

  const start = async () => {
    if (!nudge || busy) return
    setBusy(true)
    if (nudge.requires_confirmation && nudge.draft) {
      const preview = await getCoachNudgeDraft(nudge.id)
      setBusy(false)
      if (!preview) {
        toast.error(tr('无法读取待确认方案，请重试'))
        return
      }
      setDraftPreview({ nudgeId: nudge.id, draft: preview.draft })
      return
    }
    const started = await startCoachNudgeAction(nudge.id)
    setBusy(false)
    if (!started) {
      toast.error(tr('建议暂时无法开始，请重试'))
      return
    }
    setHandled({ id: nudge.id, message: '已开始，完成后会记录你的学习进展' })
    invalidate()
    const route = coachNudgeRoute(nudge, started.nudge?.route)
    if (route) navigate(routeWithCoachAttempt(route, started.attempt, nudge.id))
  }

  const confirmDraft = async () => {
    if (!draftPreview || busy) return
    const id = draftPreview.nudgeId
    setBusy(true)
    const started = await startCoachNudgeAction(id)
    const confirmed = started && await confirmCoachNudgeDraft(id, started.attempt.id)
    setBusy(false)
    if (!confirmed?.ok) {
      toast.error(tr('确认失败，计划未修改，请重试'))
      return
    }
    setDraftPreview(null)
    setHandled({ id, message: '已按你的确认保存学习安排' })
    invalidate()
    void qc.invalidateQueries({ queryKey: ['today'] })
  }

  if (handled && ((!insight || handled.id === insight.id) && (!nudge || handled.id === nudge.id))) {
    return <div className={s.confirmation} role="status">{tr(handled.message)}</div>
  }

  if (insight && (!handled || handled.id !== insight.id)) {
    const created = parseServerTime(insight.created_at)
    const time = created?.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) ?? ''
    const bridge = insight.transfer_bridge
    return (
      <section className={`${s.card} ${s.insightCard}`} role="region" aria-label={tr('教练旁观者视角')}>
        <header className={s.heading}>
          <span className={s.coachLabel}>
            <Compass size={16} aria-hidden="true" />
            {persona ? `${persona} · ${tr('教练旁观者视角')}` : tr('教练旁观者视角')}
            <span className={s.patternTag}>{insight.pattern_label}</span>
          </span>
          <div className={s.headingRight}>
            {time && <time dateTime={insight.created_at}>{time}</time>}
            <div className={s.menuWrap}>
              <Button
                size="sm"
                variant="ghost"
                disabled={busy}
                onClick={() => setMenu(v => !v)}
                aria-expanded={menu}
                aria-label={tr('更多操作')}
              >
                <Ellipsis size={18} />
              </Button>
              {menu && (
                <div className={s.menu}>
                  <button type="button" disabled={busy} onClick={() => void insightFeedback('inaccurate')}>
                    {tr('这次看偏了')}
                  </button>
                  <button type="button" disabled={busy} onClick={() => void insightFeedback('dismiss')}>
                    {tr('暂不聊')}
                  </button>
                  <button type="button" disabled={busy} onClick={() => { setMenu(false); navigate('/memory?tab=insights') }}>
                    {tr('查看全部洞察')}
                  </button>
                </div>
              )}
            </div>
          </div>
        </header>

        <h3 className={s.insightTitle}>{insight.title}</h3>
        <p className={s.message}>{insight.observation}</p>

        {insight.evidence_refs.length > 0 && (
          <div className={s.evidence} aria-label={tr('观察依据')}>
            <span className={s.evidenceLabel}>{tr('依据')}：</span>
            {insight.evidence_refs.slice(0, 3).map(ref => {
              const route = safeInternalRoute(ref.route)
              return route ? (
                <button key={`${ref.type}:${ref.id}`} type="button" className={s.chip} onClick={() => navigate(route)}>
                  {ref.label}
                </button>
              ) : (
                <span key={`${ref.type}:${ref.id}`} className={s.chip}>
                  {ref.label}
                </span>
              )
            })}
          </div>
        )}

        {bridge && (
          <div className={s.transferStrip} aria-label={tr('跨学科结构迁移')}>
            <div className={s.transferPair}>
              <span className={s.transferDomain}>{bridge.source_domain}</span>
              <span>{bridge.source_concept}</span>
              <ArrowLeftRight size={14} className={s.transferArrow} aria-hidden />
              <span className={s.transferDomain}>{bridge.target_domain}</span>
              <span>{bridge.target_concept}</span>
            </div>
            <div className={s.transferPoints}>
              <div><strong>{tr('底层共通机制')}：</strong>{bridge.shared_mechanism}</div>
              <div><strong>{tr('关键边界差异')}：</strong>{bridge.key_difference}</div>
            </div>
          </div>
        )}

        <p className={s.reflectionQuestion}>{insight.reflection_question}</p>

        {insight.quick_replies.length > 0 && (
          <div className={s.quickReplies}>
            {insight.quick_replies.map(reply => (
              <button
                key={reply}
                type="button"
                className={s.quickReply}
                disabled={busy}
                onClick={() => void discussInsight(reply)}
              >
                {reply}
              </button>
            ))}
          </div>
        )}

        <form className={s.replyForm} onSubmit={onInsightSubmit}>
          <input
            type="text"
            className={s.replyInput}
            aria-label={tr('回复教练反思问题')}
            placeholder={tr('回复教练，开启 GROW 反思对话…')}
            value={replyText}
            disabled={busy}
            onChange={e => setReplyText(e.target.value)}
          />
          <Button type="submit" size="sm" variant="primary" loading={busy}>
            {tr('开启反思对话')}
          </Button>
        </form>
      </section>
    )
  }

  if (!nudge) return null
  const sourceList = nudge.explainability?.sources ?? []
  const checked = (nudge.explainability as { p2_verified_copy?: { evidence_ids?: Array<string | number> } } | null)
    ?.p2_verified_copy?.evidence_ids ?? []
  const visibleEvidence: Array<{ title?: string; route?: string; snippet?: string; type?: string }> =
    sourceList.length ? sourceList : checked.map(id => ({ title: evidenceLabel(id) }))
  const created = parseServerTime(nudge.created_at)
  const time = created?.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) ?? ''
  return (
    <>
    <section className={s.card} role="region" aria-label={tr('教练建议')}>
      <header className={s.heading}>
        <span className={s.coachLabel}><Bot size={16} aria-hidden="true" /> AI · {persona || tr('教练建议')}</span>
        <time dateTime={nudge.created_at ?? undefined}>{time}</time>
      </header>
      <p className={s.message}>{nudge.body || nudge.title}</p>
      {visibleEvidence.length > 0 && <div className={s.evidence} aria-label={tr('建议依据')}>
        <span className={s.evidenceLabel}>{tr('依据')}：</span>
        {visibleEvidence.slice(0, 4).map((source, index) => {
          const route = safeInternalRoute(source.route)
          const label = source.title || source.snippet || String(source.type || '学习记录')
          return route
            ? <button key={index} type="button" className={s.chip} onClick={() => navigate(route)}>{label}</button>
            : <span className={s.chip} key={index}>{label}</span>
        })}
      </div>}
      <div className={s.actions}>
        <Button size="sm" onClick={() => void start()} loading={busy}>
          {tr(
            nudge.requires_confirmation && nudge.draft
              ? '查看调整方案'
              : (nudge.suggested_action?.label || (nudge.suggested_action?.type === 'open_coach_prompt' ? '直接答一句' : '去练习')),
          )}
        </Button>
        <Button size="sm" variant="secondary" disabled={busy} onClick={() => void feedback('later')}>{tr('稍后')}</Button>
        <div className={s.menuWrap}>
          <Button size="sm" variant="ghost" disabled={busy} onClick={() => setMenu(v => !v)}
            aria-expanded={menu} aria-label={tr('更多反馈')}><Ellipsis size={18} /></Button>
          {menu && <div className={s.menu}>
            <button type="button" disabled={busy} onClick={() => void feedback('irrelevant')}>{tr('不相关')}</button>
            <button type="button" disabled={busy} onClick={() => void feedback('too_disruptive')}>{tr('太频繁了')}</button>
          </div>}
        </div>
      </div>
    </section>
    <Dialog open={Boolean(draftPreview)} onOpenChange={open => !open && !busy && setDraftPreview(null)}
      title={tr('确认学习安排')} description={tr('下列学习任务只有在你点击确认后才会保存。')}
      footer={<>
        <Button size="sm" variant="secondary" disabled={busy} onClick={() => setDraftPreview(null)}>{tr('取消')}</Button>
        <Button size="sm" loading={busy} onClick={() => void confirmDraft()}>{tr('确认保存')}</Button>
      </>}
    >
      <ul className={s.draftItems}>
        {(Array.isArray(draftPreview?.draft?.items) ? draftPreview.draft.items : []).slice(0, 5)
          .map((item: Record<string, any>, index: number) => (
            <li key={index}>{String(item.title || item.task_title || '学习任务')} · {String(item.planned_date || '')}</li>
          ))}
      </ul>
    </Dialog>
    </>
  )
}
