import { useCallback, useMemo, useState } from 'react'
import { deriveTodayAvailability } from './todayAvailability'
import { useQueries, useQuery } from '@tanstack/react-query'
import { useAuthStore } from '../../stores/authStore'
import { getDashboard } from '../../services/learningApi'
import {
  getAgentActionDraft,
  getAgentBrief,
  getAgentCoreProfile,
  getAgentGoalContext,
  listAgentMemoryCandidates,
  type AgentAction,
  type AgentActionDraftResponse,
} from '../../services/agentApi'
import { getDailyStats } from '../../services/pomodoroApi'
import { getCurrentQuote } from '../../services/motivationApi'
import { listDailyTasks, type GoalTaskItem } from '../../services/goalApi'
import { studyTaskRoute } from '../../services/studyEntry'
import { listReviewTasks, type ReviewTaskItem } from '../../services/reviewApi'
import { qk } from '../../app/queryClient'
import { formatMonthDay, parseServerTime } from '../../lib/dates'
import { buildEvidence, citeFor, parseCoreProfile, type EvidenceSource } from './evidence'

export function localDay(d = new Date()): string {
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}

/** One thing the learner could do now. Title, reason, button and destination always come from the same source. */
export interface Candidate {
  key: string
  kind: 'review' | 'task' | 'drill' | 'focus' | 'mission'
  title: string
  reason: string
  cta: string
  route: string
  cites: number[]
  recall?: string
}

/** A setup task is not a study session and should not suggest a Pomodoro. */
export function shouldOfferFocusTimer(candidate: Candidate): boolean {
  if (candidate.kind === 'review') return false
  const setupRoute = ['/goals', '/materials', '/settings'].some(route =>
    candidate.route === route || candidate.route.startsWith(`${route}?`))
  const setupTitle = /^(?:先|请|去)?(?:创建|新建|设置|添加|完善|选择)(?:一个|一项|一份)?(?:当前|你的)?(?:学习)?(?:目标|资料|偏好|计划)/.test(candidate.title) ||
    /^(?:先|请|去)?(?:导入|上传)(?:一份|一些)?资料/.test(candidate.title)
  return !(setupRoute && setupTitle)
}

export interface QueueItem {
  key: string
  kind: 'review' | 'task' | 'wrong' | 'focus'
  title: string
  detail: string
  done: boolean
  route: string
  taskId?: number
  tone?: 'evidence' | 'danger'
}

export interface DraftCard {
  id: string
  actionId: string
  kind: '任务' | '笔记' | '记忆'
  title: string
  body: string
  cites: number[]
  response: AgentActionDraftResponse
}

const TASK_KIND: Record<string, string> = {
  learn: '学习',
  summarize: '复盘',
  practice: '练习',
  review: '复习',
}

/** Actions whose draft writes something, shown as "待你确认". */
// Must match the action ids emitted by backend agent_service (write-type drafts).
const WRITE_ACTIONS = ['weakness_drill', 'reduce_distraction', 'make_today_minimum_plan', 'maintain_rhythm']

export type TodayTaskLimitSetting = 'auto' | '3' | '4' | '5' | 'all'
const VALID_TODAY_LIMITS = new Set<TodayTaskLimitSetting>(['auto', '3', '4', '5', 'all'])

function todayLimitStorageKey(userId?: number | string | null): string {
  return `mnemox.today.taskLimit.${userId ?? 'anon'}`
}

export function readTodayTaskLimit(userId?: number | string | null): TodayTaskLimitSetting {
  try {
    const raw = window.localStorage.getItem(todayLimitStorageKey(userId))
    if (raw && VALID_TODAY_LIMITS.has(raw as TodayTaskLimitSetting)) {
      return raw as TodayTaskLimitSetting
    }
  } catch {
    // Ignore storage unavailability in private/SSR contexts.
  }
  return 'auto'
}

export function writeTodayTaskLimit(value: TodayTaskLimitSetting, userId?: number | string | null): void {
  try {
    window.localStorage.setItem(todayLimitStorageKey(userId), value)
  } catch {
    // Ignore storage errors.
  }
}

