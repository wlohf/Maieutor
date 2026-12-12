import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, BookOpen, BookOpenCheck, Check, CircleX, CornerUpLeft, Eye, Lightbulb, RotateCcw, Trash2, X } from 'lucide-react'
import {
  Badge,
  Button,
  Confirm,
  Empty,
  IconButton,
  Kbd,
  Notice,
  ProgressBar,
  RadioCards,
  Segmented,
  Skeleton,
  Textarea,
  toast,
} from '../../ui'
import {
  beginReviewTask,
  completeReviewTask,
  deleteReviewTask,
  getReviewContent,
  listReviewTasks,
  skipReviewTask,
  submitReviewAnswers,
  type ReviewContent,
  type ReviewResult,
  type ReviewTaskItem,
} from '../../services/reviewApi'
import { scopedApiFetch } from '../../services/apiClient'
import { listWrongQuestions, retractWrongQuestion, type WrongQuestionItem } from '../../services/wrongQuestionApi'
import { getConversationPath } from '../../services/conversationRoute'
import { usePageChrome } from '../../app/shell/shellStore'
import { qk } from '../../app/queryClient'
import { parseServerTime, shortDate } from '../../lib/dates'
import { Page, PageHeader } from '../../ui'
import { AnswerReveal, RecallGrades, gradeForKey, recallStyles, useRecallAnswer } from './Recall'
import { ConceptLineageBar, honestMetaOf } from './ConceptLineageBar'
import { STATUS_META, type MasteryStatus } from '../wrong/wrongModel'
import s from './review.module.css'
import { nextReviewLabel, reviewSummary } from './reviewFeedback'
import { ConceptProgress } from '../../ui/ConceptProgress'
import type { ChapterProgressSnapshot } from '../../services/learningApi'
import { tr, trf } from '../../i18n'
import { useRecallHotkeys } from '../../hooks/useRecallHotkeys'

interface SessionResult {
  quality: number; title: string; score?: number; feedback?: string; next?: string | null; honestStatus?: string | null; markerChange?: string
  key?: number; chapterTitle?: string; progressBefore?: ChapterProgressSnapshot | null; progressAfter?: ChapterProgressSnapshot | null
}

/** One panel per reviewed chapter: first snapshot before, last snapshot after. */
function chapterChanges(results: SessionResult[]) {
  const byChapter = new Map<number, { title?: string; key: string; before?: ChapterProgressSnapshot | null; after: ChapterProgressSnapshot }>()
  for (const result of results) {
    const after = result.progressAfter
    if (!after) continue
    const existing = byChapter.get(after.chapter_id)
    byChapter.set(after.chapter_id, existing
      ? { ...existing, after }
      : { title: result.chapterTitle, key: `review-${after.chapter_id}-${result.key}`, before: result.progressBefore, after })
  }
  return [...byChapter.values()]
}

type Scope = 'due' | 'all'
type Kind = 'all' | 'question' | 'chapter'

async function findDueTask(firstPage: ReviewTaskItem[], params: URLSearchParams, signal: AbortSignal) {
  const id = Number(params.get('task_id'))
  if (params.getAll('task_id').length !== 1 || !Number.isSafeInteger(id) || id <= 0 || String(id) !== params.get('task_id')) return
  let task = firstPage.find(t => t.task_id === id)
  if (!task) {
    // Look up the exact due ID rather than walking the learner's whole backlog.
    const fetch = scopedApiFetch()
    const page = await fetch<ReviewTaskItem[]>(`/api/review/tasks?scope=due&task_id=${id}`, { signal })
    task = page.find(t => t.task_id === id)
  }
  if (!task || task.status !== 'pending' || !task.content?.trim() || task.item_id <= 0
    || (task.item_type !== 'question' && task.item_type !== 'chapter')) return
  const scheduled = when(task.scheduled_date)
  if (scheduled && scheduled.getTime() <= Date.now()) return task
}

