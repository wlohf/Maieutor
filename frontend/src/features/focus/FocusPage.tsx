import { getLocale } from '../../i18n'
import { getGoalTask, listDailyTasks } from '../../services/goalApi'
import { FocusCompletionDialog } from './FocusCompletionDialog'
import { FocusInstrument, MAX_FOCUS_MINUTES, type FocusInstrumentKind } from './FocusInstrument'
import { FocusStatsPage } from './FocusStatsPage'
import { prepareFocusSound } from './focusFeedback'
import { MotivationQuoteContent } from '../../ui/MotivationQuoteContent'
import { useEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  ArrowUpRight,
  BarChart3,
  Clock,
  Coffee,
  Compass,
  FolderPlus,
  Hourglass,
  ImageMinus,
  ImagePlus,
  Lightbulb,
  Pause,
  Pencil,
  Play,
  Plus,
  RotateCcw,
  Square,
  Trash2,
  Volume2,
  VolumeX,
  X,
} from 'lucide-react'
import {
  Button,
  Chip,
  Confirm,
  Dialog,
  Field,
  IconButton,
  Input,
  Notice,
  RadioCards,
  Segmented,
  Select,
  toast,
} from '../../ui'
import { usePomodoroStore, type DateRange } from '../../stores/pomodoroStore'
import { useAuthStore } from '../../stores/authStore'
import { getCurrentQuote } from '../../services/motivationApi'
import { uploadBackgroundImageStrict } from '../../services/imageApi'
import { getApiErrorMessage, withAuthQuery } from '../../services/apiClient'
import { evaluateCoach } from '../../services/coachApi'
import { usePageChrome } from '../../app/shell/shellStore'
import { qk } from '../../app/queryClient'
import { fromLocalDay, localDay, parseServerTime } from '../../lib/dates'
import s from './focus.module.css'

/* Reuse the account-scoped keys from the previous focus page. */
const TASK_KEY = 'mnemox_pomodoro_focus_tasks'
const SET_KEY = 'mnemox_pomodoro_task_sets'
const INSTRUMENT_KEY = 'mnemox_focus_instrument'
const DEFAULT_SET = 'default'

const SWATCHES = [
  'oklch(0.52 0.09 164)',
  'oklch(0.43 0.105 258)',
  'oklch(0.56 0.14 55)',
  'oklch(0.525 0.175 27)',
  'oklch(0.55 0.1 300)',
  'oklch(0.6 0.08 220)',
  'oklch(0.45 0.03 264)',
]

interface TaskSet {
  id: string
  name: string
  color: string
  createdAt: string
}
interface FocusTask {
  id: string
  title: string
  minutes: number
  setId: string
  color: string
  completed: boolean
  createdAt: string
  updatedAt: string
  completedAt?: string | null
  lastStartedAt?: string | null
}