export function resolveMaxRoadmapParam(setting: TodayTaskLimitSetting): number | undefined {
  if (setting === 'auto') return undefined
  if (setting === 'all') return 50
  return Number(setting)
}

export interface UseTodayDataOptions {
  enabled?: boolean
}

export function useTodayData(options?: UseTodayDataOptions) {
  const enabled = options?.enabled ?? true
  const today = localDay()
  const userId = useAuthStore(st => st.user?.id)
  const [dailyLimit, setDailyLimitState] = useState<TodayTaskLimitSetting>(() => readTodayTaskLimit(userId))
  const setDailyLimit = useCallback(
    (next: TodayTaskLimitSetting) => {
      setDailyLimitState(next)
      writeTodayTaskLimit(next, userId)
    },
    [userId],
  )
  const maxRoadmap = resolveMaxRoadmapParam(dailyLimit)
  const dashboard = useQuery({ queryKey: qk.dashboard, queryFn: getDashboard, enabled })
  const ctx = useQuery({ queryKey: qk.goalContext(), queryFn: () => getAgentGoalContext(), enabled })
  const brief = useQuery({ queryKey: qk.brief(false), queryFn: () => getAgentBrief(false), staleTime: 60_000, enabled })
  const tasks = useQuery({
    queryKey: [...qk.dailyTasks(today), dailyLimit],
    queryFn: () => listDailyTasks(today, maxRoadmap),
    enabled,
  })
  const reviews = useQuery({ queryKey: qk.reviewTasks('due', 'all'), queryFn: () => listReviewTasks('due', 'all'), enabled })
  const week = useQuery({ queryKey: qk.pomodoroDaily(7), queryFn: () => getDailyStats(7), staleTime: 60_000, enabled })
  const quote = useQuery({ queryKey: qk.motivation, queryFn: () => getCurrentQuote(), staleTime: 30 * 60_000, enabled })
  const core = useQuery({ queryKey: qk.coreProfile, queryFn: getAgentCoreProfile, staleTime: 5 * 60_000, enabled })
  const candidates = useQuery({ queryKey: qk.memoryCandidates, queryFn: listAgentMemoryCandidates, staleTime: 60_000, enabled })

  const writeActions = useMemo(
    () => (brief.data?.next_actions ?? []).filter(a => WRITE_ACTIONS.includes(a.id)).slice(0, 2),
    [brief.data],
  )
  const drafts = useQueries({
    queries: writeActions.map(a => ({
      queryKey: ['agent', 'action-draft', a.id, brief.data?.generated_at],
      queryFn: () => getAgentActionDraft(a.id),
      staleTime: 5 * 60_000,
      enabled,
    })),
  })

  const sources: EvidenceSource[] = useMemo(
    () => buildEvidence(ctx.data, brief.data, core.data),
    [ctx.data, brief.data, core.data],
  )

  const availability = deriveTodayAvailability({ dashboard, goals: ctx, tasks, reviews })
  const plan = useMemo<ReturnType<typeof buildToday>>(
    () => availability.recommendationsReady
      ? buildToday(dashboard.data, ctx.data, brief.data?.next_actions ?? [], reviews.data ?? [], tasks.data ?? [], sources)
      : { candidates: [], extras: [], minimumDone: false, setup: null },
    [availability.recommendationsReady, dashboard.data, ctx.data, brief.data, reviews.data, tasks.data, sources],
  )

  const queue: QueueItem[] = useMemo(() => buildQueue(tasks.data ?? [], reviews.data ?? []), [tasks.data, reviews.data])

  const draftCards: DraftCard[] = useMemo(() => {
    const out: DraftCard[] = []
    drafts.forEach((q, i) => {
      const res = q.data
      const action = writeActions[i]
      if (!res || !action || !res.requires_confirmation || res.draft.operation !== 'create_task') return
      out.push({
        id: `${action.id}:${res.draft.title}`,
        actionId: action.id,
        kind: '任务',
        title: res.draft.title || action.title,
        body: sentence([
          res.draft.description,
          res.draft.estimated_minutes ? `预计 ${res.draft.estimated_minutes} 分钟` : '',
          res.draft.planned_date ? `排在${monthDay(res.draft.planned_date)}` : '',
        ]),
        cites: citeFor(sources, [action.reason, ...(action.explainability?.data_signals ?? [])]),
        response: res,
      })
    })
    return out
  }, [drafts, writeActions, sources])

  const memories = useMemo(() => {
    const groups = parseCoreProfile(core.data)
    const label: Record<string, string> = { goal: '学习目标', style: '学习偏好', pattern: '行为规律' }
    return groups.flatMap(g => g.items.slice(0, 2).map(text => ({ text: text.replace(/^画像摘要：/, ''), meta: `${label[g.category] ?? g.category} · 已确认` })))
  }, [core.data])

  const loading = enabled && (dashboard.isLoading || ctx.isLoading || tasks.isLoading || reviews.isLoading)
  const error = enabled && availability.allUnavailable

  return {
    today,
    dashboard,
    ctx,
    brief,
    tasks,
    reviews,
    week,
    quote,
    candidates,
    sources,
    plan,
    queue,
    draftCards,
    draftsLoading: drafts.some(d => d.isLoading),
    memories,
    dailyLimit,
    setDailyLimit,
    loading,
    error,
    criticalStates: availability.criticalStates,
    recommendationsReady: availability.recommendationsReady,
    queueKnownEmpty: availability.queueKnownEmpty,
    tasksAllDone: availability.recommendationsReady && (tasks.data?.length ?? 0) > 0
      && tasks.data!.every(task => task.status === 'completed'),
    reviewsDone: availability.recommendationsReady && reviews.data?.length === 0,
    refetchAll: () => {
      void dashboard.refetch()
      void ctx.refetch()
      void brief.refetch()
      void tasks.refetch()
      void reviews.refetch()
    },
  }
}

