import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ArrowRight,
  BookOpenCheck,
  Check,
  Plus,
  RefreshCw,
  Target,
  X,
} from 'lucide-react'
import {
  Button,
  Cite,
  IconButton,
  Notice,
  Skeleton,
  toast,
  useSoftReveal,
} from '../../ui'
import { MotivationQuoteContent } from '../../ui/MotivationQuoteContent'
import { useAuthStore } from '../../stores/authStore'
import { formatFullDay, localDay } from '../../lib/dates'
import { executeAgentAction, recordAgentActionFeedback } from '../../services/agentApi'
import { listProjects } from '../../services/conversationApi'
import { listGoals, updateGoalTask } from '../../services/goalApi'
import { getLearningRoadmap } from '../../services/learningRoadmapApi'
import { getPlan, savePlan } from '../../services/planApi'
import { getDailyStats } from '../../services/pomodoroApi'
import {
  getTodayPrimaryAction,
  type TodayPrimaryActionParams,
} from '../../services/todayApi'
import { studyTaskRoute } from '../../services/studyEntry'
import { ApiRequestError } from '../../services/apiClient'
import { usePageChrome, useShell } from '../../app/shell/shellStore'
import { qk, invalidateToday } from '../../app/queryClient'
import type { OfflineGoalTaskItem } from '../../hooks/useOfflineGoalTasks'
import { EvalDialog } from '../learning/EvalDialog'
import { asEvaluationTask, requiresTaskEvaluation } from '../learning/taskEvaluation'
import { appendTasks, checklistOf, toggleLine } from '../plans/planModel'
import { useCompanion } from '../companion/companionStore'
import { EvidencePanel } from './EvidencePanel'
import { TodayDataNotices } from './TodayDataNotices'
import { CoachSuggestion, todayCoachInsight, todayCoachSuggestion } from './CoachSuggestion'
import { LearningHandoff } from './LearningHandoff'
import { StudyHeatmap } from './StudyHeatmap'
import { TodayPrimaryActionCard } from './TodayPrimaryActionCard'
import { NoteMorningProbeCard } from './NoteMorningProbeCard'
import { tr, trf } from '../../i18n'
import {
  prioritizeDailyTasks,
  useTodayData,
  type DraftCard,
} from './useTodayData'
import s from './today.module.css'

const TASK_MARKER_RE = /<!--\s*task:(\d+):v\d+\s*-->/

function adjustmentStorageKey(userId?: number | string | null): string {
  return `mnemox.today.adjustment.${userId ?? 'anon'}`
}

function hasActiveAdjustment(adj?: TodayPrimaryActionParams | null): boolean {
  if (!adj) return false
  return (
    typeof adj.available_minutes === 'number' ||
    Boolean(adj.exclude_action_id) ||
    Boolean(adj.skip_review_today) ||
    typeof adj.goal_id === 'number'
  )
}

function normalizeAdjustment(adj?: TodayPrimaryActionParams | null): TodayPrimaryActionParams {
  if (!adj) return {}
  const next: TodayPrimaryActionParams = {}
  if (typeof adj.available_minutes === 'number' && Number.isFinite(adj.available_minutes)) {
    next.available_minutes = Math.max(0, Math.min(1440, Math.round(adj.available_minutes)))
  }
  if (typeof adj.exclude_action_id === 'string' && adj.exclude_action_id.trim()) {
    next.exclude_action_id = adj.exclude_action_id.trim()
  }
  if (adj.skip_review_today) {
    next.skip_review_today = true
  }
  if (typeof adj.goal_id === 'number' && Number.isFinite(adj.goal_id) && adj.goal_id > 0) {
    next.goal_id = Math.round(adj.goal_id)
  }
  return next
}

function readTodayAdjustment(userId: number | string | null | undefined, today: string): TodayPrimaryActionParams {
  try {
    const raw = window.sessionStorage.getItem(adjustmentStorageKey(userId))
    if (!raw) return {}
    const parsed = JSON.parse(raw) as { date?: string; params?: TodayPrimaryActionParams }
    if (parsed?.date !== today) {
      window.sessionStorage.removeItem(adjustmentStorageKey(userId))
      return {}
    }
    return normalizeAdjustment(parsed.params)
  } catch {
    return {}
  }
}

