import { useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Badge, Button, Empty, Input, Notice, Skeleton, Switch, toast } from '../../ui'
import { getApiErrorMessage } from '../../services/apiClient'
import { captureApiSession } from '../../services/sessionScope'
import {
  getUnderstanding, setUnderstandingPreferences, refreshUnderstanding, analyzeUnderstanding,
  reviewUnderstanding, getUnderstandingEvidence, getUnderstandingHistory, searchUnderstandingMemory,
  rebuildUnderstandingGraph, excludeUnderstandingEvidence, retryUnderstandingJob,
  reextractUnderstandingEvidence, cleanupUnderstandingGraph,
  type Hypothesis, type Experience, type MemoryRecall, type Usage,
} from '../../services/understandingApi'
import s from './understanding.module.css'

const STATUS: Record<string, string> = { candidate: '待验证猜测', observing: '后续观察中', contested: '出现反例', needs_review: '待复查', withdrawn: '已撤回', superseded: '已替代' }
const REVISION_REASON: Record<string, string> = { model_proposal: '提出待验证观察', evidence_reassessment: '新依据触发重评', user_correct: '你补充了纠正', user_ignore: '你暂停了观察', user_restore: '你恢复了观察', user_withdraw: '你撤回了判断', source_changed_or_deleted: '依据已变化或删除', replaced_by_new_proposal: '由新观察替代' }
const JOB_STATUS: Record<string, string> = { pending: '等待处理', running: '处理中', succeeded: '已完成', completed: '已完成', failed: '失败', cancelled: '已取消' }
const JOB_ERRORS: Record<string, string> = {
  understanding_ai_configuration_required: '请在 AI 设置中配置 Coach 提供商和密钥，再重试',
  understanding_daily_budget_exhausted: '今日预算已用完，将在下一个 UTC 日继续',
  understanding_call_exceeds_daily_budget: '单次请求超过每日预算，请减少输入或调整预算',
  source_changed_during_run: '依据已变化，旧结果已丢弃',
  source_changed_before_reextraction: '依据已变化，请重新查看原始记录后发起抽取',
}
const RECALL_REASONS: Record<string, string> = {
  graphiti_episodes_disabled: '经历增强未开启，使用原始记录回看',
  graphiti_unavailable: '图服务暂不可用，已回退到原始记录',
  graphiti_no_matching_edges: '图中没有匹配内容，使用原始记录回看',
  episode_projection_pending: '经历尚未完成抽取，使用原始记录回看',
  graph_sources_changed: '图对应的依据已变化，使用当前仍有效的记录',
  preferences_changed_during_retrieval: '设置已变化，本次使用原始记录',
}
const usageText = (u: Usage) => `模型调用 ${u.model_calls} 次；${u.actual_tokens == null ? `已报告 ${u.reported_tokens} Token，另有 ${u.usage_missing_calls} 次用量未知` : `${u.actual_tokens} Token`}`
const experienceText = (e: Experience) => e.text || e.note || e.suggestion || '行动记录'
type Revision = { version: number; reason: string; snapshot: { redacted?: boolean; statement?: string; status?: string; assessment?: Hypothesis['assessment']; details?: Hypothesis['details'] } }
type Detail = { kind: 'evidence'; value: Experience } | { kind: 'recall'; value: MemoryRecall } | { kind: 'history'; value: Revision[] }