/* ---------------------------------------------------------------------------
   Today: ONE thing to do now, picked from what actually applies right now.

   Order: due reviews → unfinished earlier roadmap tasks (carryover) →
   today's unfinished tasks → a weak spot → the goal's next focus →
   coach mission. A missed day never implies a finished lesson.
   Things already done drop out. Once today's minimum is done, the rest
   become optional extras ("想多做一点"). No durations are invented here: focus
   uses the learner's own pomodoro setting.
--------------------------------------------------------------------------- */
const MAX_CANDIDATES = 3

export function buildToday(
  dash: Awaited<ReturnType<typeof getDashboard>> | undefined,
  ctx: Awaited<ReturnType<typeof getAgentGoalContext>> | undefined,
  actions: AgentAction[],
  reviews: ReviewTaskItem[],
  tasks: GoalTaskItem[],
  sources: EvidenceSource[],
) {
  const mission = dash?.today_mission
  const focus = ctx?.today_focus
  const all: Candidate[] = []
  const add = (c: Candidate) => {
    if (c.title && !all.some(x => x.title === c.title)) all.push(c)
  }

  if (reviews.length > 0) {
    const questions = reviews.filter(r => r.item_type === 'question').length
    add({
      key: 'review', kind: 'review',
      title: questions ? `复习 ${reviews.length} 项到期内容（含 ${questions} 道题）` : `复习 ${reviews.length} 项到期内容`,
      reason: '这些今天到期，趁还记得一点时回忆一遍，比过几天再看省力得多。',
      cta: '开始复习', route: '/review', cites: citeFor(sources, ['复习 到期']),
    })
  }
  const pendingTasks = prioritizeDailyTasks(tasks.filter(t => t.status !== 'completed'))
  for (const t of pendingTasks.slice(0, 2)) {
    add({
      key: `task-${t.id}`, kind: 'task', title: t.title,
      reason: sentence([
        t.is_carryover
          ? `这是原定 ${formatMonthDay(t.planned_date!)} 的未完成学习任务；今天接着学，不跳过前置内容`
          : '这是你今天计划里还没完成的事',
        t.chapter_title ? `对应「${t.chapter_title}」` : '',
      ]),
      cta: '去完成', route: studyTaskRoute(t), cites: citeFor(sources, [t.title]),
    })
  }
  const drill = actions.find(a => a.id === 'weakness_drill')
  if (drill) {
    add({
      key: 'drill', kind: 'drill',
      title: drill.title.replace(/^针对薄弱点专项练习：/, '补一补：'),
      reason: drill.reason, cta: '开始练习', route: safeRoute(drill.route, '/wrong-questions'),
      cites: citeFor(sources, [drill.reason, ...(drill.explainability?.data_signals ?? [])]),
    })
  }
  if (focus) {
    add({
      key: 'focus', kind: 'focus', title: focus.title, reason: focus.reason,
      cta: '开始', route: safeRoute(focus.route, '/goals'), cites: citeFor(sources, [focus.reason]),
    })
  }
  if (mission && mission.kind !== 'setup') {
    add({
      key: 'mission', kind: 'mission', title: mission.title, reason: mission.reason,
      cta: mission.cta || '开始', route: safeRoute(mission.route, '/pomodoro'),
      cites: citeFor(sources, [mission.reason]), recall: mission.active_recall_prompt || undefined,
    })
  }

  const completedToday = tasks.filter(t => t.status === 'completed').length
  const studiedToday = (dash?.today_study_minutes ?? 0) > 0
  // Today's minimum is done once something got done and nothing is due or still planned.
  const minimumDone = (completedToday > 0 || studiedToday) && reviews.length === 0 && pendingTasks.length === 0
  const candidates = all.slice(0, MAX_CANDIDATES)
  return {
    candidates: minimumDone ? [] : candidates,
    extras: minimumDone ? candidates : [],
    minimumDone,
    setup: !minimumDone && candidates.length === 0 && mission?.kind === 'setup' ? mission : null,
  }
}