function markerChange(saved?: ReviewTaskItem | null) {
  const before = STATUS_META[saved?.mastery_status_before as MasteryStatus]?.label
  const after = STATUS_META[saved?.mastery_status_after as MasteryStatus]?.label
  if (before && after && before !== after) return trf('标记：{0} → {1}', [tr(before), tr(after)])
}

function when(iso?: string | null) {
  return parseServerTime(iso)
}

function relative(d: Date | null) {
  if (!d) return '—'
  const days = Math.round((d.getTime() - Date.now()) / 86_400_000)
  if (days === 0) return '今天'
  if (days < 0) return `逾期 ${-days} 天`
  return `${days} 天后`
}

export function ReviewPage() {
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const coachAttemptId = params.get('coach_attempt')?.trim() || null
  const autoStart = params.get('start') === '1'
  const targeted = autoStart && params.has('task_id')
  const [unavailable, setUnavailable] = useState(false)
  const qc = useQueryClient()
  const [scope, setScope] = useState<Scope>('due')
  const [kind, setKind] = useState<Kind>('all')
  const [session, setSession] = useState<ReviewTaskItem[] | null>(null)
  const [removing, setRemoving] = useState<ReviewTaskItem | null>(null)
  const tasks = useQuery({
    queryKey: qk.reviewTasks(scope, kind), queryFn: () => listReviewTasks(scope, kind),
    ...(targeted && { refetchOnMount: false, retry: false }),
  })
  const wrong = useQuery({ queryKey: qk.wrongQuestions, queryFn: () => listWrongQuestions(), staleTime: 60_000 })

  usePageChrome({ title: '复习' })

  const list = tasks.isError || tasks.isPaused ? [] : tasks.data ?? []
  const { refetch, isPaused } = tasks
  useEffect(() => {
    if (!targeted || session) return
    if (scope !== 'due' || kind !== 'all') {
      setScope('due')
      setKind('all')
      return
    }
    const controller = new AbortController()
    const open = async () => {
      // Today shares this cache. Recheck the due queue even if its cached data is fresh.
      const result = isPaused ? null : await refetch({ cancelRefetch: false })
      if (!controller.signal.aborted && result?.isSuccess) return findDueTask(result.data, params, controller.signal)
    }
    void open().catch(() => undefined).then(task => {
      if (controller.signal.aborted) return
      const next = new URLSearchParams(params)
      next.delete('start')
      next.delete('task_id')
      setUnavailable(!task)
      if (task) setSession([task])
      else {
        next.delete('coach_attempt')
        next.delete('coach_nudge')
        void qc.invalidateQueries({ queryKey: ['today', 'primary-action'] })
      }
      setParams(next, { replace: true })
    })
    return () => controller.abort()
  }, [targeted, session, scope, kind, isPaused, refetch, params, setParams, qc])
  useEffect(() => {
    if (!autoStart || targeted || session || tasks.isLoading || list.length === 0) return
    setSession(list)
    const next = new URLSearchParams(params)
    next.delete('start')
    setParams(next, { replace: true })
  }, [autoStart, targeted, list, session, params, setParams, tasks.isLoading])
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ['review'] })
    void qc.invalidateQueries({ queryKey: ['coach', 'focus'] })
    void qc.invalidateQueries({ queryKey: ['auto-daily-handoff'] })
    void qc.invalidateQueries({ queryKey: ['today', 'primary-action'] })
    void qc.invalidateQueries({ queryKey: qk.dashboard })
    void qc.invalidateQueries({ queryKey: qk.wrongQuestions })
  }

  if (session) {
    return (
      <Page width="narrow">
        <ReviewSession
          queue={session}
          wrongById={new Map((wrong.data ?? []).map(w => [w.id, w]))}
          coachAttemptId={coachAttemptId}
          onExit={() => {
            setSession(null)
            setUnavailable(false)
            refresh()
            if (coachAttemptId) navigate('/review', { replace: true })
          }}
        />
      </Page>
    )
  }

  if (targeted) return <Page width="narrow"><Skeleton height={160} /></Page>

  return (
    <Page width="reading">
      <PageHeader
        kicker={<><BookOpenCheck aria-hidden />主动回忆</>}
        title="复习"
        lead="先别看答案。用自己的话把记得的说出来，再对照答案给自己打分，间隔会据此调整。"
        actions={
          list.length > 0 && (
            <Button variant="primary" icon={<BookOpen />} onClick={() => setSession(list)}>
              开始复习 {list.length} 项
            </Button>
          )
        }
      />

      {unavailable && (
        <Notice role="status" tone="warning" title={tr('暂时无法开始这条建议')} className={s.toolbar}
          actions={<Button size="sm" onClick={() => navigate('/today')}>{tr('回到今天')}</Button>} />
      )}
      {coachAttemptId && (
        <Notice tone="ink" icon={<Lightbulb />} title="这次复习来自教练的建议" className={s.toolbar}>
          完成一项复习后，结果会自动反馈给教练，用来调整之后的提醒。
        </Notice>
      )}

      <div className={s.toolbar}>
        <Segmented
          ariaLabel="复习时间范围"
          value={scope}
          onChange={setScope}
          options={[
            { value: 'due', label: '今天到期' },
            { value: 'all', label: '全部时间' },
          ]}
        />
        <Segmented
          size="sm"
          ariaLabel="复习类型"
          value={kind}
          onChange={setKind}
          options={[
            { value: 'all', label: '全部类型' },
            { value: 'question', label: '错题' },
            { value: 'chapter', label: '章节' },
          ]}
        />
        <span className={s.toolbarEnd}>
          <Badge tone="evidence">{list.length} 项</Badge>
        </span>
      </div>

      {tasks.isLoading ? (
        <div className={s.list}>
          {[0, 1, 2].map(i => (
            <div key={i} className={s.row}>
              <Skeleton width={32} height={32} radius={9} />
              <div>
                <Skeleton width="60%" height={14} />
                <Skeleton width="36%" height={11} style={{ marginTop: 8 }} />
              </div>
            </div>
          ))}
        </div>
      ) : tasks.isError || tasks.isPaused ? (
        <Notice tone="danger" title="复习任务没能加载" actions={<Button size="sm" onClick={() => void tasks.refetch()}>重试</Button>}>
          暂时连不上服务器，请稍后重试。
        </Notice>
      ) : list.length === 0 ? (
        <Empty
          icon={<BookOpenCheck />}
          title={scope === 'due' ? '今天没有到期的复习' : '还没有复习任务'}
          body={
            scope === 'due'
              ? '今天可以去巩固薄弱章节，或者做几张记忆卡。'
              : '答错的题和学完的章节会自动排进复习队列。'
          }
          actions={
            <>
              <Button variant="secondary" onClick={() => navigate('/anki')}>
                去做记忆卡
              </Button>
              <Button variant="ghost" onClick={() => navigate('/wrong-questions')}>
                打开错题本
              </Button>
            </>
          }
        />
      ) : (
        <ul className={s.list}>
          {list.map(t => {
            const next = when(t.next_review_at ?? t.scheduled_date)
            const overdue = next ? next.getTime() < Date.now() - 86_400_000 : false
            const honest = honestMetaOf(t.honest_status, t.mastery_status)
            return (
              <li key={t.task_id} className={s.row}>
                <span className={s.rowIcon} data-kind={t.item_type} aria-hidden>
                  {t.item_type === 'chapter' ? <BookOpen /> : <CircleX />}
                </span>
                <div className={s.rowBody}>
                  <span className={s.rowTitle} title={t.content}>
                    {t.content}
                  </span>
                  <span className={s.rowMeta}>
                    <span>{t.item_type === 'chapter' ? '章节复习' : '错题复习'}</span>
                    {t.chapter_title && t.chapter_title !== t.content && <span>{t.chapter_title}</span>}
                    <Badge tone={honest.tone}>{honest.label}</Badge>
                    {t.wrong_count > 0 && <span>错过 {t.wrong_count} 次</span>}
                    <span data-overdue={overdue || undefined}>{relative(next)}</span>
                  </span>
                </div>
                <span className={s.rowActions}>
                  <Button size="sm" variant="secondary" onClick={() => setSession([t])}>
                    复习
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={async () => {
                      const ok = await skipReviewTask(t.task_id)
                      if (ok) {
                        toast.success('已跳过该项复测，不再重复排期')
                        refresh()
                      } else {
                        toast.error('跳过失败，请稍后重试')
                      }
                    }}
                  >
                    跳过
                  </Button>
                  <IconButton label="移出复习队列" size="sm" onClick={() => setRemoving(t)}>
                    <Trash2 />
                  </IconButton>
                </span>
              </li>
            )
          })}
        </ul>
      )}

      <Confirm
        open={!!removing}
        onOpenChange={v => !v && setRemoving(null)}
        tone="danger"
        title="把这一项移出复习队列？"
        description="移出后它不会再按间隔提醒你。错题本身和学习记录都会保留。"
        confirmLabel="移出"
        onConfirm={async () => {
          if (!removing) return
          const ok = await deleteReviewTask(removing.task_id)
          if (!ok) {
            toast.error('移出失败，请稍后重试')
            throw new Error('delete failed')
          }
          toast.success('已移出复习队列')
          refresh()
        }}
      />
    </Page>
  )
}