function writeTodayAdjustment(
  userId: number | string | null | undefined,
  today: string,
  params: TodayPrimaryActionParams,
): void {
  try {
    const clean = normalizeAdjustment(params)
    if (!hasActiveAdjustment(clean)) {
      window.sessionStorage.removeItem(adjustmentStorageKey(userId))
      return
    }
    window.sessionStorage.setItem(
      adjustmentStorageKey(userId),
      JSON.stringify({ date: today, params: clean }),
    )
  } catch {
    // Ignore storage unavailability in private/SSR contexts.
  }
}

type Data = ReturnType<typeof useTodayData>

/* ============================================================================
   Page
   ========================================================================== */
export function TodayPage() {
  const userId = useAuthStore(st => st.user?.id)
  const todayKey = localDay()
  const qc = useQueryClient()
  const [activeCite, setActiveCite] = useState<number | null>(null)
  const [secondaryOpen, setSecondaryOpen] = useState(false)
  const [secondaryIdle, setSecondaryIdle] = useState(false)
  const [adjustment, setAdjustmentState] = useState<TodayPrimaryActionParams>(() =>
    readTodayAdjustment(userId, todayKey),
  )
  const handoffWrapRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    setAdjustmentState(readTodayAdjustment(userId, todayKey))
  }, [userId, todayKey])

  const activeAdjustment = useMemo(() => normalizeAdjustment(adjustment), [adjustment])
  const adjusted = hasActiveAdjustment(activeAdjustment)
  const adjustmentKey = useMemo(() => JSON.stringify(activeAdjustment), [activeAdjustment])

  const updateAdjustment = (next: TodayPrimaryActionParams) => {
    const clean = normalizeAdjustment(next)
    setAdjustmentState(clean)
    writeTodayAdjustment(userId, todayKey, clean)
  }

  const resetAdjustment = () => {
    setAdjustmentState({})
    writeTodayAdjustment(userId, todayKey, {})
  }

  // Primary action always loads FIRST and independently of secondary details (G3 · C11, C15, D12).
  const primaryAction = useQuery({
    queryKey: ['today', 'primary-action', userId, adjustmentKey],
    queryFn: () => (adjusted ? getTodayPrimaryAction(activeAdjustment) : getTodayPrimaryAction()),
    enabled: userId != null,
    staleTime: 0,
    refetchOnWindowFocus: true,
  })

  // Secondary queries load on demand when <details> is opened or once primary settles (idle).
  useEffect(() => {
    if (userId == null || secondaryOpen || secondaryIdle) return
    if (primaryAction.isLoading) return
    let cancelled = false
    const timer = window.setTimeout(() => {
      if (!cancelled) setSecondaryIdle(true)
    }, 0)
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }, [userId, secondaryOpen, secondaryIdle, primaryAction.isLoading])

  const secondaryEnabled = userId != null && (secondaryOpen || secondaryIdle)
  const data = useTodayData({ enabled: secondaryEnabled })

  const heatmap = useQuery({
    queryKey: qk.pomodoroDaily(35),
    queryFn: () => getDailyStats(35),
    enabled: secondaryEnabled,
    staleTime: 60_000,
  })
  const todayPlan = useQuery({
    queryKey: ['plans', 'day', data.today],
    queryFn: () => getPlan(data.today),
    enabled: secondaryEnabled,
    staleTime: 30_000,
  })
  const activeGoals = useQuery({
    queryKey: [...qk.goals, 'active'],
    queryFn: () => listGoals('active'),
    enabled: secondaryEnabled,
    staleTime: 60_000,
  })
  const chatProjects = useQuery({
    queryKey: qk.projects,
    queryFn: () => listProjects(),
    enabled: secondaryEnabled,
    staleTime: 60_000,
  })
  const roadmap = useQuery({
    queryKey: ['learning-roadmap', 'auto'],
    queryFn: () => getLearningRoadmap('auto'),
    enabled: secondaryEnabled,
    staleTime: 60_000,
  })
  const insights = useQuery({
    queryKey: qk.coachInsights('active'),
    queryFn: async () => {
      const api = await import('../../services/coachApi')
      return typeof api.listCoachInsights === 'function' ? api.listCoachInsights('active', 5) : null
    },
    enabled: secondaryEnabled,
    staleTime: 20_000,
    refetchOnWindowFocus: true,
    retry: false,
  })
  const nudges = useQuery({
    queryKey: ['today', 'coach-suggestion', userId],
    queryFn: async () => {
      const { listCoachNudges } = await import('../../services/coachApi')
      return listCoachNudges(undefined, 30)
    },
    enabled: secondaryEnabled,
    staleTime: 20_000,
    refetchOnWindowFocus: true,
  })
  const hasCoachSuggestion = Boolean(
    todayCoachInsight(insights.data?.items ?? null)
    || todayCoachSuggestion(nudges.data ?? null),
  )

  const activeDaysCount = useMemo(
    () => (heatmap.data ?? []).filter(d => (d?.total_minutes ?? 0) > 0).length,
    [heatmap.data],
  )

  const setAsideOpen = useShell(st => st.setAsideOpen)
  const openCite = (n: number) => {
    setActiveCite(n)
    setAsideOpen(true)
  }

  const aside = useMemo(
    () => (
      <EvidencePanel
        sources={data.sources}
        active={activeCite}
        onActive={setActiveCite}
        memories={data.memories}
        candidates={data.candidates.data ?? []}
      />
    ),
    [data.sources, activeCite, data.memories, data.candidates.data],
  )

  usePageChrome({
    title: '今天',
    aside,
    asideLabel: '依据',
  })

  const pageRef = useRef<HTMLDivElement | null>(null)
  useSoftReveal(pageRef, [data.loading])
  const primaryTitle = primaryAction.data?.primary_action.title ?? data.plan.candidates[0]?.title ?? data.ctx.data?.active_goal?.title ?? null
  const setCompanionContext = useCompanion(st => st.setContext)
  useEffect(() => {
    setCompanionContext(primaryTitle)
    return () => setCompanionContext(null)
  }, [primaryTitle, setCompanionContext])

  const handleEditNextFocus = () => {
    setSecondaryOpen(true)
    window.setTimeout(() => {
      const wrap = handoffWrapRef.current
      wrap?.scrollIntoView?.({ behavior: 'smooth', block: 'center' })
      const editBtn = wrap
        ? [...wrap.querySelectorAll<HTMLButtonElement>('button')].find(btn =>
            /修改下一步|编辑/.test(btn.textContent ?? ''),
          )
        : null
      editBtn?.click()
    }, 0)
  }

  // Only show full-page error when BOTH secondary data AND primary action failed.
  if (data.error && !primaryAction.data && !primaryAction.isLoading) {
    return (
      <div className={s.page}>
        <TopHeader data={data} activeDays={activeDaysCount} />
        <Notice
          tone="danger"
          title="今天的学习安排暂时没能加载"
          actions={
            <Button size="sm" variant="secondary" icon={<RefreshCw />} onClick={data.refetchAll}>
              重新加载
            </Button>
          }
        >
          本地学习服务没有返回数据。确认后端已启动后再试一次。
        </Notice>
      </div>
    )
  }

  return (
    <div ref={pageRef} className={s.page}>
      <TopHeader data={data} activeDays={activeDaysCount} />
      {secondaryEnabled && !data.error && <TodayDataNotices data={data} />}

      <TodayPrimaryActionCard
        data={primaryAction.data}
        loading={primaryAction.isLoading}
        adjusting={primaryAction.isFetching && Boolean(primaryAction.data)}
        adjustment={activeAdjustment}
        onAdjust={updateAdjustment}
        onResetAdjustment={resetAdjustment}
        onEditNextFocus={handleEditNextFocus}
      />

      <details
        className={s.secondaryDetails}
        open={secondaryOpen}
        onToggle={e => setSecondaryOpen(e.currentTarget.open)}
      >
        <summary className={s.secondarySummary}>
          <span>{tr('展开今日更多细节（待办 · 专注热力图 · 项目进度 · 学习交接）')}</span>
        </summary>
        <div className={s.secondaryBody}>
          {data.error && (
            <Notice
              tone="warning"
              title="次要详情暂时没能加载"
              actions={
                <Button size="sm" variant="secondary" icon={<RefreshCw />} onClick={data.refetchAll}>
                  重新加载
                </Button>
              }
            >
              上方的今日主行动仍可直接操作；次要详情稍后重试即可。
            </Notice>
          )}
          {primaryAction.data?.primary_action.kind !== 'due_retest' && <NoteMorningProbeCard />}
          <div className={s.bentoGrid} data-reveal>
            <div className={s.colMain}>
              <TodayTasksCard
                data={data}
                planContent={todayPlan.data?.content ?? ''}
                planVersion={todayPlan.data?.version ?? 0}
                planLoading={todayPlan.isLoading}
                onPlanSaved={saved => {
                  qc.setQueryData(['plans', 'day', data.today], saved)
                  void qc.invalidateQueries({
                    predicate: q => q.queryKey[0] === 'plans' && q.queryKey[1] !== 'day',
                  })
                }}
              />

              {(hasCoachSuggestion || data.draftCards.length > 0) && (
                <div id="drafts" className={s.proposals}>
                  <CoachSuggestion />
                  {hasCoachSuggestion ? (
                    data.draftCards.length > 0 && (
                      <details className={s.moreDrafts}>
                        <summary className={s.moreDraftsSummary}>
                          {trf('还有 {0} 条待确认学习草案', [data.draftCards.length])}
                        </summary>
                        <div className={s.moreDraftsBody}>
                          <Drafts data={data} onCite={openCite} compact />
                        </div>
                      </details>
                    )
                  ) : (
                    <Drafts data={data} onCite={openCite} />
                  )}
                </div>
              )}
            </div>

            <div className={s.colSide}>
              <StudyHeatmap
                days={heatmap.data ?? []}
                today={data.today}
                loading={heatmap.isLoading}
              />
              <ProjectProgressCard
                goals={activeGoals.data ?? []}
                projects={(chatProjects.data ?? []).filter(p => !p.is_archived)}
                roadmap={roadmap.data ?? null}
                activeGoalCtx={data.ctx.data?.active_goal ?? null}
                loading={activeGoals.isLoading || chatProjects.isLoading}
              />
            </div>
          </div>

          <div ref={handoffWrapRef} className={s.handoffWrap} data-reveal>
            <LearningHandoff />
          </div>
        </div>
      </details>
    </div>
  )
}

