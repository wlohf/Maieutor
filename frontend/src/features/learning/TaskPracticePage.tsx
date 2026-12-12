import { useRef, useState } from 'react'
import { Link, Navigate, useParams, useSearchParams } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { usePageChrome } from '../../app/shell/shellStore'
import { getLocale, tr } from '../../i18n'
import { getApiErrorMessage } from '../../services/apiClient'
import { createBoundedRemediation, getTaskPractice, submitPractice, type TaskPractice } from '../../services/outcomeApi'
import { useAuthStore } from '../../stores/authStore'
import { Button } from '../../ui'
import { DirectRetest, RetestItem } from '../roadmap/GoalOutcomePanel'
import { PracticeBankImport } from './PracticeBankImport'
import { PracticeAnswer } from './PracticeAnswer'
import { useQuestionDisplay } from './useQuestionDisplay'
import { TaskArtifacts } from './TaskArtifacts'
import { MethodPractice } from './MethodPractice'
import s from '../roadmap/goalOutcome.module.css'

export function TaskPracticePage() {
  usePageChrome({ title: '学习练习' })
  const owner = useAuthStore(state => state.user?.id)
  const { taskId } = useParams()
  const [params] = useSearchParams()
  if (params.has('retest_id')) return <DirectRetest key={`${owner}:${taskId}?${params}`} taskId={taskId} params={params} />
  const id = Number(taskId)
  if (!Number.isSafeInteger(id) || id < 1) return <p role="alert">{tr('练习任务不存在。')}</p>
  return <TaskPracticeForm key={`${owner}:${id}`} taskId={id} />
}