function readJson<T>(key: string, fallback: T): T {
  try {
    const raw = localStorage.getItem(key)
    return raw ? (JSON.parse(raw) as T) : fallback
  } catch {
    return fallback
  }
}
function readInstrument(): FocusInstrumentKind {
  try {
    return localStorage.getItem(INSTRUMENT_KEY) === 'hourglass' ? 'hourglass' : 'dial'
  } catch {
    return 'dial'
  }
}
const uid = () => `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
const clampMinutes = (n: number) => Math.max(1, Math.min(MAX_FOCUS_MINUTES, Math.floor(Number(n) || 25)))
const FOCUS_PRESETS = [15, 25, 45, 60]
const norm = (t: string) => t.trim().toLowerCase()
function shortSealLabel(name: string): string {
  const clean = name.trim()
  if (!clean) return '专注'
  return [...clean].length > 5 ? [...clean].slice(0, 4).join('') + '…' : clean
}

type StopReason = 'early_done' | 'interrupted' | 'distracted'
const STOP_REASONS: Array<{ value: StopReason; title: string; description: string }> = [
  { value: 'early_done', title: '提前完成了', description: '记录实际用时和提前完成的原因。' },
  { value: 'interrupted', title: '临时有事，被打断了', description: '保留本次用时，并标记为外部中断。' },
  { value: 'distracted', title: '状态不好，没学进去', description: '走神了。教练会帮你看看怎么调整下一轮。' },
]

export function FocusPage() {
  const accountId = useAuthStore(st => st.user?.id)
  const [params] = useSearchParams()
  // The timer ticker lives in App.tsx, so switching to the full statistics
  // view does not interrupt an active focus session.
  if (params.get('view') === 'stats') return <FocusStatsPage />
  return <AccountFocusPage key={accountId ?? 'guest'} accountId={accountId ?? 'guest'} />
}

function AccountFocusPage({ accountId }: { accountId: number | 'guest' }) {
  const taskKey = `${TASK_KEY}:user:${accountId}`
  const setKey = `${SET_KEY}:user:${accountId}`
  const navigate = useNavigate()
  const [params] = useSearchParams()
  const en = getLocale() === 'en-US'
  const taskIdParam = Number(params.get('task_id'))
  const linkedTaskId = Number.isSafeInteger(taskIdParam) && taskIdParam > 0 ? taskIdParam : undefined
  const linkedTask = useQuery({ queryKey: ['focus', 'task', linkedTaskId], queryFn: () => getGoalTask(linkedTaskId!), enabled: !!linkedTaskId })
  const dailyTasks = useQuery({ queryKey: ['focus', 'daily-tasks', localDay()], queryFn: () => listDailyTasks(localDay()), enabled: accountId !== 'guest' })
  const coachAttemptId = params.get('coach_attempt')?.trim() || null
  const roadmapNodeTitle = params.get('focus_title')?.trim() || null
  const coachMinutesRaw = Number(params.get('coach_minutes') || params.get('quick'))
  const suggestedMinutes = Number.isFinite(coachMinutesRaw) && coachMinutesRaw > 0 ? clampMinutes(coachMinutesRaw) : null

  const isRunning = usePomodoroStore(st => st.isRunning)
  const isPaused = usePomodoroStore(st => st.isPaused)
  const currentTask = usePomodoroStore(st => st.currentTask)
  const timerMode = usePomodoroStore(st => st.timerMode)
  const records = usePomodoroStore(st => st.records)
  const backgroundImage = usePomodoroStore(st => st.backgroundImage)
  const soundEnabled = usePomodoroStore(st => st.soundEnabled)
  const pendingCompletion = usePomodoroStore(st => st.pendingCompletion)
  const lastSyncError = usePomodoroStore(st => st.lastSyncError)

  const [instrument, setInstrument] = useState<FocusInstrumentKind>(readInstrument)
  const [taskName, setTaskName] = useState(() => roadmapNodeTitle ?? '')
  const [fromMapBadge, setFromMapBadge] = useState<string | null>(roadmapNodeTitle)
  const [minutes, setMinutes] = useState(() => suggestedMinutes ?? usePomodoroStore.getState().focusDuration ?? 25)
  const [customOpen, setCustomOpen] = useState(false)
  const [customMinutes, setCustomMinutes] = useState('')
  const [customError, setCustomError] = useState('')
  const [stopOpen, setStopOpen] = useState(false)
  const [stopReason, setStopReason] = useState<StopReason>('early_done')
  const pausedByStopDialogRef = useRef(false)
  const [range, setRange] = useState<DateRange>('week')
  const [sets, setSets] = useState<TaskSet[]>(() => {
    const list = readJson<TaskSet[]>(setKey, [])
    return list.some(x => x.id === DEFAULT_SET) ? list : [{ id: DEFAULT_SET, name: '待办', color: SWATCHES[0], createdAt: new Date(0).toISOString() }, ...list]
  })
  const [tasks, setTasks] = useState<FocusTask[]>(() => readJson<FocusTask[]>(taskKey, []))
  const [activeSet, setActiveSet] = useState<string>('all')
  const [editing, setEditing] = useState<FocusTask | 'new' | null>(null)
  const [form, setForm] = useState({ title: '', minutes: 25, setId: DEFAULT_SET, color: SWATCHES[0] })
  const [setDialog, setSetDialog] = useState(false)
  const [newSet, setNewSet] = useState('')
  const [deleting, setDeleting] = useState<FocusTask | null>(null)
  const [uploading, setUploading] = useState(false)
  const [syncing, setSyncing] = useState(false)
  const fileRef = useRef<HTMLInputElement | null>(null)
  const quote = useQuery({ queryKey: qk.motivation, queryFn: () => getCurrentQuote(), staleTime: 30 * 60_000 })

  usePageChrome({ title: '专注' })

  useEffect(() => {
    void usePomodoroStore.getState().loadBackgroundImagePreference()
  }, [])
  useEffect(() => {
    try {
      localStorage.setItem(INSTRUMENT_KEY, instrument)
    } catch {
      /* ignore storage errors */
    }
  }, [instrument])
  useEffect(() => {
    if (suggestedMinutes && !isRunning && !isPaused) setMinutes(suggestedMinutes)
  }, [isPaused, isRunning, suggestedMinutes])
  useEffect(() => {
    if (roadmapNodeTitle && !isRunning && !isPaused) {
      setTaskName(roadmapNodeTitle)
      setFromMapBadge(roadmapNodeTitle)
    }
  }, [roadmapNodeTitle, isPaused, isRunning])
  useEffect(() => localStorage.setItem(setKey, JSON.stringify(sets)), [sets, setKey])
  useEffect(() => localStorage.setItem(taskKey, JSON.stringify(tasks)), [tasks, taskKey])

  useEffect(() => {
    if (linkedTask.data && !isRunning && !isPaused) setTaskName(linkedTask.data.title)
  }, [linkedTask.data, isRunning, isPaused])

  const active = isRunning || isPaused
  const isBreak = timerMode === 'break'
  const ringColor = isBreak ? 'var(--mx-success)' : 'var(--mx-live)'
  const photo = backgroundImage ? withAuthQuery(backgroundImage) : null

  const applyCustomMinutes = () => {
    const raw = customMinutes.trim()
    const value = Number(raw)
    if (!/^\d+$/.test(raw) || !Number.isSafeInteger(value) || value < 1 || value > MAX_FOCUS_MINUTES) {
      setCustomError(en ? `Enter a whole number from 1 to ${MAX_FOCUS_MINUTES}.` : `请输入 1～${MAX_FOCUS_MINUTES} 的整数分钟数`)
      return
    }
    setMinutes(value)
    setCustomError('')
    setCustomOpen(false)
  }

  const handleDialMinutesChange = (next: number) => {
    setMinutes(next)
    if (customOpen) {
      setCustomOpen(false)
      setCustomError('')
    }
  }

  const guard = () => {
    if (active) {
      toast.warning('已有一段专注正在进行')
      return false
    }
    return true
  }

  const start = (title?: string, mins?: number, taskId?: number) => {
    if (!guard()) return
    const name = (title ?? taskName).trim() || '专注学习'
    const m = clampMinutes(mins ?? minutes)
    prepareFocusSound()
    const associatedId = taskId ?? (title === undefined ? linkedTaskId : undefined)
    usePomodoroStore.getState().startTimer(name, m, associatedId, coachAttemptId)
    const now = new Date().toISOString()
    setTasks(prev => prev.map(t => (norm(t.title) === norm(name) ? { ...t, lastStartedAt: now, updatedAt: now, completed: false, completedAt: null } : t)))
    if (coachAttemptId || roadmapNodeTitle) navigate('/pomodoro', { replace: true })
  }

  useEffect(() => {
    if (!active && stopOpen) {
      pausedByStopDialogRef.current = false
      setStopOpen(false)
    }
  }, [active, stopOpen])

  const confirmStop = () => {
    pausedByStopDialogRef.current = false
    const { currentBackendId, startedAt, pausedAt, pausedTotalMs, completeTimer } = usePomodoroStore.getState()
    const now = pausedAt ?? Date.now()
    const elapsedMs = startedAt ? Math.max(0, now - startedAt - pausedTotalMs) : 0
    const actualMinutes = Math.max(0.1, Math.round((elapsedMs / 60000) * 10) / 10)
    const name = currentTask
    completeTimer(undefined, { startBreak: false, completed: false, stopReason })
    if (currentBackendId && stopReason !== 'early_done') {
      void evaluateCoach({
        event: {
          event_type: stopReason === 'interrupted' ? 'pomodoro.interrupted' : 'pomodoro.distracted',
          source: 'pomodoro',
          payload: { pomodoro_id: currentBackendId, task_name: name, actual_minutes: actualMinutes, stop_reason: stopReason },
          severity: 'info',
          dedupe_key: `pomodoro-stop:${currentBackendId}:${stopReason}`,
        },
        include_memories: true,
      })
    }
    setStopOpen(false)
  }

  const closeStopDialog = () => {
    setStopOpen(false)
    if (pausedByStopDialogRef.current) {
      pausedByStopDialogRef.current = false
      const cur = usePomodoroStore.getState()
      if (cur.isPaused && !cur.isRunning && !cur.needsOvertimeConfirm) {
        cur.resumeTimer()
      }
    }
  }

  const stop = () => {
    const cur = usePomodoroStore.getState()
    if (isBreak) {
      cur.resetTimer()
      return
    }
    if (cur.cancelAccidentalStart()) {
      pausedByStopDialogRef.current = false
      setStopOpen(false)
      return
    }
    if (isRunning && !isPaused) {
      cur.pauseTimer()
      const after = usePomodoroStore.getState()
      if ((!after.isRunning && !after.isPaused) || after.needsOvertimeConfirm) {
        pausedByStopDialogRef.current = false
        return
      }
      pausedByStopDialogRef.current = true
    } else {
      pausedByStopDialogRef.current = false
    }
    setStopReason('early_done')
    setStopOpen(true)
  }

  /* -------- tasks -------- */
  const visibleTasks = useMemo(() => {
    const list = activeSet === 'all' ? tasks : tasks.filter(t => t.setId === activeSet)
    return [...list].sort((a, b) => Number(a.completed) - Number(b.completed) || (b.lastStartedAt || b.updatedAt).localeCompare(a.lastStartedAt || a.updatedAt))
  }, [activeSet, tasks])
  const statsByName = useMemo(() => {
    const map = new Map<string, { count: number; minutes: number }>()
    for (const r of records) {
      const k = norm(r.taskName)
      const e = map.get(k) ?? { count: 0, minutes: 0 }
      map.set(k, { count: e.count + 1, minutes: e.minutes + r.duration })
    }
    return map
  }, [records])

  const openEditor = (task: FocusTask | 'new') => {
    if (task === 'new') setForm({ title: taskName, minutes, setId: activeSet === 'all' ? DEFAULT_SET : activeSet, color: SWATCHES[tasks.length % SWATCHES.length] })
    else setForm({ title: task.title, minutes: task.minutes, setId: task.setId, color: task.color })
    setEditing(task)
  }
  const saveTask = () => {
    const title = form.title.trim()
    if (!title) {
      toast.warning('请输入任务名称')
      return
    }
    const now = new Date().toISOString()
    const m = clampMinutes(form.minutes)
    if (editing && editing !== 'new') {
      setTasks(prev => prev.map(t => (t.id === editing.id ? { ...t, title, minutes: m, setId: form.setId, color: form.color, updatedAt: now } : t)))
    } else {
      setTasks(prev => [{ id: uid(), title, minutes: m, setId: form.setId, color: form.color, completed: false, createdAt: now, updatedAt: now }, ...prev])
    }
    setEditing(null)
  }
  const addSet = () => {
    const name = newSet.trim()
    if (!name) return
    if (sets.some(x => x.name === name)) {
      toast.warning('这个清单已经存在')
      return
    }
    const set = { id: uid(), name, color: SWATCHES[sets.length % SWATCHES.length], createdAt: new Date().toISOString() }
    setSets(prev => [...prev, set])
    setActiveSet(set.id)
    setNewSet('')
    setSetDialog(false)
  }

  /* -------- stats (memoized on low-frequency records/range; never recomputed on 1s ticks) -------- */
  const stats = useMemo(() => usePomodoroStore.getState().getStats(), [records])
  const cumulative = useMemo(() => usePomodoroStore.getState().getCumulativeStats(), [records])
  const todayRecords = useMemo(() => usePomodoroStore.getState().getTodayRecords(), [records])
  const distribution = useMemo(() => usePomodoroStore.getState().getTaskDistribution(range).slice(0, 5), [records, range])
  const recentRecords = useMemo(
    () =>
      usePomodoroStore
        .getState()
        .getRecordsByRange(range)
        .slice()
        .sort((a, b) => (parseServerTime(b.completedAt)?.getTime() ?? 0) - (parseServerTime(a.completedAt)?.getTime() ?? 0))
        .slice(0, 12),
    [records, range],
  )
  const maxDay = useMemo(() => Math.max(1, ...stats.weeklyData.map(d => d.minutes)), [stats.weeklyData])
  const todayIso = localDay()
  const pendingDailyTasks = useMemo(
    () => (dailyTasks.data ?? []).filter(t => t.status !== 'completed'),
    [dailyTasks.data],
  )

  const uploadPhoto = async (file: File) => {
    if (!file.type.startsWith('image/')) {
      toast.warning('请选择图片文件')
      return
    }
    setUploading(true)
    try {
      const result = await uploadBackgroundImageStrict(file)
      usePomodoroStore.getState().setBackgroundImage(result.raw_url)
      toast.success('专注背景已更新')
    } catch (e) {
      toast.error(getApiErrorMessage(e, '背景图上传失败'))
    } finally {
      setUploading(false)
    }
  }

  return (
    <div className={s.page} data-flow={isRunning || undefined}>
      <section
        className={s.stage}
        data-photo={photo ? true : undefined}
        data-running={isRunning || undefined}
        data-break={isBreak || undefined}
        style={{ '--ring-color': ringColor } as CSSProperties}
        aria-label="专注计时"
      >
        {photo && <div className={s.stagePhoto} style={{ backgroundImage: `url("${photo}")` }} aria-hidden />}

        <div className={s.stageTopBar}>
          <div className={s.instrumentSwitch} role="group" aria-label={en ? 'Timer instrument' : '计时器样式'}>
            <button
              type="button"
              className={s.instrumentBtn}
              aria-pressed={instrument === 'dial'}
              onClick={() => setInstrument('dial')}
            >
              <Clock size={13} aria-hidden />
              <span>{en ? 'Inkstone Dial' : '墨砚日晷'}</span>
            </button>
            <button
              type="button"
              className={s.instrumentBtn}
              aria-pressed={instrument === 'hourglass'}
              onClick={() => setInstrument('hourglass')}
            >
              <Hourglass size={13} aria-hidden />
              <span>{en ? 'Hourglass' : '液态沙漏'}</span>
            </button>
          </div>

          <div className={s.stageTools}>
            <IconButton
              label={soundEnabled
                ? (en ? 'End chime on (click to mute)' : '结束提示音已开（点击静音）')
                : (en ? 'End chime off (click to enable)' : '结束提示音已关（点击开启）')}
              size="sm"
              aria-pressed={soundEnabled}
              onClick={() => usePomodoroStore.getState().setSoundEnabled(!soundEnabled)}
            >
              {soundEnabled ? <Volume2 /> : <VolumeX />}
            </IconButton>
            <input ref={fileRef} type="file" accept="image/*" hidden onChange={e => { const f = e.target.files?.[0]; if (f) void uploadPhoto(f); e.target.value = '' }} />
            <IconButton label={uploading ? '正在上传…' : '更换专注背景'} size="sm" disabled={uploading} onClick={() => fileRef.current?.click()}>
              <ImagePlus />
            </IconButton>
            {photo && (
              <IconButton label="恢复默认背景" size="sm" onClick={() => usePomodoroStore.getState().setBackgroundImage(null)}>
                <ImageMinus />
              </IconButton>
            )}
          </div>
        </div>

        {quote.data?.content && !isRunning && (
          <p className={s.quote}><MotivationQuoteContent quote={quote.data} /></p>
        )}

        <FocusTimerDisplay
          instrument={instrument}
          minutes={minutes}
          en={en}
          onDialMinutesChange={handleDialMinutesChange}
        />

        {active ? (
          <p className={s.task}>{isBreak ? '起来走走，喝口水' : currentTask}</p>
        ) : (
          <div className={s.setup}>
            {linkedTask.data && (
              <div className={s.contextChip}>
                <span>{en ? `Task: ${linkedTask.data.title}` : `关联任务：${linkedTask.data.title}`}</span>
              </div>
            )}
            {fromMapBadge && !linkedTask.data && (
              <div className={s.contextChip}>
                <Compass size={13} aria-hidden />
                <span>{en ? `From learning map: ${fromMapBadge}` : `来自学习地图：${fromMapBadge}`}</span>
                <button
                  type="button"
                  className={s.contextClear}
                  aria-label={en ? 'Clear map link' : '清除地图关联'}
                  onClick={() => {
                    setFromMapBadge(null)
                    navigate('/pomodoro', { replace: true })
                  }}
                >
                  <X size={12} />
                </button>
              </div>
            )}
            {linkedTaskId && linkedTask.isError && <Notice tone="warning">{en ? 'Could not load the linked task' : '无法读取关联任务'}</Notice>}
            <Input
              wrapperClassName={s.taskInput}
              size="lg"
              placeholder="写下这一轮要专注的一件小事"
              aria-label="这次专注做什么"
              value={taskName}
              onChange={e => setTaskName(e.target.value)}
              onKeyDown={e => e.key === 'Enter' && !customOpen && start()}
            />
            <div className={s.presets} role="group" aria-label={en ? 'Focus duration' : '专注时长'}>
              {FOCUS_PRESETS.map(m => (
                <Chip key={m} selected={minutes === m && !customOpen} onClick={() => {
                  setMinutes(m)
                  setCustomOpen(false)
                  setCustomError('')
                }}>
                  {m} {en ? 'min' : '分钟'}
                </Chip>
              ))}
              <Chip selected={customOpen || !FOCUS_PRESETS.includes(minutes)} onClick={() => {
                if (!customOpen) {
                  setCustomMinutes(String(minutes))
                  setCustomError('')
                }
                setCustomOpen(!customOpen)
              }}>
                {en ? 'Custom' : '自定义'}
              </Chip>
            </div>
            {customOpen && (
              <div className={s.customDuration}>
                <label htmlFor="focus-custom-minutes">{en ? 'Minutes' : '分钟数'}</label>
                <Input
                  id="focus-custom-minutes"
                  wrapperClassName={s.customMinutesInput}
                  type="number"
                  min={1}
                  max={MAX_FOCUS_MINUTES}
                  step={1}
                  value={customMinutes}
                  autoFocus
                  invalid={!!customError}
                  aria-describedby={customError ? 'focus-custom-error' : 'focus-custom-hint'}
                  onChange={e => {
                    setCustomMinutes(e.target.value)
                    setCustomError('')
                  }}
                  onKeyDown={e => {
                    if (e.key === 'Enter') applyCustomMinutes()
                    if (e.key === 'Escape') {
                      setCustomOpen(false)
                      setCustomError('')
                    }
                  }}
                />
                <Button size="sm" variant="secondary" onClick={applyCustomMinutes}>{en ? 'Apply' : '应用'}</Button>
                <p id="focus-custom-hint" className={s.customHint}>{en ? `1–${MAX_FOCUS_MINUTES} min` : `1～${MAX_FOCUS_MINUTES} 分钟`}</p>
                {customError && <p id="focus-custom-error" className={s.customError} role="alert">{customError}</p>}
              </div>
            )}
          </div>
        )}

        <FocusTimerControls
          en={en}
          startDisabled={customOpen || (!!linkedTaskId && (!linkedTask.data || linkedTask.data.status === 'completed'))}
          onStart={() => start()}
          onStartBreak={mins => {
            if (guard()) usePomodoroStore.getState().startBreakTimer(mins)
          }}
          onStop={stop}
        />

        {/* Today's Focus Seals */}
        <div className={s.sealsTray} aria-label={en ? "Today's focus seals" : '今日专注印记'}>
          <span className={s.sealsTitle}>
            {en ? "Today's seals" : '今日专注印记'}
          </span>
          {todayRecords.length === 0 ? (
            <div className={s.sealsEmpty}>
              <span className={s.sealSlot} aria-hidden />
              <span className={s.sealSlot} aria-hidden />
              <span className={s.sealSlot} aria-hidden />
              <span className={s.sealsHint}>
                {en ? 'Finish a focus round to stamp a seal here' : '完成一轮专注，在此落下一枚印记'}
              </span>
            </div>
          ) : (
            <div className={s.sealsList}>
              {todayRecords.slice(0, 6).map((r, idx) => (
                <button
                  key={r.id}
                  type="button"
                  className={s.seal}
                  data-tone={r.completed === false ? 'interrupted' : idx % 2 === 1 ? 'sage' : 'vermilion'}
                  disabled={active}
                  title={`${r.taskName} · ${Math.round(r.duration)} ${en ? 'min' : '分钟'}${r.completed === false ? (en ? ' (interrupted)' : '（未完成）') : ''}`}
                  onClick={() => {
                    setTaskName(r.taskName)
                    setMinutes(clampMinutes(r.plannedDuration ?? Math.ceil(r.duration)))
                  }}
                >
                  <span>{shortSealLabel(r.taskName)}</span>
                  <small>{Math.round(r.duration)}m</small>
                </button>
              ))}
              {todayRecords.length > 6 && (
                <span className={s.sealsMore}>+{todayRecords.length - 6}</span>
              )}
            </div>
          )}
        </div>

        {pendingCompletion && <FocusCompletionDialog key={pendingCompletion.id} record={pendingCompletion} />}
        {coachAttemptId && !active && (
          <Notice tone="ink" icon={<Lightbulb />} className={s.coachNote}>
            这一轮来自教练的建议{suggestedMinutes ? `，建议 ${suggestedMinutes} 分钟` : ''}。结束后结果会自动反馈给教练。
          </Notice>
        )}
      </section>

      <aside className={s.side}>
        {lastSyncError && <Notice tone="warning" title="专注记录同步失败" actions={
          <Button size="sm" loading={syncing} onClick={() => {
            setSyncing(true)
            const cur = usePomodoroStore.getState()
            void cur.syncPendingRecords().then(() => cur.refreshRecordsFromBackend()).finally(() => setSyncing(false))
          }}>重试同步</Button>
        }>{lastSyncError}。本机记录仍保留。</Notice>}
        <section className={s.panel} aria-labelledby="focus-tasks">
          <div className={s.panelHead}>
            <h2 id="focus-tasks" className={s.panelTitle}>
              专注清单
            </h2>
            <span className={s.panelEnd}>
              <IconButton label="新建清单" size="sm" onClick={() => setSetDialog(true)}>
                <FolderPlus />
              </IconButton>
              <IconButton label="新建任务" size="sm" onClick={() => openEditor('new')}>
                <Plus />
              </IconButton>
            </span>
          </div>
          {(dailyTasks.isError || pendingDailyTasks.length > 0) && (
            <div className={s.dailyBlock}>
              <h3 className={s.dailyTitle}>{en ? "Today's tasks" : '今天的任务'}</h3>
              {dailyTasks.isError && (
                <Button size="sm" variant="secondary" onClick={() => void dailyTasks.refetch()}>
                  {en ? 'Retry loading tasks' : '重试读取任务'}
                </Button>
              )}
              {pendingDailyTasks.length > 0 && (
                <div className={s.dailyList}>
                  {pendingDailyTasks.map(t => (
                    <button
                      key={t.id}
                      type="button"
                      className={s.dailyTaskBtn}
                      disabled={active}
                      onClick={() => start(t.title, minutes, t.id)}
                    >
                      {t.title}
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}
          <div className={s.sets}>
            <Chip selected={activeSet === 'all'} onClick={() => setActiveSet('all')}>
              全部
            </Chip>
            {sets.map(x => (
              <Chip key={x.id} selected={activeSet === x.id} onClick={() => setActiveSet(x.id)}>
                {x.name}
              </Chip>
            ))}
          </div>
          {visibleTasks.length === 0 ? (
            <p className={s.panelEmpty}>把常做的事存成清单，下次一键开始。比如「背 30 个单词 · 25 分钟」。</p>
          ) : (
            <ul className={s.tasks}>
              {visibleTasks.map(t => {
                const stt = statsByName.get(norm(t.title))
                return (
                  <li key={t.id} className={s.taskRow} data-done={t.completed || undefined}>
                    <span className={s.taskSwatch} style={{ '--swatch': t.color } as CSSProperties} aria-hidden />
                    <span className={s.taskRowBody}>
                      <span className={s.taskRowTitle}>{t.title}</span>
                      <span className={s.taskRowMeta}>
                        {t.minutes} 分钟{stt ? ` · 已专注 ${stt.count} 次 · ${Math.round(stt.minutes)} 分钟` : ''}
                      </span>
                    </span>
                    <span className={s.taskRowActions}>
                      <IconButton label={`开始：${t.title}`} size="sm" disabled={active} onClick={() => start(t.title, t.minutes)}>
                        <Play />
                      </IconButton>
                      <IconButton label="编辑" size="sm" onClick={() => openEditor(t)}>
                        <Pencil />
                      </IconButton>
                      <IconButton label="删除" size="sm" onClick={() => setDeleting(t)}>
                        <Trash2 />
                      </IconButton>
                    </span>
                  </li>
                )
              })}
            </ul>
          )}
        </section>

        <section className={s.panel} aria-labelledby="focus-stats">
          <div className={s.panelHead}>
            <h2 id="focus-stats" className={s.panelTitle}>
              专注记录
            </h2>
            <span className={s.panelEnd}>
              <Segmented
                size="sm"
                ariaLabel="统计范围"
                value={range}
                onChange={setRange}
                options={[
                  { value: 'day', label: '今天' },
                  { value: 'week', label: '本周' },
                  { value: 'all', label: '全部' },
                ]}
              />
            </span>
          </div>
          <div className={s.statsBody}>
            <button type="button" className={s.statsDetailLink} onClick={() => navigate('/pomodoro?view=stats')}>
              <BarChart3 size={15} aria-hidden />
              <span>{en ? 'Full day / week / month study summary' : '查看每日／每周／每月学习汇总'}</span>
              <ArrowUpRight size={15} aria-hidden />
            </button>
            <div className={s.statLine}>
              <span className={s.statCell}>
                <b>{stats.todayCount}</b>
                <span>今天 · 个</span>
              </span>
              <span className={s.statCell}>
                <b>{Math.round(stats.weekMinutes)}</b>
                <span>本周 · 分钟</span>
              </span>
              <span className={s.statCell}>
                <b>{cumulative.totalHours}</b>
                <span>累计 · 小时</span>
              </span>
            </div>
            <div className={s.bars} role="img" aria-label="本周每天专注分钟">
              {stats.weeklyData.map((d, i) => (
                <span key={d.date} className={s.barCol}>
                  <span
                    className={s.bar}
                    data-on={d.minutes > 0 || undefined}
                    data-today={d.date === todayIso || undefined}
                    title={`${d.date} · ${Math.round(d.minutes)} 分钟`}
                    style={{ height: `${Math.max(4, (d.minutes / maxDay) * 100)}%`, '--i': i } as CSSProperties}
                  />
                  <span className={s.barLabel}>{'日一二三四五六'[fromLocalDay(d.date).getDay()]}</span>
                </span>
              ))}
            </div>
            {recentRecords.length > 0 && (
              <div className={s.history}>
                <h3 className={s.historyTitle}>{en ? 'Recent sessions' : '最近专注'}</h3>
                <ul className={s.historyList}>
                  {recentRecords.map(r => (
                    <li key={r.id} className={s.historyRow}>
                      <div className={s.historyInfo}>
                        <strong title={r.taskName}>{r.taskName}</strong>
                        <span>{parseServerTime(r.completedAt)?.toLocaleString(en ? 'en-US' : 'zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' }) ?? r.date} · {r.duration} {en ? 'min' : '分钟'} · {r.completed === false ? (en ? 'Interrupted' : '未完成') : (en ? 'Session done' : '本轮完成')}</span>
                      </div>
                      <Button size="sm" variant="secondary" disabled={active} onClick={() => start(r.taskName, r.plannedDuration ?? Math.max(1, Math.ceil(r.duration)), r.taskId ?? undefined)}>
                        <RotateCcw size={14} /> {en ? 'Continue task' : '继续此任务'}
                      </Button>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {distribution.length > 0 && (
              <ul className={s.dist}>
                {distribution.map(d => (
                  <li key={d.taskName} className={s.distRow}>
                    <span className={s.distName}>{d.taskName}</span>
                    <span className={s.distVal}>
                      {Math.round(d.minutes)} 分钟 · {d.percentage}%
                    </span>
                    <span className={s.distTrack}>
                      <span className={s.distFill} style={{ width: `${d.percentage}%`, display: 'block' }} />
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </section>
      </aside>

      <Dialog
        open={stopOpen}
        onOpenChange={open => { if (!open) closeStopDialog() }}
        width={28}
        title="这一轮为什么停下？"
        description="如实选一个就好，它只用来理解你的专注节奏，不是在打分。"
        footer={
          <>
            <Button variant="ghost" onClick={closeStopDialog}>
              继续专注
            </Button>
            <Button variant="primary" onClick={confirmStop}>
              结束这一轮
            </Button>
          </>
        }
      >
        <RadioCards ariaLabel="停止原因" value={stopReason} onValueChange={setStopReason} options={STOP_REASONS} />
      </Dialog>

      <Dialog
        open={editing !== null}
        onOpenChange={v => !v && setEditing(null)}
        width={28}
        title={editing === 'new' ? '新建专注任务' : '编辑专注任务'}
        footer={
          <>
            <Button variant="ghost" onClick={() => setEditing(null)}>
              取消
            </Button>
            <Button variant="primary" onClick={saveTask}>
              保存
            </Button>
          </>
        }
      >
        <div className={s.dialogForm}>
          <Field label="任务名称" htmlFor="ft-title">
            <Input id="ft-title" value={form.title} placeholder="例如：英语单词、计算机网络" onChange={e => setForm({ ...form, title: e.target.value })} autoFocus />
          </Field>
          <div className={s.dialogFormRow}>
            <Field label="时长（分钟）" htmlFor="ft-min">
              <Input id="ft-min" type="number" min={1} max={MAX_FOCUS_MINUTES} value={form.minutes} onChange={e => setForm({ ...form, minutes: Number(e.target.value) })} />
            </Field>
            <Field label="清单">
              <Select ariaLabel="所属清单" value={form.setId} onValueChange={v => setForm({ ...form, setId: v })} options={sets.map(x => ({ value: x.id, label: x.name }))} />
            </Field>
          </div>
          <Field label="颜色">
            <div className={s.swatches} role="radiogroup" aria-label="颜色">
              {SWATCHES.map(c => (
                <button
                  key={c}
                  type="button"
                  role="radio"
                  aria-checked={form.color === c}
                  aria-label={`颜色 ${SWATCHES.indexOf(c) + 1}`}
                  className={s.swatch}
                  style={{ '--swatch': c } as CSSProperties}
                  onClick={() => setForm({ ...form, color: c })}
                />
              ))}
            </div>
          </Field>
        </div>
      </Dialog>

      <Dialog
        open={setDialog}
        onOpenChange={setSetDialog}
        width={24}
        title="新建清单"
        footer={
          <>
            <Button variant="ghost" onClick={() => setSetDialog(false)}>
              取消
            </Button>
            <Button variant="primary" onClick={addSet} disabled={!newSet.trim()}>
              创建
            </Button>
          </>
        }
      >
        <Field label="清单名称" htmlFor="ft-set">
          <Input id="ft-set" autoFocus value={newSet} placeholder="例如：期末复习、英语学习" onChange={e => setNewSet(e.target.value)} onKeyDown={e => e.key === 'Enter' && addSet()} />
        </Field>
      </Dialog>

      <Confirm
        open={!!deleting}
        onOpenChange={v => !v && setDeleting(null)}
        tone="danger"
        title="删除这个专注任务？"
        description={`「${deleting?.title ?? ''}」会从清单里移除，已有的专注记录不会删除。`}
        confirmLabel="删除"
        onConfirm={() => {
          if (deleting) setTasks(prev => prev.filter(t => t.id !== deleting.id))
        }}
      />
    </div>
  )
}

/**
 * Isolated countdown subscriber: only this leaf re-renders on every 1-second
 * `remainingTime` tick, leaving the setup form, task list and statistics panel
 * untouched during active focus.
 */
function FocusTimerDisplay({
  instrument,
  minutes,
  en,
  onDialMinutesChange,
}: {
  instrument: FocusInstrumentKind
  minutes: number
  en: boolean
  onDialMinutesChange: (next: number) => void
}) {
  const isRunning = usePomodoroStore(st => st.isRunning)
  const isPaused = usePomodoroStore(st => st.isPaused)
  const remainingTime = usePomodoroStore(st => st.remainingTime)
  const duration = usePomodoroStore(st => st.duration)
  const timerMode = usePomodoroStore(st => st.timerMode)
  const currentTask = usePomodoroStore(st => st.currentTask)

  const active = isRunning || isPaused
  const isBreak = timerMode === 'break'
  const total = Math.max(1, duration * 60)
  const progress = active ? 1 - remainingTime / total : 0
  const shown = active ? remainingTime : minutes * 60

  return (
    <FocusInstrument
      kind={instrument}
      shownSeconds={shown}
      minutes={minutes}
      progress={progress}
      active={active}
      isRunning={isRunning}
      isPaused={isPaused}
      isBreak={isBreak}
      taskTitle={isBreak ? (en ? 'Take a short walk' : '起来走走，喝口水') : currentTask}
      onDialMinutesChange={onDialMinutesChange}
    />
  )
}

function FocusTimerControls({
  en,
  startDisabled,
  onStart,
  onStartBreak,
  onStop,
}: {
  en: boolean
  startDisabled: boolean
  onStart: () => void
  onStartBreak: (breakDuration: number) => void
  onStop: () => void
}) {
  const isRunning = usePomodoroStore(st => st.isRunning)
  const isPaused = usePomodoroStore(st => st.isPaused)
  const timerMode = usePomodoroStore(st => st.timerMode)
  const breakDuration = usePomodoroStore(st => st.breakDuration)
  const needsOvertimeConfirm = usePomodoroStore(st => st.needsOvertimeConfirm)
  const currentTask = usePomodoroStore(st => st.currentTask)

  const active = isRunning || isPaused
  const isBreak = timerMode === 'break'

  return (
    <>
      {needsOvertimeConfirm && (
        <Notice
          tone="warning"
          className={s.coachNote}
          title={en ? 'This focus session ended a while ago' : '这轮专注已超时结束，未自动计入统计'}
          actions={
            <>
              <Button size="sm" variant="primary" onClick={() => usePomodoroStore.getState().resolveOvertime('completed')}>
                {en ? 'Mark completed' : '记为已完成'}
              </Button>
              <Button size="sm" variant="secondary" onClick={() => usePomodoroStore.getState().resolveOvertime('interrupted')}>
                {en ? 'Mark interrupted' : '记为已中断'}
              </Button>
              <Button size="sm" variant="ghost" onClick={() => usePomodoroStore.getState().resolveOvertime('discard')}>
                {en ? 'Discard' : '放弃本轮'}
              </Button>
            </>
          }
        >
          {en
            ? `“${currentTask || 'Focus'}” passed its scheduled end time while inactive. Confirm how to record it.`
            : `「${currentTask || '专注学习'}」在离开或休眠期间已超过预定结束时间，请确认如何记录，避免误计入今天统计。`}
        </Notice>
      )}

      <div className={s.controls}>
        {!active ? (
          <>
            <Button variant="primary" size="lg" icon={<Play />} className={s.big} disabled={startDisabled} onClick={onStart}>
              开始专注
            </Button>
            <Button variant="secondary" size="lg" icon={<Coffee />} onClick={() => onStartBreak(breakDuration)}>
              休息 {breakDuration} 分钟
            </Button>
          </>
        ) : needsOvertimeConfirm ? null : (
          <>
            {isRunning ? (
              <Button variant="secondary" size="lg" icon={<Pause />} className={s.big} onClick={() => usePomodoroStore.getState().pauseTimer()}>
                暂停
              </Button>
            ) : (
              <Button variant="primary" size="lg" icon={<Play />} className={s.big} onClick={() => usePomodoroStore.getState().resumeTimer()}>
                继续
              </Button>
            )}
            <Button variant="ghost" size="lg" icon={<Square />} onClick={onStop}>
              {isBreak ? '结束休息' : '结束'}
            </Button>
            {isPaused && !isBreak && (
              <Button variant="ghost" size="lg" icon={<RotateCcw />} onClick={() => usePomodoroStore.getState().resetTimer()}>
                放弃这一轮
              </Button>
            )}
          </>
        )}
      </div>
    </>
  )
}
