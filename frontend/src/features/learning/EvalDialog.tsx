import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useAuthStore } from '../../stores/authStore'
import { shortDate } from '../../lib/dates'
import { FeedbackComparison } from './FeedbackComparison'
import { clearEvaluationDraft, readEvaluationDraft, saveEvaluationDraft } from './evaluationDraft'
import { CircleCheck, CircleDashed, ClipboardCheck, Lightbulb } from 'lucide-react'
import { Button, Dialog, Field, Input, Notice, Textarea, toast } from '../../ui'
import type { OfflineGoalTaskItem } from '../../hooks/useOfflineGoalTasks'
import { getTaskEvaluations, type OutputEvalResult } from '../../services/learningApi'
import { getGoalTask } from '../../services/goalApi'
import { getInterviewQuestionForNode, type InterviewQuestion } from '../roadmap/interviewQuestionBank'
import { InterviewAssessmentFields } from './InterviewAssessmentFields'
import { InterviewRemediationPanel } from './InterviewRemediationPanel'
import { OutcomeRemediationActions } from './OutcomeRemediationActions'
import { TaskArtifacts } from './TaskArtifacts'
import {
  EMPTY_INTERVIEW_DRAFT, buildInterviewAssessmentInput, clearInterviewCheckDraft,
  isInterviewResult, readInterviewCheckDraft, saveInterviewCheckDraft,
  type InterviewCheckDraft,
} from './interviewAssessmentDraft'
import { submitEvaluationAttempt } from './evalAttempt'
import { EvaluationHistory, EvaluationGrounding } from './EvaluationHistory'
import { ChapterQuizDialog } from './ChapterQuizDialog'
import { tr, trf } from '../../i18n'
import { ConceptProgress } from '../../ui/ConceptProgress'
import { notifyTaskCompleted } from '../../services/dailyFeedbackApi'
import { adoptServerTask } from '../../sync/adoptServerTask'
import { syncEngine } from '../../sync/SyncEngine'
import { getApiErrorMessage } from '../../services/apiClient'
import s from '../goals/goals.module.css'

/* Shared F1/F2 evaluation dialog; completion remains server-authoritative. */
const DEFAULT_RUBRIC = '准确性、结构清晰、覆盖关键点、可复述性'
const PASS_SCORE = 80

