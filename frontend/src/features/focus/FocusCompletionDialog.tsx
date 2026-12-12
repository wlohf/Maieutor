import { useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Button, Dialog, Notice, toast } from '../../ui'
import { notifyTaskCompleted } from '../../services/dailyFeedbackApi'
import { getLocale } from '../../i18n'
import { qk } from '../../app/queryClient'
import { getGoalTask, updateGoalTask, type GoalTaskItem } from '../../services/goalApi'
import { completeStudySession } from '../../services/studySessionApi'
import { adoptServerTask } from '../../sync/adoptServerTask'
import { syncEngine } from '../../sync/SyncEngine'
import type { OfflineGoalTaskItem } from '../../hooks/useOfflineGoalTasks'
import type { ServerEntity } from '../../sync/syncProtocol'
import { usePomodoroStore, type PomodoroRecord } from '../../stores/pomodoroStore'
import { EvalDialog } from '../learning/EvalDialog'
import { prepareFocusSound } from './focusFeedback'

export type FocusClosureState = 'output_produced' | 'read_only' | 'fatigued'

export interface FocusCompletionDialogProps {
  record: PomodoroRecord
  closureState?: FocusClosureState
  hasOutput?: boolean
  readOnly?: boolean
  fatigued?: boolean
  hasUnsubmittedInput?: boolean
}

const EXPLICIT_FATIGUE_PATTERN = /(疲惫|太累|没精力|撑不住|fatigued|exhausted|too tired)/i

/** Determine focus closure mode without ever treating typing speed, silence, or wrong answers as fatigue. */
export function resolveFocusClosureState(input: FocusCompletionDialogProps): FocusClosureState {
  if (input.closureState) return input.closureState
  if (input.fatigued || input.record.stopReason === 'distracted' || EXPLICIT_FATIGUE_PATTERN.test(input.record.note ?? '')) {
    return 'fatigued'
  }
  if (input.hasOutput) return 'output_produced'
  return 'read_only'
}

function isEditableFocused(): boolean {
  if (typeof document === 'undefined') return false
  const el = document.activeElement
  if (!el || !(el instanceof HTMLElement)) return false
  if (el instanceof HTMLTextAreaElement) return true
  if (el instanceof HTMLInputElement) {
    const t = (el.type || 'text').toLowerCase()
    return !['button', 'submit', 'reset', 'checkbox', 'radio', 'hidden'].includes(t)
  }
  return el.isContentEditable
}

function activeEditableHasDraft(): boolean {
  if (typeof document === 'undefined') return false
  const el = document.activeElement
  if (!el || !(el instanceof HTMLElement)) return false
  if (el instanceof HTMLTextAreaElement || el instanceof HTMLInputElement) {
    return el.value.trim().length > 0
  }
  if (el.isContentEditable) {
    return (el.textContent ?? '').trim().length > 0
  }
  return false
}

function evaluationTask(task: GoalTaskItem): OfflineGoalTaskItem {
  return {
    _localId: `focus-task-${task.id}`, _serverId: task.id, _serverVersion: task.sync_version ?? undefined, _syncStatus: 'synced',
    _localGoalId: null, goal_id: task.goal_id, parent_task_id: task.parent_task_id ?? null,
    chapter_id: task.chapter_id ?? null, chapter_title: task.chapter_title ?? null,
    title: task.title, description: task.description ?? null, task_type: task.task_type ?? null,
    planned_date: task.planned_date ?? null, status: task.status,
    completed_at: task.completed_at ?? null, created_at: null, updated_at: '',
  }
}

