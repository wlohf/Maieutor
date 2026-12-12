import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { ArrowRight, Bookmark, CheckCircle2, CircleAlert, RefreshCw, Sparkles } from 'lucide-react'
import { Button, Dialog, IconButton, Skeleton, Textarea } from '../../ui'
import { qk } from '../../app/queryClient'
import { tr, trf } from '../../i18n'
import { useAuthStore } from '../../stores/authStore'
import { ApiRequestError, getApiErrorMessage } from '../../services/apiClient'
import {
  getAutoDailyHandoff,
  updateHandoffNextStep,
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

function sameHandoff(a: AutoDailyHandoffResponse, b: AutoDailyHandoffResponse) {
  return a.scope_key === b.scope_key && a.study_date === b.study_date
}

export function LearningHandoff() {
  const owner = useAuthStore(st => st.user?.id)
  return <DailyHandoff key={owner} owner={owner} />
}

function DailyHandoff({ owner }: { owner: number | undefined }) {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const [detailOpen, setDetailOpen] = useState(false)
  const [busy, setBusy] = useState<'refresh' | 'save' | 'restore' | null>(null)
  const [draft, setDraft] = useState<{ source: AutoDailyHandoffResponse; text: string } | null>(null)
  const [error, setError] = useState('')
  const editButton = useRef<HTMLButtonElement>(null)
  const wasEditing = useRef(false)
  const editing = draft !== null
  useEffect(() => {
    if (wasEditing.current && !editing) editButton.current?.focus()
    wasEditing.current = editing
  }, [editing])

  const queryKey = ['auto-daily-handoff', owner] as const
  const autoQuery = useQuery<AutoDailyHandoffResponse>({
    queryKey,
    queryFn: () => getAutoDailyHandoff(false),
    staleTime: 60_000,
    refetchOnWindowFocus: true,
    refetchInterval: query => query.state.data?.refining && !editing && !busy ? 60_000 : false,
  })

  const latest = autoQuery.data
  useEffect(() => {
    if (latest?.action_id) void qc.invalidateQueries({ queryKey: ['today', 'primary-action', owner] })
  }, [latest?.action_id, owner, qc])
  // Keep the draft with its original card even if the active scope or study day changes.
  const moved = draft && (!latest?.handoff || !sameHandoff(draft.source, latest))
  const data = moved ? draft?.source : latest
  const card = data?.status === 'ready' ? data.handoff : null

  if (autoQuery.isLoading && !data) {
    return (
      <section className={s.card} aria-label={tr('今日学习交接')}>
        <Skeleton height={86} radius={12} />
      </section>
    )
  }

  if (autoQuery.isError && !data) {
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

  const editable = data.scope_key && Number.isInteger(data.version)
  const canRestore = data.next_step_overridden || data.user_directives?.some(d => ['active', 'pending'].includes(d.status))
  const closure = data.natural_closure
  const completed = card.completed.filter(item => item !== closure?.progress_sentence)
  const changed = draft && !moved && draft.source.version !== data.version
  const text = draft?.text.trim() ?? ''
  const canSave = !busy && !moved && text.length > 0 && text !== card.next_step
  const cancel = () => {
    setDraft(null)
    setError('')
  }

  const update = async (action: 'refresh' | 'save' | 'restore') => {
    if (busy || moved || (action === 'save' && !canSave)) return
    setBusy(action)
    setError('')
    try {
      const fresh = action === 'refresh'
        ? await getAutoDailyHandoff(true)
        : await updateHandoffNextStep({
            scope_key: data.scope_key,
            study_date: data.study_date,
            expected_version: data.version,
            next_step: action === 'restore' ? null : text,
          })
      if (fresh.needs_clarification) {
        setError(fresh.directive_echo || tr('交接卡保存失败，请重试。'))
        return
      }
      // An earlier GET must not replace a successful edit, nor a late response a newer card.
      await qc.cancelQueries({ queryKey })
      qc.setQueryData<AutoDailyHandoffResponse>(queryKey, current => {
        if (!current || !sameHandoff(current, data)) return undefined
        if (sameHandoff(current, fresh) && current.version > fresh.version) return undefined
        return fresh
      })
      setDraft(null)
      if (action !== 'refresh') {
        void qc.invalidateQueries({ queryKey: ['coach', 'focus', owner] })
        void qc.invalidateQueries({ queryKey: ['today', 'primary-action', owner] })
        void qc.invalidateQueries({ queryKey: ['today', 'coach-suggestion', owner] })
        void qc.invalidateQueries({ queryKey: qk.brief(false) })
        void qc.invalidateQueries({ queryKey: qk.goalContext() })
      }
    } catch (err) {
      if (err instanceof ApiRequestError && err.status === 409) {
        const result = await autoQuery.refetch()
        if (result.isError || result.data?.version === data.version) {
          setError(tr('交接卡已更新，暂时无法读取最新内容。请重试。'))
        } else if (!draft) {
          setError(tr('交接卡已更新，请核对最新的下一步。'))
        }
      } else {
        setError(getApiErrorMessage(err, action === 'refresh' ? '今日学习交接卡暂时无法读取。' : '交接卡保存失败，请重试。'))
      }
    } finally {
      setBusy(null)
    }
  }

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
            disabled={editing || !!busy}
            onClick={() => void update('refresh')}
          >
            <RefreshCw className={busy === 'refresh' ? s.spinning : undefined} />
          </IconButton>
          {hasDetail && (
            <Button size="sm" variant="ghost" disabled={editing || !!busy} onClick={() => setDetailOpen(true)}>
              {tr('查看详情')}
            </Button>
          )}
          <Button
            size="sm"
            variant="editorial"
            icon={<ArrowRight />}
            disabled={editing || busy === 'restore'}
            onClick={() => navigate(data.continue_route || '/')}
          >
            {tr(data.action_label || '直接续学')}
          </Button>
        </div>
      </header>

      <div className={s.summaryBody}>
        {closure && (
          <div className={s.meta}>
            <p>{closure.progress_sentence}</p>
            {closure.next_step_hook && !canRestore && <p>{closure.next_step_hook}</p>}
          </div>
        )}
        <div className={s.nextBox}>
          <div className={s.nextMeta}>
            <strong>{card.next_lesson}</strong>
            <span>{card.stage}</span>
          </div>
          {draft ? (
            <>
              <Textarea
                aria-label={tr('下一步')}
                autoFocus
                rows={2}
                maxLength={400}
                className={s.editor}
                value={draft.text}
                readOnly={!!busy}
                onChange={event => setDraft({ ...draft, text: event.target.value })}
                onKeyDown={event => {
                  if (event.nativeEvent.isComposing || (event.key !== 'Escape' && event.key !== 'Enter')) return
                  event.preventDefault()
                  event.stopPropagation()
                  if (busy) return
                  if (event.key === 'Escape') cancel()
                  else void update('save')
                }}
              />
              {moved ? (
                <p className={s.meta} role="alert">{tr('学习范围或日期已变更，无法保存到原交接卡。请复制输入后取消。')}</p>
              ) : changed && (
                <p className={s.meta} role="alert">
                  {tr('交接卡已更新，你的输入已保留。请核对后再保存。')}
                  <br />
                  {trf('当前下一步：{0}', [card.next_step])}
                </p>
              )}
              <div className={s.stepActions}>
                <Button size="sm" variant="ghost" disabled={!!busy} onClick={cancel}>{tr('取消')}</Button>
                <Button size="sm" loading={busy === 'save'} disabled={!canSave} onClick={() => void update('save')}>
                  {tr('保存')}
                </Button>
              </div>
            </>
          ) : (
            <div className={s.stepRow}>
              <p className={s.nextStep}>{card.next_step}</p>
              {editable && (
                <div className={s.stepActions}>
                  <Button
                    ref={editButton}
                    size="sm"
                    variant="ghost"
                    disabled={!!busy || detailOpen}
                    onClick={() => {
                      setError('')
                      setDraft({ source: data, text: card.next_step })
                    }}
                  >
                    {tr('改一句')}
                  </Button>
                  {canRestore && (
                    <Button size="sm" variant="ghost" disabled={!!busy || detailOpen} loading={busy === 'restore'} onClick={() => void update('restore')}>
                      {tr('恢复自动')}
                    </Button>
                  )}
                </div>
              )}
            </div>
          )}
          {!draft && data.directive_echo && <p className={s.meta} role="status">{data.directive_echo}</p>}
          {error && <p className={s.meta} role="alert">{error}</p>}
        </div>

        {(completed.length > 0 || card.pending_verification.length > 0) && (
          <div className={s.columns}>
            {completed.length > 0 && (
              <div className={s.colBlock}>
                <span className={s.colLabel}>
                  <CheckCircle2 size={13} aria-hidden />
                  <span>{tr('你自己的学习记录')}</span>
                </span>
                <ul className={s.bulletList}>
                  {completed.slice(0, 2).map(item => (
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