/* ============================================================================
   Top Header — editorial serif date anchor + quiet quote + typographic metrics
   ========================================================================== */
function TopHeader({ data, activeDays }: { data: Data; activeDays: number }) {
  const navigate = useNavigate()
  const q = data.quote.data
  const studyMinutes = Math.round(data.dashboard.data?.today_study_minutes ?? 0)
  const dueReviews = data.dashboard.data?.due_review_count ?? 0

  return (
    <header className={s.topBar}>
      <div className={s.topMain}>
        <h1 className={s.topDateHeading}>{formatFullDay(data.today)}</h1>
        {q?.content && (
          <blockquote className={s.topQuote}>
            <MotivationQuoteContent quote={q} author />
          </blockquote>
        )}
      </div>

      <div className={s.topMetrics}>
        {studyMinutes > 0 && (
          <div className={s.metricItem}>
            <span className={s.metricLabel}>{tr('今日专注')}</span>
            <strong className={`${s.metricValue} mx-num`}>{trf('{0} 分钟', [studyMinutes])}</strong>
          </div>
        )}
        {activeDays > 0 && (
          <div className={s.metricItem}>
            <span className={s.metricLabel}>{tr('近月活跃')}</span>
            <strong className={`${s.metricValue} mx-num`}>{trf('{0} 天', [activeDays])}</strong>
          </div>
        )}
        {dueReviews > 0 && (
          <Link to="/review" className={`${s.metricItem} ${s.metricLink}`}>
            <span className={s.metricLabel}>{tr('待复习')}</span>
            <strong className={`${s.metricValue} ${s.metricEvidence} mx-num`}>{trf('{0} 项', [dueReviews])}</strong>
          </Link>
        )}
        <Button
          size="sm"
          variant="editorial"
          aria-label={tr('查看学习路线')}
          iconRight={<ArrowRight size={13} />}
          onClick={() => navigate('/roadmap')}
        >
          {tr('学习路线')}
        </Button>
      </div>
    </header>
  )
}