export function UnderstandingSection() {
  const scopeId = captureApiSession().userId
  const overview = useQuery({
    queryKey: ['understanding', scopeId], queryFn: getUnderstanding,
    refetchInterval: query => query.state.data?.jobs.some(j => ['pending', 'running'].includes(j.status)) ? 4000 : false,
  })
  const data = overview.data
  const [busy, setBusy] = useState(false)
  const lock = useRef(false)
  const [corrections, setCorrections] = useState<Record<string, string>>({})
  const [detail, setDetail] = useState<Detail | null>(null)
  const [query, setQuery] = useState('上次卡在哪里，试过什么，现在有什么变化')
  const pending = data?.jobs.some(j => ['pending', 'running'].includes(j.status))
  const run = async (work: () => Promise<unknown>, reload = true) => {
    if (lock.current) return
    lock.current = true
    setBusy(true)
    const scope = captureApiSession()
    try {
      await work()
      scope.assertActive()
      if (reload) await overview.refetch()
    } catch (e) {
      if (!scope.signal.aborted) toast.error(getApiErrorMessage(e, '操作失败，请重试'))
    } finally { lock.current = false; if (!scope.signal.aborted) setBusy(false) }
  }
  const show = (load: () => Promise<Detail>) => run(async () => {
    const scope = captureApiSession()
    const result = await load()
    scope.assertActive()
    setDetail(result)
  }, false)
  const showEvidence = (id: string) => void show(async () => ({ kind: 'evidence', value: await getUnderstandingEvidence(id) as Experience }))
  const review = (h: Hypothesis, action: string) => void run(() => reviewUnderstanding(h, action, corrections[h.id]?.trim() || null))
  const recall = () => { if (query.trim()) void show(async () => ({ kind: 'recall', value: await searchUnderstandingMemory(query.trim()) })) }
  return (
    <section id="report-understanding" className={s.section} aria-labelledby="understanding-title" tabIndex={-1}>
      <div className={s.heading}>
        <div>
          <h2 id="understanding-title">阶段性理解与连续记忆</h2>
          <p>查看并纠正教练对你的阶段性观察。</p>
        </div>
        {data && (
          <div className={s.actions}>
            <span className={s.meta}>可用经历 {data.evidence_count}</span>
            <Button size="sm" variant="secondary" disabled={busy} onClick={() => void run(refreshUnderstanding)}>更新依据并重评</Button>
            <Button size="sm" variant="soft" disabled={!data.preferences.analysis_enabled || busy || pending} onClick={() => void run(analyzeUnderstanding)}>提出新观察（使用 AI）</Button>
          </div>
        )}
      </div>
      {overview.isLoading ? <Skeleton height={160} /> : overview.isError ? <Notice tone="warning" title="阶段性理解暂不可用" actions={<Button size="sm" onClick={() => void overview.refetch()}>重试</Button>}>{getApiErrorMessage(overview.error, '请稍后重试')}</Notice> : data && <>
        <details className={s.fold}>
          <summary>分析偏好与用量说明</summary>
          <div className={s.foldBody}>
            <div className={s.preferences}>
              {([['analysis_enabled', '阶段性分析'], ['consume_enabled', '用于聊天与 Coach']] as const).map(([key, label]) => <label key={key}>
                <Switch ariaLabel={label} checked={data.preferences[key]} disabled={busy} onCheckedChange={value => void run(() => setUnderstandingPreferences({ ...data.preferences, [key]: value }))} />{label}
              </label>)}
            </div>
            <p className={s.meta}>这些是可以被推翻的阶段性估计。记录数量和使用天数不等于可信度；原始经历与后续验证均直接基于 PostgreSQL 规范记录计算。</p>
            {data.daily_usage && <p className={s.meta}>今日用量（UTC {data.daily_usage.date_utc}）：{usageText(data.daily_usage)}。调用上限 {data.daily_usage.call_limit} 次。</p>}
          </div>
        </details>
        {data.hypotheses.length === 0 ? <Empty title="还没有阶段性观察" body="目前没有足够依据提出判断，也可以启用分析，再尝试提出新观察。" /> : <ul className={s.list}>
          {data.hypotheses.map(h => <li key={h.id} className={s.observation}>
            <div className={s.actions}><Badge tone={h.status === 'contested' ? 'warning' : 'neutral'}>{STATUS[h.status] || h.status}</Badge><Badge>估计 · v{h.version}</Badge>{h.review_status === 'ignored' && <Badge>已忽略</Badge>}</div>
            <h3>{h.statement}</h3>
            <p className={s.meta}>适用情境：{h.details.context || '待重新确认'}{h.details.user_correction ? ` · 你的纠正：${h.details.user_correction}` : ''}</p>
            <details className={s.obsMore}>
              <summary>查看依据与纠正</summary>
              <div className={s.obsMoreBody}>
                <p>后续独立分组：支持 {h.assessment.support_groups ?? 0}，反例 {h.assessment.counter_groups ?? 0}，未知 {h.assessment.unknown_groups ?? 0}</p>
                {h.assessment.interval_95 && <p>记录符合比例区间：{h.assessment.interval_95.map(v => `${Math.round(v * 100)}%`).join('–')}；{h.assessment.interval_meaning}</p>}
                <p>尚不清楚：{h.details.unknowns?.join('；') || '暂无可验证结论'}；下一步观察：{h.details.next_signal || '等待新记录'}</p>
                <div className={s.actions}>{[...(h.details.support || []), ...(h.details.counter || []), ...(h.details.context_refs || [])].map((ref, i) => <Button key={`${ref.id}-${i}`} size="sm" variant="secondary" disabled={busy} onClick={() => showEvidence(ref.id)}>查看依据：{ref.quote.slice(0, 30)}</Button>)}</div>
                <Input aria-label={`纠正 ${h.id}`} placeholder="补充不适用的情境，纠正不会自动变成事实" value={corrections[h.id] || ''} onChange={e => setCorrections(prev => ({ ...prev, [h.id]: e.target.value }))} />
                <div className={s.actions}>
                  <Button size="sm" variant="soft" disabled={busy || !corrections[h.id]?.trim()} onClick={() => review(h, 'correct')}>提交纠正</Button>
                  <Button size="sm" variant="ghost" disabled={busy} onClick={() => review(h, h.review_status === 'ignored' ? 'restore' : 'ignore')}>{h.review_status === 'ignored' ? '恢复观察' : '忽略'}</Button>
                  <Button size="sm" variant="ghost" disabled={busy} onClick={() => review(h, 'withdraw')}>撤回判断</Button>
                  <Button size="sm" variant="danger" disabled={busy} onClick={() => review(h, 'delete')}>删除判断</Button>
                  <Button size="sm" variant="ghost" disabled={busy} onClick={() => void show(async () => ({ kind: 'history', value: await getUnderstandingHistory(h.id) as Revision[] }))}>修订历史</Button>
                </div>
              </div>
            </details>
          </li>)}
        </ul>}
        <form className={s.search} onSubmit={e => { e.preventDefault(); recall() }}><Input aria-label="连续经历检索" value={query} onChange={e => setQuery(e.target.value)} /><Button type="submit" disabled={busy || !query.trim()}>回看经历</Button></form>
        {detail && <div className={s.detail}>
          <div className={s.heading}><h3>依据 / 历史 / 检索结果</h3><Button size="sm" variant="ghost" onClick={() => setDetail(null)}>收起</Button></div>
          {detail.kind === 'recall' ? <EpisodeRecall result={detail.value} onEvidence={showEvidence} busy={busy} /> : detail.kind === 'history' ? <ul className={s.list}>
            {detail.value.map(rev => <li key={rev.version}><Badge>版本 {rev.version}</Badge><p>{REVISION_REASON[rev.reason] || '判断已修订'}</p>{!rev.snapshot.redacted && rev.snapshot.assessment && <p>{STATUS[rev.snapshot.status || ''] || '待验证'} · 支持 {rev.snapshot.assessment.support_groups ?? 0}，反例 {rev.snapshot.assessment.counter_groups ?? 0}，未知 {rev.snapshot.assessment.unknown_groups ?? 0}</p>}<p>{rev.snapshot.redacted ? '原始依据已变化，这一版内容不再展示。' : rev.snapshot.statement || '记录已修订'}</p>{rev.snapshot.details?.user_correction && <p>你的纠正：{rev.snapshot.details.user_correction}</p>}</li>)}
          </ul> : <>
            <p>{experienceText(detail.value)}</p>
            {detail.value.outcome && <p>记录结果：{detail.value.outcome}</p>}
            <p className={s.meta}>{detail.value.local_date || detail.value.occurred_at || detail.value.recorded_at || '时间未知'} · 来源：{detail.value.source}</p>
            <div className={s.actions}>
              {data.preferences.graph_enabled && detail.value.graph?.eligible && <Button size="sm" disabled={busy || pending} onClick={() => void run(() => reextractUnderstandingEvidence(detail.value))}>重新抽取此经历（使用 AI）</Button>}
              <Button size="sm" variant="danger" disabled={busy} onClick={() => void run(async () => { await excludeUnderstandingEvidence(detail.value.id); setDetail(null) })}>从分析和图记忆移除此经历（保留原记录）</Button>
            </div>
          </>}
        </div>}
        <details className={s.jobs}><summary>{pending ? '分析任务正在后台处理，可离开后再查看' : '任务与模型用量'}</summary>
          <div className={s.actions}>
            {data.preferences.graph_enabled && <Button size="sm" disabled={busy || pending} onClick={() => void run(rebuildUnderstandingGraph)}>从保存的抽取结果重建图（不调用模型）</Button>}
            {data.capabilities.graphiti_episodes && <Button size="sm" disabled={busy || pending} onClick={() => void run(cleanupUnderstandingGraph)}>清理失效图记录（不调用模型）</Button>}
          </div>
          <ul className={s.list}>{data.jobs.map(j => <li key={j.id}><p>{j.task} · {JOB_STATUS[j.status] || j.status} · {j.usage ? usageText(j.usage) : `模型调用 ${j.calls.length} 次`}</p>
            {j.result?.error && <p>{JOB_ERRORS[j.result.error] || j.result.error}</p>}{j.result?.abstention_reason && <p>{j.result.abstention_reason}</p>}
            {j.status === 'failed' && <Button size="sm" disabled={busy || pending} onClick={() => void run(() => retryUnderstandingJob(j.id))}>重试失败任务</Button>}
            {j.status === 'pending' && j.scheduled_for && <p>下次处理时间：{j.scheduled_for}</p>}
          </li>)}</ul>
        </details>
      </>}
    </section>
  )
}

