import { useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { Pause } from 'lucide-react'
import { Button, GlassCapsule, Notice, toast } from '../../ui'
import { qk } from '../../app/queryClient'
import type { OfflineGoalTaskItem } from '../../hooks/useOfflineGoalTasks'
import { adoptServerTask } from '../../sync/adoptServerTask'
import { syncEngine } from '../../sync/SyncEngine'
import { getLocale } from '../../i18n'
import {
  completeStudySession, getCurrentStudySession,
  heartbeatStudySession, startStudySession,
  type CurrentStudySession,
} from '../../services/studySessionApi'
import { ChapterQuizDialog } from '../learning/ChapterQuizDialog'
import { EvalDialog } from '../learning/EvalDialog'
import s from './materials.module.css'

function toEvalTask(task: NonNullable<CurrentStudySession['task']>): OfflineGoalTaskItem {
  return {
    _localId: `server-study-${task.id}`,
    _serverId: task.id,
    _syncStatus: 'synced',
    goal_id: null,
    _localGoalId: null,
    parent_task_id: null,
    chapter_id: task.chapter_id,
    chapter_title: task.chapter_title,
    title: task.title,
    description: null,
    task_type: 'learn',
    planned_date: null,
    status: 'in_progress',
    completed_at: null,
    created_at: null,
    updated_at: '',
  }
}

export function StudyBar({ taskId, materialId, chapterId }: {
  taskId: number; materialId: number; chapterId: number | null
}) {
  const en = getLocale() === 'en-US'
  const navigate = useNavigate()
  const qc = useQueryClient()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [paused, setPaused] = useState(false)
  const [evaluating, setEvaluating] = useState(false)
  const [quizOpen, setQuizOpen] = useState(false)
  const [evalTask, setEvalTask] = useState<OfflineGoalTaskItem | null>(null)
  const [evalSessionId, setEvalSessionId] = useState<number | undefined>()
  const [tick, setTick] = useState(0)
  const startedFor = useRef<number | null>(null)
  const current = useQuery({
    queryKey: qk.currentStudySession, queryFn: getCurrentStudySession,
    refetchOnWindowFocus: true, refetchInterval: 60_000,
  })

  const start = async () => {
    setBusy(true)
    setError('')
    try {
      const started = await startStudySession(taskId, 'new_learning', 'materials')
      if (!started) throw new Error(en ? 'Could not start this learning session' : '无法开始这个学习时段')
      if (started.task) {
        if (!await adoptServerTask(started.task)) void syncEngine.syncAll()
      }
      setPaused(false)
      await qc.invalidateQueries({ queryKey: qk.currentStudySession })
      void qc.invalidateQueries({ queryKey: qk.goals })
    } catch (err) {
      setError(err instanceof Error ? err.message : (en ? 'Could not start session' : '开始学习失败'))
    } finally {
      setBusy(false)
    }
  }

  useEffect(() => {
    if (startedFor.current === taskId) return
    startedFor.current = taskId
    void start()
    // React remount / task route change is an explicit new entry.
    return () => { startedFor.current = null }
  // taskId is the intentional start trigger; no auto restart on pause.
  }, [taskId])

  const session = current.data?.session
  const sameTask = session?.task_id === taskId
  const canAct = !!session && sameTask && !busy
  const task = current.data?.task
  const activeTask = useMemo(() => {
    return task && task.id === taskId ? toEvalTask(task) : null
  }, [task, taskId])
  useEffect(() => {
    const timer = window.setInterval(() => setTick(v => v + 1), 1_000)
    return () => window.clearInterval(timer)
  }, [])
  useEffect(() => {
    if (!canAct || !session?.id) return
    const ping = () => {
      if (document.visibilityState !== 'visible') return
      void heartbeatStudySession(session.id).catch(() => {
        void qc.invalidateQueries({ queryKey: qk.currentStudySession })
      })
    }
    const timer = window.setInterval(ping, 300_000)
    return () => window.clearInterval(timer)
  }, [canAct, session?.id, qc])

  // The timestamp comes from the server; changing the browser route does not
  // reset a session. 'tick' only refreshes the display.
  void tick
  const elapsed = canAct && session?.started_at
    ? Math.max(0, Math.floor((Date.now() - Date.parse(session.started_at)) / 1000))
    : 0
  const mm = String(Math.floor(elapsed / 60)).padStart(2, '0')
  const ss = String(elapsed % 60).padStart(2, '0')

  const pause = async () => {
    if (!session?.id || busy) return
    setBusy(true)
    try {
      const ended = await completeStudySession(session.id, { reason: 'paused' })
      if (!ended) throw new Error(en ? 'Could not pause' : '暂停学习失败')
      setPaused(true)
      await qc.invalidateQueries({ queryKey: qk.currentStudySession })
    } catch (err) {
      toast.error(err instanceof Error ? err.message : (en ? 'Pause failed' : '暂停失败'))
    } finally {
      setBusy(false)
    }
  }

  const quiz = () => {
    if (session?.chapter_id || chapterId) { setQuizOpen(true); return }
    toast.info(en ? 'No chapter is available. Continue in coach chat; this will not change review dates.' : '暂无可测章节，将在教练聊天中练习，不会改变复习排期。')
    const msg = en
      ? 'Give me three short active-recall questions about this chapter, one at a time. Explain each answer. Do not put them into scheduled reviews.'
      : '针对我正在学的这一章出 3 道主动回忆题，一次问一题，逐题点评。不要把这次练习加入正式复习队列。'
    const params = new URLSearchParams({
      ask: msg, material_id: String(materialId),
      ...(chapterId ? { context: `chapter ${chapterId}` } : {}),
    })
    navigate('/?' + params.toString())
  }

  const explain = () => {
    if (!canAct || !activeTask) return
    setEvalTask(activeTask)
    setEvalSessionId(session.id)
    setEvaluating(true) // opening this dialog NEVER ends the session
  }

  return (
    <>
      <section className={s.studyBar} aria-label={en ? 'Learning session' : '学习时段'}>
        <GlassCapsule className={s.studyCapsule}>
          <div className={s.studyBarInfo}>
            <span
              className={s.studyLiveDot}
              data-paused={paused || !canAct || undefined}
              aria-hidden
            />
            <span className={s.studyTaskTitle} title={task?.title ?? `#${taskId}`}>
              {task?.title ?? `#${taskId}`}
            </span>
            <strong className={s.studyTimer} aria-label={en ? 'Elapsed time' : '已学习时间'}>
              {mm}:{ss}
            </strong>
          </div>
          <span className={s.studyDivider} aria-hidden />
          <div className={s.studyBarActions}>
            {!canAct && paused ? (
              <Button
                size="sm"
                variant="primary"
                className={s.studyPrimaryPill}
                onClick={() => void start()}
                loading={busy}
              >
                {en ? 'Resume' : '继续学习'}
              </Button>
            ) : (
              <>
                <Button
                  size="sm"
                  variant="primary"
                  className={s.studyPrimaryPill}
                  disabled={!canAct}
                  loading={busy}
                  onClick={explain}
                >
                  {en ? 'Done — let me explain' : '学完了，讲给我听'}
                </Button>
                <button
                  type="button"
                  className={s.studyCapsuleAction}
                  data-capsule-item=""
                  onClick={quiz}
                  disabled={!canAct}
                >
                  {en ? 'Quiz me (3 questions)' : '出 3 道题考我'}
                </button>
                <button
                  type="button"
                  className={s.studyCapsuleAction}
                  data-capsule-item=""
                  disabled={!canAct}
                  onClick={() => void pause()}
                >
                  <Pause size={13} aria-hidden />
                  <span>{en ? 'Pause for now' : '先放一放'}</span>
                </button>
              </>
            )}
          </div>
        </GlassCapsule>
      </section>
      {error && (
        <div className={s.studyBarNotice}>
          <Notice tone="danger" title={en ? 'Session unavailable' : '学习时段不可用'}>
            {error}
            <Button size="sm" onClick={() => void start()}>{en ? 'Retry' : '重试'}</Button>
          </Notice>
        </div>
      )}
      {(session?.chapter_id || chapterId) && <ChapterQuizDialog open={quizOpen} onOpenChange={setQuizOpen} chapterId={(session?.chapter_id || chapterId)!} studySessionId={session?.id} />}
      <EvalDialog open={evaluating} onOpenChange={setEvaluating}
        task={evalTask} studySessionId={evalSessionId}
        onEvaluated={async () => {
          await qc.invalidateQueries({ queryKey: qk.currentStudySession })
          void qc.invalidateQueries({ queryKey: qk.dashboard })
        }}
        onSkip={async () => {
          if (!evalSessionId) return
          const result = await completeStudySession(evalSessionId, { reason: 'completed' })
          if (!result) throw new Error(en ? 'Completion failed' : '完成任务失败')
          if (result.task && !await adoptServerTask(result.task)) void syncEngine.syncAll()
          await qc.invalidateQueries({ queryKey: qk.currentStudySession })
          void qc.invalidateQueries({ queryKey: qk.dashboard })
        }}
      />
    </>
  )
}