function TaskPracticeForm({ taskId }: { taskId: number }) {
  const owner = useAuthStore(state => state.user?.id)
  const qc = useQueryClient()
  const [params, setParams] = useSearchParams()
  const evaluation = Number(params.get('evaluation')) || undefined
  const [afterId, setAfterId] = useState(0)
  const key = ['task-practice', owner, taskId, afterId, evaluation]
  const query = useQuery({ queryKey: key, queryFn: () => getTaskPractice(taskId, afterId, evaluation), retry: false, staleTime: 0 })
  const [chosen, setChosen] = useState<number | null>(null)
  const [discriminate, setDiscriminate] = useState(false)
  const [answer, setAnswer] = useState('')
  const [withoutHints, setWithoutHints] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const inFlight = useRef(false)
  const request = useRef({ identity: '', id: '' })
  const data = query.data
  const saved = data?.latest_attempt
  const receipt = chosen == null ? saved : null
  const question = data?.questions.find(q => q.question_id === chosen)
    ?? data?.questions.find(q => q.has_answer_key) ?? data?.questions[0]
  const display = useQuestionDisplay(taskId, receipt ? null : question?.question_id, question?.revision)
  const feedback = useQuestionDisplay(taskId, !discriminate && data?.feedback ? receipt?.source_ref?.question_id : null,
    receipt?.source_ref?.revision, undefined, receipt?.evaluation_id)
  if (!data) return <div className={s.practice}>
    {query.isError ? <div role="alert">{getApiErrorMessage(query.error, '练习暂时无法读取。')}
      <Button onClick={() => void query.refetch()}>{tr('重试')}</Button></div>
      : <p role="status">{tr('正在读取练习…')}</p>}
  </div>

  if (data.remediation_parent_id) return <Navigate replace to={'/practice/' + data.remediation_parent_id} />
  if (discriminate) return <div className={s.practice}>
    <MethodPractice taskId={taskId} onClose={() => setDiscriminate(false)} />
  </div>
  const retest = data.retest
  const settings = '/roadmap?view=goal:' + data.goal_id
  const material = data.material_id ? '/materials?id=' + data.material_id : '/materials?upload=1'

  async function run(action: () => Promise<void>) {
    if (inFlight.current) return
    inFlight.current = true
    setBusy(true)
    setError('')
    try {
      await qc.cancelQueries({ queryKey: key, exact: true })
      await action()
      const refreshed = await query.refetch()
      if (refreshed.error) setError(tr('已提交，暂时无法更新显示。请刷新查看记录。'))
    } catch (cause) {
      setError(getApiErrorMessage(cause, '操作未确认，请重试。'))
    } finally {
      inFlight.current = false
      setBusy(false)
    }
  }

  function submit() {
    if (!question || !answer.trim()) return
    const identity = JSON.stringify([question.question_id, question.revision, answer.trim(), withoutHints])
    if (request.current.identity !== identity) request.current = { identity, id: crypto.randomUUID() }
    void run(async () => {
      const attempt = await submitPractice(taskId, question, answer.trim(), withoutHints, request.current.id, await display.displayId())
      qc.setQueryData<TaskPractice>(key, prev => prev && ({ ...prev, latest_attempt: attempt, feedback: null, retest: null }))
      setChosen(null)
      setAnswer('')
    })
  }

  function another(id: number) {
    if (evaluation) setParams({}, { replace: true })
    request.current = { identity: '', id: '' }
    setChosen(id)
    setAnswer('')
    setWithoutHints(false)
    setError('')
  }
  const lastIndex = data.questions.findIndex(q => q.question_id === saved?.source_ref?.question_id)
  const next = [...data.questions.slice(lastIndex + 1), ...data.questions.slice(0, Math.max(0, lastIndex))]
    .find(q => q.question_id !== retest?.question_id)

  return <div className={s.practice}><section className={s.panel} aria-label={tr('任务练习')}>
    <header className={s.head}><h2>{data.task_title}</h2></header>
    {receipt ? <>
      <div className={s.receipt} role="status">
        <strong>{tr(receipt.score == null ? '原答已保存，待独立核验' : receipt.passed ? '本题独立答对' : '这次答案与题库依据不符')}</strong>
        <p>{receipt.source_ref?.question_text}</p>
        <p>{tr('你的首次作答')} · {receipt.output_text}</p>
        {data.feedback && <p ref={feedback.ref}>{data.feedback}</p>}
      </div>
      {receipt.passed === false && !retest && receipt.next_actions.length > 0 && <>
        <p>{tr(receipt.next_actions[0])}</p>
        <div><Button variant="primary" loading={busy} onClick={() => void run(async () => {
          await createBoundedRemediation(receipt.evaluation_id, receipt.next_actions.slice(0, 1))
        })}>{tr('安排一项补学')}</Button></div>
      </>}
      {retest && <RetestItem key={retest.id} value={retest} onChange={async () => {
        const updated = await query.refetch()
        if (updated.error) throw updated.error
      }} />}
      {retest?.status === 'failed' && receipt.source_ref && <div><Button
        onClick={() => another(receipt.source_ref!.question_id)}>{tr('再练原题')}</Button></div>}
      {next && (receipt.passed !== false || retest?.status === 'passed') && <div><Button
        onClick={() => another(next.question_id)}>{tr('练下一题')}</Button></div>}
      {receipt.source_ref?.question_type === 'fill_blank' && receipt.score != null && !retest?.readiness?.ready &&
        <div><Button size="sm" onClick={() => setDiscriminate(true)}>
          {getLocale() === 'en-US' ? 'Practice choosing between methods' : tr('练习辨析易混方法')}
        </Button></div>}
    </> : question ? <>
      <h3 ref={display.ref}>{question.question_text}</h3>
      <PracticeAnswer key={question.question_id} label="你的答案" options={question.options}
        value={answer} onChange={setAnswer} disabled={busy} />
      <label className={s.checkbox}><input type="checkbox" checked={withoutHints} disabled={busy}
        onChange={e => setWithoutHints(e.target.checked)} />{tr('本次没有使用提示、答案或 AI 协助')}</label>
      <div><Button variant="primary" loading={busy} disabled={!answer.trim()} onClick={submit}>{tr('提交本次作答')}</Button></div>
    </> : <p>{tr('这项任务还没有练习题，可以从自己的题库开始。')}</p>}
    {error && <div className={s.actions} role="alert"><span>{error}</span>
      <Button size="sm" onClick={async () => { if (!(await query.refetch()).error) setError('') }}>{tr('刷新记录')}</Button></div>}
    {(afterId > 0 || data.next_after_id != null) && <div className={s.actions}>
      {afterId > 0 && <Button size="sm" onClick={() => { setAfterId(0); another(0) }}>{tr('回到题库开头')}</Button>}
      {data.next_after_id != null && <Button size="sm" onClick={() => {
        setAfterId(data.next_after_id!); another(0)
      }}>{tr('下一批题目')}</Button>}
    </div>}
    <TaskArtifacts key={`${owner}:${taskId}`} taskId={taskId} evaluationId={receipt?.evaluation_id} />
    <PracticeBankImport taskId={taskId} empty={!data.questions.length} onImported={async firstId => {
      const updated = await query.refetch()
      if (updated.error) throw updated.error
      if (!updated.data?.questions.some(q => q.question_id === firstId)) setAfterId(firstId - 1)
      another(firstId)
    }} />
    <nav aria-label={tr('练习相关入口')} className={s.actions}>
      <Link to={material}>{tr('查看题源资料')}</Link><Link to={settings}>{tr('目标验收设置')}</Link>
      <Link to={'/goals?goal=' + data.goal_id}>{tr('返回学习目标')}</Link>
    </nav>
  </section></div>
}