export function EvalDialog({
  open,
  onOpenChange,
  task,
  onEvaluated,
  onSkip,
  studySessionId,
}: {
  open: boolean
  onOpenChange: (v: boolean) => void
  task: OfflineGoalTaskItem | null
  /** Called after grading; passed tells whether the task now counts as done. */
  onEvaluated: (result: OutputEvalResult, passed: boolean) => Promise<void> | void
  /** Mark done without an evaluation. */
  onSkip: () => Promise<void> | void
  studySessionId?: number
}) {
  const uid = useAuthStore(state => state.user?.id)
  const navigate = useNavigate()
  const request = useRef(0)
  const edited = useRef(false)
  const version = useRef(task?._serverVersion)
  const sessionId = useRef(studySessionId)
  const [draftWarning, setDraftWarning] = useState(false)
  const [output, setOutput] = useState('')
  const [rubric, setRubric] = useState(DEFAULT_RUBRIC)
  const [result, setResult] = useState<OutputEvalResult | null>(null)
  const [busy, setBusy] = useState(false)
  const [skipping, setSkipping] = useState(false)
  const [history, setHistory] = useState<OutputEvalResult | null>(null)
  const [historyFailed, setHistoryFailed] = useState(false)
  const [quizChapterId, setQuizChapterId] = useState<number | null>(null)
  const [interviewQuestion, setInterviewQuestion] = useState<InterviewQuestion | null>(null)
  const [evaluationMode, setEvaluationMode] = useState<'explanation' | 'interview'>('explanation')
  const [interviewDraft, setInterviewDraft] = useState<InterviewCheckDraft>(EMPTY_INTERVIEW_DRAFT)

  useEffect(() => {
    if (!open) return
    const identity = ++request.current
    const draft = task?._serverId ? readEvaluationDraft(task._serverId) : null
    const oralDraft = task?._serverId ? readInterviewCheckDraft(task._serverId) : null
    edited.current = !!draft || !!oralDraft
    version.current = task?._serverVersion
    sessionId.current = draft?.study_session_id ?? studySessionId
    setOutput(draft?.output_text ?? '')
    setRubric(draft?.rubric ?? DEFAULT_RUBRIC)
    setDraftWarning(false)
    setBusy(false)
    setResult(null)
    setHistory(null)
    setHistoryFailed(false)
    setQuizChapterId(null)
    setInterviewQuestion(null)
    setInterviewDraft(oralDraft ?? EMPTY_INTERVIEW_DRAFT)
    setEvaluationMode('explanation')
    let cancelled = false
    if (task?._serverId) {
      // Only server-confirmed roadmap tasks receive the AI application question bank.
      // A matching title alone must never authorize the wrong study track.
      void getGoalTask(task._serverId).then(item => {
        if (cancelled || identity !== request.current) return
        const question = item.planner_origin === 'roadmap' && item.roadmap_node_key
          ? getInterviewQuestionForNode(item.roadmap_node_key) : null
        setInterviewQuestion(question)
        if (question && (oralDraft || !draft)) setEvaluationMode('interview')
      }).catch(() => { /* Network failure leaves the original evaluation available. */ })
      void getTaskEvaluations(task._serverId).then(rows => {
        if (!cancelled && identity === request.current) {
          const latest = rows[0] ?? null
          setHistory(latest)
          version.current = latest?.task?.sync_version ?? version.current
          if (!edited.current && latest) {
            setResult(latest)
            setOutput(latest.output_text ?? '')
            setRubric(latest.rubric ?? DEFAULT_RUBRIC)
          }
        }
      }).catch(() => { if (!cancelled) setHistoryFailed(true) })
    }
    return () => { cancelled = true; request.current++ }
  }, [open, task?._localId, task?._serverId, uid])

  const retryHistory = async () => {
    if (!task?._serverId) return
    const identity = request.current
    try {
      const rows = await getTaskEvaluations(task._serverId)
      if (identity !== request.current) return
      const latest = rows[0] ?? null
      setHistory(latest)
      version.current = latest?.task?.sync_version ?? version.current
      setHistoryFailed(false)
      if (!edited.current && latest) {
        setResult(latest)
        setOutput(latest.output_text ?? '')
        setRubric(latest.rubric ?? DEFAULT_RUBRIC)
      }
    } catch {
      if (identity === request.current) setHistoryFailed(true)
    }
  }

  const updateDraft = (answer: string, criteria: string) => {
    edited.current = true
    setOutput(answer); setRubric(criteria)
    if (task?._serverId) setDraftWarning(!saveEvaluationDraft(task._serverId,
      {output_text: answer, rubric: criteria, study_session_id: sessionId.current}))
  }
  const updateInterviewDraft = (next: InterviewCheckDraft) => {
    edited.current = true
    setInterviewDraft(next)
    if (task?._serverId) setDraftWarning(!saveInterviewCheckDraft(task._serverId, next))
  }
  const revise = (answer = output) => {
    // A restored result may precede the currently active study session.
    if (result?.study_session_id === sessionId.current) sessionId.current = undefined
    setResult(null)
    updateDraft(answer, rubric)
  }

  const canEvaluate = task?._serverId != null
  const submit = async () => {
    if (!task?._serverId) return
    const oral = evaluationMode === 'interview' && !!interviewQuestion
    let assessment: ReturnType<typeof buildInterviewAssessmentInput> | null = null
    if (oral) {
      try { assessment = buildInterviewAssessmentInput(interviewQuestion, interviewDraft) }
      catch (error) { toast.warning(error instanceof Error ? error.message : '请先完成两轮独立回答'); return }
    } else if (!output.trim()) {
      toast.warning('先写下这次的学习产出')
      return
    }
    const identity = request.current
    setBusy(true)
    try {
      const r = await submitEvaluationAttempt({
        task_id: task._serverId,
        task_version: version.current ?? task._serverVersion,
        output_text: assessment?.output_text ?? output,
        rubric: assessment?.rubric ?? (rubric.trim() || DEFAULT_RUBRIC),
        mark_task_completed: !oral,
        study_session_id: sessionId.current,
      })
      if (identity !== request.current) return
      sessionId.current = undefined
      version.current = r.task?.sync_version ?? version.current
      if (oral) clearInterviewCheckDraft(task._serverId)
      else clearEvaluationDraft(task._serverId)
      if (r.task) {
        // The evaluation has ALREADY written the task and incremented its
        // version. Adopt it; never queue a second stale If-Match update.
        const adopted = await adoptServerTask(r.task)
        if (!adopted) void syncEngine.syncAll()
      } else {
        void syncEngine.syncAll()
      }
      setResult(r)
      setHistory(r)
      if (!oral && (r.passed ?? r.score >= PASS_SCORE)) notifyTaskCompleted()
      // Oral assessment has its own persisted feedback but never finishes the engineering task.
      await onEvaluated(r, !oral && (r.passed ?? r.score >= PASS_SCORE))
    } catch (error) {
      if (identity === request.current) toast.error(getApiErrorMessage(error, '评估失败，请稍后重试'))
    } finally {
      if (identity === request.current) setBusy(false)
    }
  }

  const skip = async () => {
    setSkipping(true)
    try {
      await onSkip()
      onOpenChange(false)
    } finally {
      setSkipping(false)
    }
  }

  const passed = result ? result.passed ?? result.score >= PASS_SCORE : false
  const resultIsInterview = isInterviewResult(result?.rubric)
  const interviewUsedHints = resultIsInterview && !!result?.output_text?.includes('本人声明使用过提示')
  const oralActive = evaluationMode === 'interview' && !!interviewQuestion
  const oralReady = interviewDraft.showFollowup && !!interviewDraft.primary.trim() && !!interviewDraft.followup.trim()

  return (
    <>
    <Dialog
      open={open && quizChapterId == null}
      onOpenChange={onOpenChange}
      title={result ? '评估结果' : oralActive ? '学习成果检测 · 面试问答' : '完成前，讲讲你学到了什么'}
      description={
        result ? undefined : oralActive
          ? '先独立回答知识题和变化场景追问，再查看错因反馈。口头达到 80 分也不自动完成工程验收。'
          : '用自己的话写下这次的产出：要点、推导、例子都可以。AI 会按标准打分，80 分以上记为完成。'
      }
      width={38}
      footerStart={
        !result && !oralActive && (
          <Button variant="ghost" size="sm" loading={skipping} onClick={() => void skip()}>
            跳过评估，直接完成
          </Button>
        )
      }
      footer={
        result ? (
          <div data-feedback="next" style={{ display: 'flex', flexWrap: 'wrap', gap: '0.5rem' }}>
            {task?.chapter_id != null && (
              <Button variant="secondary" onClick={() => setQuizChapterId(task.chapter_id)}>出 3 道题考我</Button>
            )}
            <Button variant="ghost" onClick={() => revise()}>
              {resultIsInterview ? tr('再答一次（练习）') : tr(passed ? '再讲一次，检验理解' : '改一改再评')}
            </Button>
            {result.next_step?.review_at && <Button variant="ghost" onClick={() => {
              onOpenChange(false); navigate('/review')
            }}>{tr('查看复习安排')}</Button>}
            <Button variant="primary" onClick={() => onOpenChange(false)}>
              {passed ? '好' : '先继续学'}
            </Button>
          </div>
        ) : (
          <>
            <Button variant="ghost" onClick={() => onOpenChange(false)}>
              取消
            </Button>
            <Button variant="primary" icon={<ClipboardCheck />} loading={busy} disabled={!canEvaluate || (oralActive && !oralReady)} onClick={() => void submit()}>
              {oralActive ? '提交检测' : '开始评估'}
            </Button>
          </>
        )
      }
    >
      {task && (
        <div className={s.evalTask}>
          <CircleDashed aria-hidden />
          <strong title={task.title}>{task.title}</strong>
        </div>
      )}
      {!canEvaluate && !result && (
        <Notice tone="warning" title="这个任务还没同步">
          同步完成后才能评估。也可以先跳过评估直接完成。
        </Notice>
      )}
      {!result && history && <EvaluationHistory latest={history} onRevise={(answer, previousRubric) => {
        if (history?.study_session_id === sessionId.current) sessionId.current = undefined
        updateDraft(answer, previousRubric ?? rubric)
      }} />}
      {!result && historyFailed && <Notice tone="warning" title={tr('暂时无法读取上次评估，请稍后重试')}
        actions={<Button onClick={() => void retryHistory()}>{tr('重试')}</Button>} />}
      {draftWarning && <p role="alert">{tr('浏览器未能保存草稿，请暂时不要关闭页面。')}</p>}
      {result ? (
        <div aria-live="polite">
          <div className={s.grade} data-feedback="result">
            <div className={s.score}>
              <strong>{result.score}</strong>
              <span>/ 100</span>
            </div>
            <p className={s.gradeText}>
              {resultIsInterview
                ? (interviewUsedHints ? '本次使用了提示，成绩只用于引导练习和找知识缺口；尚未通过无提示检测，任务仍进行中。'
                  : passed ? '本次口头回答达到参考阈值，但任务和工程能力尚未验收；还需独立实操、错误用例和隔日复测。'
                  : '本次回答暴露了知识缺口。先根据错因补学，再用不同场景无提示复测；任务仍进行中。')
                : (passed ? '讲清楚了。任务已记为完成，这次产出也会计入资料进度。' : `离 ${PASS_SCORE} 分还差一点。任务保持进行中，补上缺口再评一次。`) }
            </p>
            <span
              className={s.seal}
              style={{ ['--seal' as string]: passed ? 'var(--mx-success)' : 'var(--mx-warning)' }}
              aria-label={`结论：${result.verdict}`}
            >
              {result.verdict}
            </span>
          </div>
          <div data-feedback="change">
            <p role="status">{tr('本次反馈已保存，下次进入可以继续查看。')}</p>
            <FeedbackComparison value={result.comparison} />
            {result.next_step?.review_at && <p>{trf('下次复习：{0}', [shortDate(result.next_step.review_at)])}</p>}
            <EvaluationGrounding result={result} />
            {result.day_progress && <p>{trf('今天已完成 {0}/{1} 项任务', [result.day_progress.done, result.day_progress.total])}</p>}
            {result.progress_after
              ? <ConceptProgress before={result.progress_before} after={result.progress_after}
                title={result.chapter_title ?? undefined} playKey={result.attempt_id ?? `eval-${result.task_id}-${result.created_at}`} />
              : <p>{tr('章节掌握情况仍待更多练习与复习验证')}</p>}
            {result.concepts && result.concepts.length > 0 && <ul>
              {result.concepts.map(concept => <li key={concept.concept_id}>
                {concept.name} · {tr(({ covered: '讲清了', partial: '部分讲到', missing: '没讲到', wrong: '有错误' })[concept.verdict])}
              </li>)}
            </ul>}
          </div>
          <div className={s.feedback}>
            <FeedbackGroup kind="good" icon={<CircleCheck />} title="做得好的" items={result.strengths} />
            <FeedbackGroup kind="gap" icon={<CircleDashed />} title="还缺的" items={result.gaps} />
            <FeedbackGroup kind="next" icon={<Lightbulb />} title="下一步" items={result.next_actions} />
            {result.evaluation_id && task?._serverId === result.task_id &&
              <TaskArtifacts key={`${uid}:${result.evaluation_id}`} taskId={result.task_id} evaluationId={result.evaluation_id} />}
            {!passed && task?.goal_id && result.evaluation_id != null && result.next_actions?.length > 0 && (
              <OutcomeRemediationActions key={'outcome-' + result.evaluation_id}
                goalId={task.goal_id} evaluationId={result.evaluation_id}
                suggestions={result.next_actions} />
            )}
            {resultIsInterview && result.evaluation_id != null && (
              <InterviewRemediationPanel key={result.evaluation_id} evaluationId={result.evaluation_id}
                taskId={result.task_id} suggestions={result.next_actions} />
            )}
          </div>
        </div>
      ) : (
        <div className={s.form}>
          {interviewQuestion && (
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '.5rem' }} role="group" aria-label="学习成果检测方式">
              <Button size="sm" variant={oralActive ? 'primary' : 'secondary'} onClick={() => setEvaluationMode('interview')}>面试追问检测</Button>
              <Button size="sm" variant={!oralActive ? 'primary' : 'secondary'} onClick={() => setEvaluationMode('explanation')}>成果复述</Button>
            </div>
          )}
          {oralActive ? (
            <InterviewAssessmentFields question={interviewQuestion} draft={interviewDraft}
              onChange={updateInterviewDraft} disabled={!canEvaluate || busy}/>
          ) : <>
          <Field label="我的产出" htmlFor="eval-output">
            <Textarea
              id="eval-output"
              reading
              autoGrow
              rows={6}
              maxHeight={360}
              maxLength={5000}
              value={output}
              disabled={!canEvaluate}
              placeholder="例如：费曼复盘的关键是用初学者能懂的话讲一遍。讲不顺的地方，就是理解的缺口……"
              onChange={e => updateDraft(e.target.value, rubric)}
            />
          </Field>
          <Field label="评估标准" htmlFor="eval-rubric" hint="用逗号分隔几个维度">
            <Input id="eval-rubric" maxLength={1000} value={rubric} disabled={!canEvaluate} onChange={e => updateDraft(output, e.target.value)} />
          </Field>
          </>}
        </div>
      )}
    </Dialog>
    {quizChapterId != null && <ChapterQuizDialog
      open={open}
      onOpenChange={value => { if (!value) setQuizChapterId(null) }}
      chapterId={quizChapterId}
    />}
    </>
  )
}

function FeedbackGroup({ kind, icon, title, items }: { kind: 'good' | 'gap' | 'next'; icon: React.ReactNode; title: string; items: string[] }) {
  if (!items?.length) return null
  return (
    <section className={s.feedbackGroup} data-kind={kind}>
      <h3>
        {icon}
        {title}
      </h3>
      <ul>
        {items.map((it, i) => (
          <li key={i}>{it}</li>
        ))}
      </ul>
    </section>
  )
}