/* ============================================================================
   Session — one item at a time
   ========================================================================== */
function ReviewSession({
  queue,
  wrongById,
  coachAttemptId,
  onExit,
}: {
  queue: ReviewTaskItem[]
  wrongById: Map<number, WrongQuestionItem>
  coachAttemptId: string | null
  onExit: () => void
}) {
  const qc = useQueryClient()
  const [index, setIndex] = useState(0)
  const [results, setResults] = useState<SessionResult[]>([])
  const current = queue[index]
  const finished = index >= queue.length

  const advance = (quality?: number, saved?: ReviewTaskItem | null, chapter?: ReviewResult) => {
    if (quality !== undefined) setResults(r => [...r, {
      quality, title: current.content, next: saved?.next_review_at ?? saved?.scheduled_date,
      honestStatus: saved?.honest_status, markerChange: markerChange(saved),
      key: current.task_id, chapterTitle: current.chapter_title,
      progressBefore: saved?.progress_before, progressAfter: saved?.progress_after,
      score: chapter?.score, feedback: chapter?.feedback,
      ...(chapter ? { next: chapter.next_review_date } : {}),
    }])
    setIndex(i => i + 1)
  }

  if (finished) {
    const ratings = results.filter(r => r.score === undefined).map(r => r.quality)
    const chapters = results.length - ratings.length
    return (
      <div className={s.card}>
        <div className={s.done}>
          <span className={s.doneSeal}>
            <Check aria-hidden />
            已完成
          </span>
          <h2 className={s.doneTitle}>这一轮复习做完了</h2>
          <p className={s.doneBody} data-feedback="result">
            {ratings.length > 0 && reviewSummary(ratings)}
            {chapters > 0 && trf('完成了 {0} 项章节复习。', [chapters])}
            {results.length === 0 && tr('本轮没有提交复习结果。')}
          </p>
          <ul className={s.feedbackList} data-feedback="change">
            {results.map((r, i) => (
              <li key={i}>
                {r.title.slice(0, 80)} · {r.score !== undefined
                  ? trf('{0}/5 · {1}分', [r.quality, r.score])
                  : `${trf('自评 {0}/5', [r.quality])} · ${honestMetaOf(r.honestStatus).label}`}
                {' · '}{nextReviewLabel(r.next)}
                {r.markerChange && ` · ${r.markerChange}`}
                {r.feedback && <p>{r.feedback}</p>}
              </li>
            ))}
          </ul>
          {chapterChanges(results).map(change => <ConceptProgress key={change.key} className={s.doneProgress}
            title={change.title} before={change.before} after={change.after} playKey={change.key} />)}
          <Button data-feedback="next" variant="primary" onClick={onExit}>
            返回复习列表
          </Button>
        </div>
      </div>
    )
  }

  return (
    <div className={s.session}>
      <div className={s.progressRow}>
        <IconButton label="结束本轮复习" onClick={onExit}>
          <ArrowLeft />
        </IconButton>
        <ProgressBar className={s.progressBar} value={index / queue.length} label="复习进度" color="var(--mx-evidence)" />
        <span className={s.progressLabel}>
          {index + 1} / {queue.length}
        </span>
      </div>
      {current.item_type === 'chapter' ? (
        <ChapterReview key={current.task_id} task={current} coachAttemptId={coachAttemptId} onDone={result => advance(result?.quality, null, result)} />
      ) : (
        <QuestionReview
          key={current.task_id}
          task={current}
          wrong={wrongById.get(current.item_id)}
          coachAttemptId={coachAttemptId}
          onGraded={advance}
          onRetracted={() => {
            void qc.invalidateQueries({ queryKey: ['review'] })
            void qc.invalidateQueries({ queryKey: qk.wrongQuestions })
            setIndex(i => i + 1)
          }}
        />
      )}
    </div>
  )
}