export function FocusCompletionDialog(props: FocusCompletionDialogProps) {
  const { record, hasUnsubmittedInput } = props
  const en = getLocale() === 'en-US'
  const qc = useQueryClient()
  const st = usePomodoroStore()
  const [evaluating, setEvaluating] = useState(false)
  const [evaluated, setEvaluated] = useState(false)
  const [recallSkipped, setRecallSkipped] = useState(false)
  const [busy, setBusy] = useState(false)
  const settledRef = useRef(false)
  const preserveInputFocus = Boolean(hasUnsubmittedInput || isEditableFocused())
  const hasDraft = Boolean(hasUnsubmittedInput || activeEditableHasDraft())
  const closureState = resolveFocusClosureState(props)
  const task = useQuery({ queryKey: ['focus', 'task', record.taskId], queryFn: () => getGoalTask(record.taskId!), enabled: !!record.taskId })
  const learning = !!task.data && ['learn', 'practice', 'summarize'].includes(task.data.task_type ?? '')
  const stats = st.getStats()
  const refresh = async () => {
    await Promise.all([
      qc.invalidateQueries({ queryKey: qk.currentStudySession }),
      qc.invalidateQueries({ queryKey: qk.goals }),
      qc.invalidateQueries({ queryKey: ['focus', 'task'] }),
      qc.invalidateQueries({ queryKey: ['today'] }),
    ])
  }
  const markDone = async () => {
    if (!record.taskId || busy || settledRef.current) return
    settledRef.current = true
    setBusy(true)
    try {
      const result = record.studySessionId
        ? await completeStudySession(record.studySessionId, { reason: 'completed', mark_task_completed: true })
        : null
      if (record.studySessionId && !result) throw new Error(en ? 'Could not finish this learning session. Please retry.' : '暂时无法结束这段学习，请重试。')
      let serverTask = result?.task
      // A switched/expired session is immutable. The explicit task action can
      // still finish its original task without touching the new active session.
      if (!serverTask || serverTask.status !== 'completed') {
        serverTask = await updateGoalTask(record.taskId, { status: 'completed' }) as ServerEntity | null ?? undefined
      }
      if (!serverTask) throw new Error(en ? 'Could not mark the task done' : '任务完成失败')
      if (!await adoptServerTask(serverTask)) void syncEngine.syncAll()
      await refresh()
      if (result?.task?.status === 'completed') notifyTaskCompleted()
      st.dismissCompletion()
      toast.success(en ? 'Task completed' : '任务已完成')
    } catch (error) {
      settledRef.current = false
      toast.error(error instanceof Error ? error.message : (en ? 'Please retry' : '请重试'))
      throw error
    } finally { setBusy(false) }
  }
  const keepFocusing = () => {
    st.dismissCompletion()
    if (st.isRunning || st.isPaused) return
    prepareFocusSound()
    // Respect user-set duration; never auto-start next round without explicit click.
    const nextMinutes = record.plannedDuration ?? record.duration ?? st.focusDuration ?? 25
    st.startTimer(record.taskName, nextMinutes, task.data?.status === 'completed' ? undefined : record.taskId)
  }
  const showExplainButton = closureState === 'read_only' && learning && task.data?.status !== 'completed'
  const showOptionalReadOnlyRecall = (
    closureState === 'read_only'
    && Boolean(props.readOnly || props.closureState === 'read_only')
    && !learning
    && !recallSkipped
  )
  return <>
    <Dialog open={!evaluating} onOpenChange={open => { if (!open && !busy) st.dismissCompletion() }}
      onOpenAutoFocus={e => { if (preserveInputFocus) e.preventDefault() }}
      title={en ? `${record.duration}-minute focus done` : `完成 ${record.duration} 分钟专注`} description={record.taskName} width={36}>
      <p data-feedback="result" data-closure-state={closureState}>{en ? `Focused for ${record.duration} min` : `这次专注了 ${record.duration} 分钟`}</p>
      <p data-feedback="change">{en ? `#${stats.todayCount} today · ${stats.todayMinutes} min total` : `今天第 ${stats.todayCount} 个 · 今天共 ${stats.todayMinutes} 分钟`}</p>
      {hasDraft && (
        <Notice tone="ink">
          <span data-draft-preserved="true">
            {en ? 'Your unsubmitted draft is preserved and will not be auto-submitted.' : '检测到仍有未提交草稿，已为你保留，不会自动提交。'}
          </span>
        </Notice>
      )}
      {closureState === 'output_produced' && (
        <Notice tone="success">
          <span data-closure-note="output_produced">
            {en ? 'Existing output from this session has been reused—no need to summarize again.' : '本段已有有效输出，已直接复用，无需重复总结。'}
          </span>
        </Notice>
      )}
      {closureState === 'fatigued' && (
        <Notice tone="ink">
          <span data-closure-note="fatigued">
            {en ? 'Checkpoint saved—no recall needed. Take a calm rest.' : '已保存当前学习断点，不必勉强复述，先安心休息。'}
          </span>
        </Notice>
      )}
      {showOptionalReadOnlyRecall && (
        <Notice
          tone="evidence"
          actions={<Button size="sm" variant="ghost" onClick={() => setRecallSkipped(true)}>{en ? 'Skip' : '跳过'}</Button>}
        >
          <span data-recall-prompt="optional">
            {en ? 'Optional 1-sentence recall: what is the one key takeaway from what you just read?' : '可选一句回忆：刚才阅读的内容里，最核心的一个要点是什么？'}
          </span>
        </Notice>
      )}
      {record.taskId && task.isError && <Notice tone="warning">{en ? 'Could not load the linked task. You can retry.' : '关联任务暂时无法读取，可重试。'} <Button onClick={() => void task.refetch()}>{en ? 'Retry' : '重试'}</Button></Notice>}
      <div data-feedback="next" style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
        {showExplainButton && <Button variant="primary" onClick={() => setEvaluating(true)}>{en ? 'Explain what you learned' : '讲讲学到了什么'}</Button>}
        {closureState !== 'fatigued' && record.taskId && task.data?.status !== 'completed' && <Button loading={busy} disabled={!task.data} onClick={() => void markDone().catch(() => undefined)}>{en ? 'Mark task done' : '标记任务完成'}</Button>}
        <Button variant={(!record.taskId || closureState === 'fatigued') ? 'primary' : 'secondary'} disabled={st.isRunning || st.isPaused} onClick={() => { st.dismissCompletion(); st.startBreakTimer(5) }}>{en ? 'Take a 5-minute break' : '休息 5 分钟'}</Button>
        {closureState === 'fatigued' ? (
          <Button variant="secondary" onClick={() => st.dismissCompletion()}>{en ? 'Save checkpoint & close' : '保存断点收尾'}</Button>
        ) : (
          <Button variant="secondary" disabled={st.isRunning || st.isPaused} onClick={keepFocusing}>{en ? 'Keep focusing' : '继续专注'}</Button>
        )}
      </div>
    </Dialog>
    <EvalDialog open={evaluating} onOpenChange={open => {
      setEvaluating(open)
      if (!open && evaluated) st.dismissCompletion()
    }} task={task.data ? evaluationTask(task.data) : null} studySessionId={record.studySessionId ?? undefined}
      onEvaluated={async () => { setEvaluated(true); await refresh() }} onSkip={markDone} />
  </>
}