/* ============================================================================
   TodayTasksCard — unified today tasks + inline quick-add synced to Calendar
   ========================================================================== */
function TodayTasksCard({
  data,
  planContent,
  planVersion,
  planLoading,
  onPlanSaved,
}: {
  data: Data
  planContent: string
  planVersion: number
  planLoading: boolean
  onPlanSaved: (saved: { date: string; content: string; version?: number }) => void
}) {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const [newTask, setNewTask] = useState('')
  const [savingPlan, setSavingPlan] = useState(false)
  const [pendingTaskId, setPendingTaskId] = useState<number | null>(null)
  const [evalTask, setEvalTask] = useState<OfflineGoalTaskItem | null>(null)

  const goalTasks = useMemo(
    () => prioritizeDailyTasks(data.tasks.data ?? []),
    [data.tasks.data],
  )
  const goalTaskIds = useMemo(() => new Set(goalTasks.map(t => t.id)), [goalTasks])

  // Markdown checklist items created in Today or Plans; hide duplicates already backed by goalTasks.
  const planTasks = useMemo(() => {
    const rawLines = planContent.split('\n')
    return checklistOf(planContent).filter(item => {
      const m = TASK_MARKER_RE.exec(rawLines[item.line] ?? '')
      return !(m && goalTaskIds.has(Number(m[1])))
    })
  }, [planContent, goalTaskIds])

  const totalCount = goalTasks.length + planTasks.length
  const doneCount =
    goalTasks.filter(t => t.status === 'completed').length +
    planTasks.filter(t => t.done).length
  const dueReviewCount = data.reviews.data?.length ?? data.dashboard.data?.due_review_count ?? 0

  const persistPlanUpdate = async (buildNext: (currentContent: string) => string) => {
    if (savingPlan) return
    setSavingPlan(true)
    try {
      const saved = await savePlan(data.today, buildNext(planContent), planVersion)
      onPlanSaved(saved)
    } catch (error) {
      if (error instanceof ApiRequestError && error.status === 409) {
        try {
          const fresh = await getPlan(data.today)
          const saved = await savePlan(data.today, buildNext(fresh.content), fresh.version ?? 0)
          onPlanSaved(saved)
          return
        } catch (retryErr) {
          toast.error(retryErr instanceof Error ? retryErr.message : '同步今日任务失败')
          return
        }
      }
      toast.error(error instanceof Error ? error.message : '同步今日任务失败')
    } finally {
      setSavingPlan(false)
    }
  }

  const handleAddTask = async () => {
    const clean = newTask.trim()
    if (!clean || savingPlan) return
    await persistPlanUpdate(current => appendTasks(current, [clean]))
    setNewTask('')
  }

  const toggleGoalTask = async (taskId: number, skipEvaluation = false) => {
    const task = goalTasks.find(t => t.id === taskId)
    if (!task) return
    const nextStatus = task.status === 'completed' ? 'pending' : 'completed'
    if (nextStatus === 'completed' && !skipEvaluation && requiresTaskEvaluation(task)) {
      setEvalTask(asEvaluationTask(task))
      return
    }
    setPendingTaskId(taskId)
    try {
      await updateGoalTask(taskId, { status: nextStatus })
      await Promise.all([
        qc.invalidateQueries({ queryKey: qk.dailyTasks(data.today) }),
        qc.invalidateQueries({ queryKey: qk.dashboard }),
        qc.invalidateQueries({ queryKey: qk.goalContext() }),
        qc.invalidateQueries({ queryKey: ['plans'] }),
      ])
    } catch (error) {
      toast.error(error instanceof Error ? error.message : '更新任务失败')
    } finally {
      setPendingTaskId(null)
    }
  }

  return (
    <>
      <EvalDialog
        open={!!evalTask}
        task={evalTask}
        onOpenChange={open => { if (!open) setEvalTask(null) }}
        onEvaluated={() => { void invalidateToday(qc) }}
        onSkip={async () => {
          if (evalTask?._serverId != null) {
            await toggleGoalTask(evalTask._serverId, true)
          }
        }}
      />

      <section className={`${s.bentoCard} ${s.tasksCard}`} aria-label={tr('今日任务')}>
        <div className={s.cardHead}>
          <div className={s.cardTitleWrap}>
            <h2 className={s.cardTitle}>{tr('今日任务')}</h2>
            {totalCount > 0 && (
              <span className={s.cardMeta}>
                <span className="mx-num">{doneCount}</span> / <span className="mx-num">{totalCount}</span> {tr('已完成')}
              </span>
            )}
          </div>
          <Link to={`/plans?date=${data.today}`} className={s.cardActionLink}>
            <span>{tr('日历计划')}</span>
            <ArrowRight size={13} aria-hidden />
          </Link>
        </div>

        <form
          className={s.taskAddForm}
          data-has-value={newTask.trim() ? 'true' : undefined}
          onSubmit={e => {
            e.preventDefault()
            void handleAddTask()
          }}
        >
          <Plus size={15} className={s.taskAddIcon} aria-hidden />
          <input
            type="text"
            className={s.taskAddInput}
            placeholder={tr('写下今天要做的事，回车同步到日历…')}
            aria-label={tr('新增今日任务')}
            value={newTask}
            disabled={savingPlan}
            onChange={e => setNewTask(e.target.value)}
          />
          <button
            type="submit"
            className={s.taskAddSubmit}
            disabled={savingPlan || !newTask.trim()}
            aria-label={tr('添加今日任务')}
          >
            {tr('添加')}
          </button>
        </form>

        {data.tasks.isLoading || planLoading ? (
          <div className={s.skelStack}>
            {[0, 1, 2].map(i => (
              <Skeleton key={i} height={38} radius={8} />
            ))}
          </div>
        ) : totalCount === 0 ? (
          <div className={s.taskEmptyState}>
            <p className={s.taskEmpty}>
              {tr('今天还没有安排任务。在上方直接输入，即可同步到日历计划。')}
            </p>
            <div className={s.taskEmptyLinks}>
              <Button size="sm" variant="editorial" iconRight={<ArrowRight size={12} />} onClick={() => navigate('/materials')}>
                {tr('去资料库选一篇')}
              </Button>
              <Button size="sm" variant="editorial" iconRight={<ArrowRight size={12} />} onClick={() => navigate('/pomodoro')}>
                {tr('开启一段专注')}
              </Button>
            </div>
          </div>
        ) : (
          <ul className={s.taskList}>
            {goalTasks.map(task => {
              const done = task.status === 'completed'
              return (
                <li key={`goal-${task.id}`} className={`${s.taskRow} ${s.taskRowInteractive}`} data-done={done || undefined}>
                  <button
                    type="button"
                    className={s.taskCheck}
                    aria-label={done ? trf('取消完成：{0}', [task.title]) : trf('标记完成：{0}', [task.title])}
                    disabled={pendingTaskId === task.id}
                    onClick={() => void toggleGoalTask(task.id)}
                  >
                    {done && <Check size={12} aria-hidden />}
                  </button>
                  <button
                    type="button"
                    className={s.taskRowMainBtn}
                    aria-label={trf('打开：{0}', [task.title])}
                    onClick={() => navigate(studyTaskRoute(task))}
                  >
                    <span className={s.taskBody}>
                      <span className={s.taskTitle}>{task.title}</span>
                      {task.chapter_title && (
                        <span className={s.taskSub}>{task.chapter_title}</span>
                      )}
                    </span>
                    <ArrowRight size={14} className={s.taskRowArrow} aria-hidden />
                  </button>
                </li>
              )
            })}

            {planTasks.map(item => (
              <li key={`plan-${item.line}`} className={s.taskRow} data-done={item.done || undefined}>
                <button
                  type="button"
                  className={s.taskCheck}
                  aria-label={item.done ? trf('取消完成：{0}', [item.title]) : trf('标记完成：{0}', [item.title])}
                  disabled={savingPlan}
                  onClick={() => void persistPlanUpdate(current => toggleLine(current, item.line))}
                >
                  {item.done && <Check size={12} aria-hidden />}
                </button>
                <span className={s.taskBody}>
                  <span className={s.taskTitle}>{item.title}</span>
                </span>
              </li>
            ))}
          </ul>
        )}

        {dueReviewCount > 0 && (
          <div className={s.reviewStrip}>
            <span className={s.reviewStripText}>
              <BookOpenCheck size={14} aria-hidden />
              <span>{trf('有 {0} 项到期复习内容等待巩固', [dueReviewCount])}</span>
            </span>
            <Link to="/review" className={s.reviewStripAction}>
              <span>{tr('去复习')}</span>
              <ArrowRight size={13} aria-hidden />
            </Link>
          </div>
        )}
      </section>
    </>
  )
}