function QuestionReview({
  task,
  wrong,
  coachAttemptId,
  onGraded,
  onRetracted,
}: {
  task: ReviewTaskItem
  wrong?: WrongQuestionItem
  coachAttemptId: string | null
  onGraded: (q: number, saved?: ReviewTaskItem | null) => void
  onRetracted?: () => void
}) {
  const navigate = useNavigate()
  const { attempt, setAttempt, answer, reveal } = useRecallAnswer()
  const [lineageNote, setLineageNote] = useState('')
  const [usedHint, setUsedHint] = useState(false)
  const [reviewContent, setReviewContent] = useState<ReviewContent | null>(null)
  const revealed = answer !== null
  const [saving, setSaving] = useState(false)
  const [retracting, setRetracting] = useState(false)
  const [feedback, setFeedback] = useState<{quality: number; saved: ReviewTaskItem | null} | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const grading = useRef(false)
  const mounted = useRef(true)
  const advanced = useRef(false)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; clearTimeout(timer.current) } }, [])
  const finish = (value: {quality: number; saved: ReviewTaskItem | null}) => {
    if (advanced.current) return
    advanced.current = true
    clearTimeout(timer.current)
    onGraded(value.quality, value.saved)
  }
  const honestBadge = honestMetaOf(task.honest_status, task.mastery_status)

  useEffect(() => {
    beginReviewTask(task.task_id)
    let cancelled = false
    Promise.resolve(getReviewContent(task.task_id))
      .then(data => {
        if (!cancelled && data) setReviewContent(data)
      })
      .catch(() => {
        /* Fallback to stored wrong question prompt when lineage/variant API unavailable */
      })
    return () => { cancelled = true }
  }, [task.task_id])

  const grade = async (quality: number) => {
    if (grading.current || answer === null) return
    grading.current = true
    setSaving(true)
    try {
      const saved = await completeReviewTask(task.task_id, quality, coachAttemptId, answer, {
        expected_due_at: task.scheduled_date,
        used_hint: usedHint,
        answer_revealed_before_attempt: !answer,
        lineage_explanation: lineageNote.trim() || undefined,
      })
      if (!mounted.current) return
      const value = {quality, saved}
      setFeedback(value)
      timer.current = setTimeout(() => finish(value), 1200)
    } catch (e) {
      grading.current = false
      if (mounted.current) toast.error(e instanceof Error ? e.message : '保存失败，请重试')
    } finally {
      if (mounted.current) setSaving(false)
    }
  }

  useRecallHotkeys(e => {
    if (feedback && gradeForKey(e.key)) { e.preventDefault(); finish(feedback); return }
    if (!revealed && (e.key === ' ' || e.key === 'Enter')) {
      e.preventDefault()
      reveal()
    } else if (revealed && !saving) {
      const g = gradeForKey(e.key)
      if (g) { e.preventDefault(); void grade(g.quality) }
    }
  })

  return (
    <article className={s.card} aria-live="polite">
      <div className={s.cardTop}>
        <Badge tone="evidence" icon={<CircleX />}>
          错题
        </Badge>
        {task.chapter_title && <Badge>{task.chapter_title}</Badge>}
        {!feedback && <Badge tone={honestBadge.tone}>{honestBadge.label}</Badge>}
        {wrong?.source_conversation_id && (
          <Button
            size="sm"
            variant="ghost"
            icon={<CornerUpLeft />}
            onClick={() => {
              const firstMsg = wrong.evidence_message_ids?.[0]
              navigate(
                `${getConversationPath(wrong.source_conversation_id!)}${firstMsg ? `?highlight_msg=${firstMsg}` : ''}`,
              )
            }}
          >
            溯源原对话
          </Button>
        )}
        {wrong && (
          <Button
            size="sm"
            variant="ghost"
            icon={<X />}
            loading={retracting}
            onClick={async () => {
              setRetracting(true)
              try {
                await retractWrongQuestion(wrong.id, '复习页标记误判并移出')
                toast.success('已标记为误判并移出复习队列，后续不再重复沉淀')
                onRetracted?.()
              } catch (e) {
                toast.error(e instanceof Error ? e.message : '移出失败，请重试')
              } finally {
                setRetracting(false)
              }
            }}
          >
            标为误判并移出
          </Button>
        )}
        {task.wrong_count > 0 && <span className={s.cardTopEnd}>错过 {task.wrong_count} 次</span>}
      </div>
      <ConceptLineageBar lineage={reviewContent?.concept_lineage} />

      {reviewContent?.lineage_step?.prompt && !revealed && (
        <div className={s.stepBox}>
          <p className={s.stepLabel}>
            <Badge tone="ink">Step 1 · 脉络回忆</Badge>
          </p>
          <p className={s.stepPrompt}>{reviewContent.lineage_step.prompt}</p>
          <Textarea
            autoGrow
            maxHeight={120}
            value={lineageNote}
            maxLength={300}
            onChange={e => setLineageNote(e.target.value)}
            placeholder="用一句话说明它和前置/易混概念的区别或联系（可选）"
            aria-label="脉络回忆说明"
          />
        </div>
      )}

      <h2 className={s.question}>
        {reviewContent?.variant_question?.question || task.content}
      </h2>
      {!revealed ? (
        <>
          <p className={s.recallHint}>
            {reviewContent?.variant_question?.is_variant
              ? 'Step 2 · 换个情境试一试。先说说你的判断和理由，再对照参考答案。'
              : '可以在心里回答，记一次自评。想核对答案，请在揭晓前作答。'}
          </p>
          {reviewContent?.variant_question?.type === 'choice' && reviewContent.variant_question.options?.length ? (
            <div className={s.attempt}>
              <RadioCards
                ariaLabel="变式题选项"
                value={attempt}
                onValueChange={setAttempt}
                options={reviewContent.variant_question.options.map(opt => ({ value: opt, title: opt }))}
              />
            </div>
          ) : (
            <div className={s.attempt}>
              <Textarea
                reading
                autoGrow
                maxHeight={240}
                value={attempt}
                maxLength={500}
                onChange={e => setAttempt(e.target.value)}
                placeholder="写下你的回答与判断理由（可选）"
                aria-label="我的回答"
              />
            </div>
          )}
          {reviewContent?.variant_question?.hint && (
            <div className={s.hintRow}>
              <Button
                size="sm"
                variant="ghost"
                icon={<Lightbulb />}
                onClick={() => setUsedHint(true)}
              >
                {usedHint ? '已查看提示' : '我卡住了，给我一点提示'}
              </Button>
            </div>
          )}
          {usedHint && reviewContent?.variant_question?.hint && (
            <div className={s.hintBox} role="note">
              {reviewContent.variant_question.hint}
            </div>
          )}
          <div className={s.actions}>
            <Button variant="primary" icon={<Eye />} onClick={reveal}>
              显示答案
            </Button>
            <span className={s.spacer} />
            <span className={s.keyHint}>
              按 <Kbd>空格</Kbd> 显示答案
            </span>
          </div>
        </>
      ) : (
        <>
          {answer && <div className={recallStyles.reveal}><p className={recallStyles.answerLabel}>你的回答</p><p className={recallStyles.answer}>{answer}</p></div>}
          <AnswerReveal
            answer={reviewContent?.variant_question?.reference_answer || reviewContent?.variant_question?.correct_answer || (!reviewContent?.variant_question?.is_variant ? wrong?.answer : null)}
            explanation={reviewContent?.variant_question?.explanation || (!reviewContent?.variant_question?.is_variant ? wrong?.explanation : null)}
          />
          {usedHint && !feedback && (
            <div className={s.honestNotice}>
              <Badge tone="warning">已使用提示</Badge>
              <span className={s.keyHint}>本次按辅助练习记录，下次再试试不看提示。</span>
            </div>
          )}
          {feedback ? (
            <div className={s.feedback} role="status">
              <div className={s.honestNotice}>
                <p data-feedback="result">✓ 记下了</p>
                {(() => {
                  const resMeta = honestMetaOf(feedback.saved?.honest_status)
                  return <Badge tone={resMeta.tone}>{resMeta.label}</Badge>
                })()}
              </div>
              <p data-feedback="change">{trf('记下了 · 下次：{0}', [nextReviewLabel(feedback.saved?.next_review_at ?? feedback.saved?.scheduled_date)])}</p>
              <Button data-feedback="next" onClick={() => finish(feedback)}>继续</Button>
            </div>
          ) : (
            <RecallGrades disabled={saving} onGrade={q => void grade(q)} />
          )}
        </>
      )}
    </article>
  )
}