export function EpisodeRecall({ result, onEvidence, busy }: { result: MemoryRecall; onEvidence: (id: string) => void; busy?: boolean }) {
  const byId = new Map(result.experiences.map(e => [e.id, e]))
  const entries = result.timeline.map(e => byId.get(e.id)).filter((e): e is Experience => e != null)
  const entities = [...new Set(result.connections.map(c => c.entity))]
  return <div className={s.recall}>
    <Notice tone="ink">{result.backend === 'graphiti_episode' ? '已通过图中的实体与关系回看相关经历，以下按时间展示原始记录。' : RECALL_REASONS[result.reason] || '当前使用原始记录回看'}</Notice>
    <p>相同主题下的方法和结果可能变化；这些记录不代表永久特性，也不能单凭先后顺序判断因果。</p>
    {result.graph_scope_truncated && <p>本次图检索只覆盖最近一部分已抽取经历，并非全部历史。</p>}
    {entities.length > 0 && <p>关联主题：{entities.join('、')}（用于查找相关经历，仍需核对原文）</p>}
    {entries.length === 0 ? <p>目前没有可回看的有效经历</p> : <ol className={s.list}>{entries.map(entry => <li key={entry.id}>
      <div className={s.actions}><span>{entry.local_date || entry.occurred_at || `记录于 ${entry.recorded_at || '时间未知'}`}</span><Badge>{entry.retrieved_by === 'graphiti_episode' ? '图检索命中' : '原始记录补充'}</Badge></div>
      <p>{experienceText(entry)}</p>{entry.outcome && <p>记录结果：{entry.outcome}</p>}
      <Button size="sm" disabled={busy} onClick={() => onEvidence(entry.id)}>查看原始依据</Button>
    </li>)}</ol>}
  </div>
}