/* ============================================================================
   ProjectProgressCard — concise project & goal progress overview
   ========================================================================== */
function ProjectProgressCard({
  goals,
  projects,
  roadmap,
  activeGoalCtx,
  loading,
}: {
  goals: Array<{ id: number; title: string; status: string }>
  projects: Array<{ id: number; name: string; color: string; conversation_count: number; material_ids?: number[] }>
  roadmap: {
    goal?: { id: number; title: string } | null
    summary?: { required_total: number; mastered: number }
  } | null
  activeGoalCtx: { id: number; title: string; progress?: { pending_task_count?: number } } | null
  loading: boolean
}) {
  const items = useMemo(() => {
    const out: Array<{
      key: string
      title: string
      to: string
      meta: string
      ratio: number | null
      color?: string
    }> = []
    const seenNames = new Set<string>()

    for (const g of goals) {
      seenNames.add(g.title.trim())
      let ratio: number | null = null
      let meta = tr('暂无进度')
      if (roadmap?.goal?.id === g.id && roadmap.summary && roadmap.summary.required_total > 0) {
        const mastered = roadmap.summary.mastered
        const total = roadmap.summary.required_total
        ratio = Math.min(1, Math.max(0, mastered / total))
        meta = `${mastered}/${total}`
      } else if (activeGoalCtx?.id === g.id && activeGoalCtx.progress?.pending_task_count != null) {
        const pending = activeGoalCtx.progress.pending_task_count
        meta = pending > 0 ? trf('待学 {0} 项', [pending]) : tr('已清空待办')
        ratio = pending === 0 ? 1 : 0
      }
      out.push({
        key: `goal-${g.id}`,
        title: g.title,
        to: roadmap?.goal?.id === g.id ? '/roadmap' : '/goals',
        meta,
        ratio,
      })
    }

    for (const p of projects) {
      if (seenNames.has(p.name.trim())) continue
      const materials = p.material_ids?.length ?? 0
      const convs = p.conversation_count ?? 0
      const hasAny = materials > 0 || convs > 0
      out.push({
        key: `proj-${p.id}`,
        title: p.name,
        to: `/?project=${p.id}`,
        meta: hasAny ? trf('{0} 资料 · {1} 对话', [materials, convs]) : tr('暂无进度'),
        ratio: null,
        color: p.color,
      })
    }

    return out.slice(0, 5)
  }, [goals, projects, roadmap, activeGoalCtx])

  return (
    <section className={s.bentoCard} aria-label={tr('项目进度')}>
      <div className={s.cardHead}>
        <div className={s.cardTitleWrap}>
          <h2 className={s.cardTitle}>{tr('项目进度')}</h2>
        </div>
        <Link to="/goals" className={s.cardActionLink}>
          <span>{tr('全部目标')}</span>
          <ArrowRight size={13} aria-hidden />
        </Link>
      </div>

      {loading ? (
        <div className={s.skelStack}>
          <Skeleton height={34} radius={8} />
          <Skeleton height={34} radius={8} />
        </div>
      ) : items.length === 0 ? (
        <div className={s.projEmpty}>
          <Target size={15} aria-hidden />
          <span>{tr('暂无进行中的项目，去「目标」或「对话」创建后会自动同步到这里。')}</span>
        </div>
      ) : (
        <ul className={s.projList}>
          {items.map(item => (
            <li key={item.key}>
              <Link to={item.to} className={s.projRow}>
                <div className={s.projTop}>
                  <span className={s.projNameWrap}>
                    {item.color && (
                      <i
                        className={s.projDot}
                        style={{ backgroundColor: item.color }}
                        aria-hidden="true"
                      />
                    )}
                    <span className={s.projName}>{item.title}</span>
                  </span>
                  <span className={s.projMeta}>{item.meta}</span>
                </div>
                {item.ratio !== null && (
                  <div className={s.projTrack} aria-hidden="true">
                    <div
                      className={s.projFill}
                      style={{ width: `${Math.round(item.ratio * 100)}%` }}
                    />
                  </div>
                )}
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

/* ============================================================================
   Drafts — coach proposals that write nothing until confirmed
   ========================================================================== */
function Drafts({ data, onCite, compact = false }: { data: Data; onCite: (n: number) => void; compact?: boolean }) {
  const qc = useQueryClient()
  const [state, setState] = useState<Record<string, 'busy' | 'committed' | 'gone'>>({})
  const visible = data.draftCards.filter(d => state[d.id] !== 'gone')

  const confirm = async (d: DraftCard) => {
    setState(p => ({ ...p, [d.id]: 'busy' }))
    const res = await executeAgentAction(d.actionId)
    if (!res) {
      setState(p => {
        const n = { ...p }
        delete n[d.id]
        return n
      })
      toast.error('写入没有成功', { description: '建议可能已经变化，刷新后再试一次。' })
      return
    }
    setState(p => ({ ...p, [d.id]: 'committed' }))
    void recordAgentActionFeedback(d.actionId, { outcome: 'accepted' })
    void qc.invalidateQueries({ queryKey: qk.dailyTasks(data.today) })
    void qc.invalidateQueries({ queryKey: qk.goalContext() })
  }

  const dismiss = (d: DraftCard) => {
    setState(p => ({ ...p, [d.id]: 'gone' }))
    void recordAgentActionFeedback(d.actionId, { outcome: 'dismissed' })
  }

  if (!data.draftsLoading && data.draftCards.length === 0) return null

  const list = (
    <div className={s.drafts}>
      {data.draftsLoading && data.draftCards.length === 0 && <Skeleton height={118} radius={12} />}
      {!data.draftsLoading && visible.length === 0 && (
        <p className={s.helloSub} style={{ margin: 0, fontSize: 'var(--mx-type-meta)' }}>
          都处理完了。新的建议会出现在这里。
        </p>
      )}
      {visible.map(d => {
        const st = state[d.id]
        return (
          <article key={d.id} className={s.draft} data-state={st}>
            <div className={s.draftTop}>
              <span className={s.draftKind}>{st === 'committed' ? trf('已写入{0}', [tr(d.kind)]) : trf('{0}草案', [tr(d.kind)])}</span>
              <span className={s.draftFrom}>来自今天的分析</span>
              {d.cites.length > 0 && (
                <span className={s.draftCites}>
                  {d.cites.map(c => (
                    <Cite key={c} n={c} onClick={() => onCite(c)} />
                  ))}
                </span>
              )}
            </div>
            <h4 className={s.draftTitle}>{d.title}</h4>
            <p className={s.draftBody}>{d.body}</p>
            <div className={s.draftActions}>
              {st === 'committed' ? (
                <span className={s.stamp}>
                  <Check aria-hidden />
                  已确认
                </span>
              ) : (
                <>
                  <Button size="sm" variant="primary" icon={<Check />} loading={st === 'busy'} onClick={() => void confirm(d)}>
                    确认写入
                  </Button>
                  <span className={s.spacer} />
                  <IconButton label="不需要" size="sm" disabled={st === 'busy'} onClick={() => dismiss(d)}>
                    <X />
                  </IconButton>
                </>
              )}
            </div>
          </article>
        )
      })}
    </div>
  )

  if (compact) return list

  return (
    <section className={s.bentoCard} aria-label={tr('待你确认')}>
      <div className={s.cardHead}>
        <div className={s.cardTitleWrap}>
          <h2 className={s.cardTitle}>{tr('待你确认')}</h2>
          <span className={s.cardMeta}>{tr('教练的建议，确认后才会写入')}</span>
        </div>
      </div>
      {list}
    </section>
  )
}
