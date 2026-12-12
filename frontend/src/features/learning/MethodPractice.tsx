import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { getLocale, tr } from '../../i18n'
import { getDiscriminationPlan, getTaskPractice, type DiscriminationPlan } from '../../services/outcomeApi'
import { useAuthStore } from '../../stores/authStore'
import { Button } from '../../ui'
import { useQuestionDisplay } from './useQuestionDisplay'
import s from '../roadmap/goalOutcome.module.css'

function text(zh: string, en: string) {
  return getLocale() === 'en-US' ? en : zh
}

export function MethodPractice({ taskId, onClose }: { taskId: number; onClose: () => void }) {
  const owner = useAuthStore(state => state.user?.id)
  const [index, setIndex] = useState(0)
  const query = useQuery({ queryKey: ['method-practice', owner, taskId], queryFn: () => getDiscriminationPlan(taskId),
    retry: false, gcTime: 0, refetchOnWindowFocus: false })
  const data = query.data
  const example = data?.worked_examples[index]
  const prompt = data?.prompts[index]
  const display = useQuestionDisplay(taskId, example?.question_id, example?.revision, undefined, example?.evaluation_id)
  return <div className={s.retest}>
    <strong>{text('方法辨析练习 · 不计分', 'Choosing between methods · ungraded')}</strong>
    {query.isError ? <p role="alert">{text('暂时无法读取辨析练习。', 'Could not load practice.')}</p>
      : !data ? <p>{tr('正在读取练习…')}</p>
        : example ? <div ref={display.ref}><strong>{example.method_name}</strong><p>{example.worked_example}</p></div>
          : prompt ? <HiddenMethod key={prompt.revision} taskId={taskId} prompt={prompt} />
            : <p>{text('暂时没有可辨析的同类错选记录，先分别练习。', 'No suitable pair yet. Keep practicing the individual methods.')}</p>}
    <div className={s.actions}>
      {data && index + 1 < Math.max(data.prompts.length, data.worked_examples.length) &&
        <Button size="sm" onClick={() => setIndex(index + 1)}>{text('换下一个情境', 'Next example')}</Button>}
      <Button size="sm" onClick={onClose}>{text('返回作答记录', 'Return to result')}</Button>
    </div>
  </div>
}

function HiddenMethod({ taskId, prompt }: { taskId: number; prompt: DiscriminationPlan['prompts'][number] }) {
  const [reason, setReason] = useState('')
  const [reveal, setReveal] = useState(false)
  const owner = useAuthStore(state => state.user?.id)
  const en = getLocale() === 'en-US'
  const display = useQuestionDisplay(taskId, prompt.question_id, prompt.revision)
  const query = useQuery({ queryKey: ['method-explanation', owner, taskId, prompt.revision, prompt.evaluation_id],
    queryFn: () => getTaskPractice(taskId, 0, prompt.evaluation_id), enabled: reveal, gcTime: 0, retry: false })
  const explanation = query.data?.latest_attempt?.source_ref?.revision === prompt.revision ? query.data.feedback : null
  const feedback = useQuestionDisplay(taskId, explanation ? prompt.question_id : null, prompt.revision, undefined, prompt.evaluation_id)
  return <>
    <p ref={display.ref}>{prompt.prompt_text}</p>
    <label className={s.field}>{en ? 'Choose a method. Why does it fit, and when would you switch?' : prompt.task_instruction}
      <textarea value={reason} onChange={event => setReason(event.target.value)} rows={3} />
    </label>
    {!reveal ? <Button size="sm" disabled={!reason.trim()} onClick={() => setReveal(true)}>
      {text('对照原题解析', 'Compare with the explanation')}
    </Button> : explanation ? <p ref={feedback.ref}>{explanation}</p>
      : !query.isFetching && <p>{text('原题解析暂不可用。', 'Explanation unavailable.')}</p>}
  </>
}