function safeRoute(route: string | undefined, fallback: string): string {
  return route && route.startsWith('/') && !route.startsWith('//') ? route : fallback
}

/** Join clauses into one Chinese sentence without doubled punctuation. */
export function sentence(parts: Array<string | undefined | null>): string {
  const clean = parts
    .map(p => (p ?? '').trim().replace(/[。．.，,；;]+$/u, ''))
    .filter(Boolean)
  return clean.length ? `${clean.join('，')}。` : ''
}

export function monthDay(iso: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso)
  return m ? formatMonthDay(m[0]) : iso
}

/* ---------------------------------------------------------------------------
   Queue: today's tasks + due reviews, as one ordered list.
--------------------------------------------------------------------------- */
export function prioritizeDailyTasks(tasks: GoalTaskItem[]): GoalTaskItem[] {
  // A missed session stays ahead of newer lessons, regardless of server
  // response order. Do not mutate the task objects or their planned dates.
  return [...tasks].sort((a, b) =>
    Number(Boolean(b.is_carryover)) - Number(Boolean(a.is_carryover))
    || (a.planned_date ?? '').localeCompare(b.planned_date ?? '')
    || a.id - b.id,
  )
}

function buildQueue(tasks: GoalTaskItem[], reviews: ReviewTaskItem[]): QueueItem[] {
  const items: QueueItem[] = []
  if (reviews.length > 0) {
    const overdue = reviews.filter(r => r.next_review_at && (parseServerTime(r.next_review_at)?.getTime() ?? Infinity) < Date.now() - 86_400_000).length
    items.push({
      key: 'review',
      kind: 'review',
      title: `到期复习 · ${reviews[0].chapter_title || '复习队列'}`,
      detail: `${reviews.length} 项${overdue ? ` · ${overdue} 项逾期` : ''}`,
      done: false,
      route: '/review',
      tone: 'evidence',
    })
  }
  for (const t of prioritizeDailyTasks(tasks)) {
    items.push({
      key: `task-${t.id}`,
      kind: t.task_type === 'review' ? 'review' : 'task',
      title: t.title,
      detail: [
        t.is_carryover ? `待续学 · 原定 ${t.planned_date ? formatMonthDay(t.planned_date) : '此前'}` : TASK_KIND[t.task_type ?? ''] ?? '任务',
        t.chapter_title,
      ].filter(Boolean).join(' · '),
      done: t.status === 'completed',
      route: studyTaskRoute(t),
      taskId: t.id,
    })
  }
  // Done items sink to the top of the timeline (morning → now).
  return [...items.filter(i => i.done), ...items.filter(i => !i.done)]
}