type ChapterStep = 'loading' | 'summary' | 'questions' | 'result'

function ChapterReview({
  task,
  coachAttemptId,
  onDone,
}: {
  task: ReviewTaskItem
  coachAttemptId: string | null
  onDone: (result?: ReviewResult) => void
}) {
  const [step, setStep] = useState<ChapterStep>('loading')
  const [content, setContent] = useState<ReviewContent | null>(null)
  const [answers, setAnswers] = useState<Record<number, string>>({})
  const [result, setResult] = useState<ReviewResult | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    // Starting fresh clears a confirmed attempt; an unconfirmed one comes back
    // from getReviewContent with its original answers so it can be resent.
    beginReviewTask(task.task_id)
    getReviewContent(task.task_id)
      .then(c => {
        if (cancelled) return
        setContent(c)
        setAnswers(c.pending_answers ?? {})
        setStep('summary')
      })
      .catch(e => !cancelled && setError(e instanceof Error ? e.message : '复习内容生成失败'))
    return () => {
      cancelled = true
    }
  }, [task.task_id])

  const allAnswered = useMemo(() => (content?.questions ?? []).every(q => (answers[q.id] ?? '').trim()), [answers, content])

  const submit = async () => {
    if (!content) return
    setSubmitting(true)
    try {
      const r = await submitReviewAnswers(task.task_id, {
        answers: content.questions.map(q => ({ question: q.question, answer: answers[q.id] || '' })),
        coach_action_attempt_id: coachAttemptId,
      })
      setResult(r)
      setStep('result')
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '提交失败')
    } finally {
      setSubmitting(false)
    }
  }

  if (error) {
    return (
      <div className={s.card}>
        <Notice tone="danger" title="这次章节复习没能生成" actions={<Button size="sm" onClick={() => onDone()}>跳过</Button>}>
          {error}。可能是还没有配置 AI 模型，或者资料内容不足以出题。
        </Notice>
      </div>
    )
  }

  return (
    <article className={s.card}>
      <div className={s.cardTop}>
        <Badge tone="ink" icon={<BookOpen />}>
          章节脉络复测
        </Badge>
        <Badge tone="evidence">{honestMetaOf(task.honest_status, task.mastery_status).label}</Badge>
        <span className={s.cardTopEnd}>{step === 'questions' ? '检验' : step === 'result' ? '结果' : '回顾脉络'}</span>
      </div>
      <h2 className={s.question}>{task.content}</h2>
      <ConceptLineageBar lineage={content?.concept_lineage} />

      {step === 'loading' && (
        <div style={{ marginTop: 20, display: 'flex', flexDirection: 'column', gap: 10 }} aria-busy="true" aria-label="正在生成复习内容">
          <Skeleton height={16} />
          <Skeleton height={16} width="86%" />
          <Skeleton height={16} width="70%" />
        </div>
      )}

      {step === 'summary' && content && (
        <>
          <p className={s.recallHint}>先读一遍要点。读完之后会有几道题检验你是不是真的记住了。</p>
          <ol className={s.points} style={{ marginTop: 16 }}>
            {content.summary.map(p => (
              <li key={p} className={s.point}>
                {p}
              </li>
            ))}
          </ol>
          <div className={s.actions}>
            <Button variant="primary" onClick={() => setStep('questions')}>
              开始答题（{content.questions.length} 题）
            </Button>
          </div>
        </>
      )}

      {step === 'questions' && content && (
        <>
          <div className={s.qList} style={{ marginTop: 18 }}>
            {content.questions.map((q, i) => (
              <div key={q.id} className={s.qItem}>
                <p className={s.qText}>
                  <span>{i + 1}.</span>
                  {q.question}
                </p>
                {q.type === 'choice' && q.options ? (
                  <RadioCards
                    ariaLabel={`第 ${i + 1} 题选项`}
                    value={answers[q.id] ?? ''}
                    onValueChange={v => setAnswers(a => ({ ...a, [q.id]: v }))}
                    options={q.options.map(opt => ({ value: opt.charAt(0), title: opt }))}
                  />
                ) : (
                  <Textarea
                    autoGrow
                    maxHeight={220}
                    value={answers[q.id] ?? ''}
                    onChange={e => setAnswers(a => ({ ...a, [q.id]: e.target.value }))}
                    placeholder="用自己的话回答"
                    aria-label={`第 ${i + 1} 题回答`}
                  />
                )}
              </div>
            ))}
          </div>
          <div className={s.actions}>
            <Button variant="ghost" icon={<RotateCcw />} onClick={() => setStep('summary')}>
              回看要点
            </Button>
            <span className={s.spacer} />
            <Button variant="primary" loading={submitting} disabled={!allAnswered} onClick={() => void submit()}>
              提交答案
            </Button>
          </div>
        </>
      )}

      {step === 'result' && result && (
        <>
          <div className={s.result} style={{ marginTop: 20 }}>
            <span data-feedback="result" className={s.score} data-band={result.score >= 80 ? 'good' : result.score >= 60 ? 'mid' : 'low'}>
              {result.score}
            </span>
            <div>
              <p className={recallStyles.answer} style={{ fontSize: 'var(--mx-type-body)' }}>
                {result.feedback}
              </p>
              <p className={s.recallHint} style={{ marginTop: 8 }} data-feedback="change">
                回忆表现 {result.quality}/5 · 下次复习{' '}
                {shortDate(result.next_review_date)}
              </p>
            </div>
          </div>
          <p>{'本次复习已记录；章节掌握情况需要结合后续练习和复习验证。'}</p>
          <div className={s.actions} data-feedback="next">
            <span className={s.spacer} />
            <Button variant="primary" onClick={() => onDone(result)}>
              继续
            </Button>
          </div>
        </>
      )}
    </article>
  )
}
