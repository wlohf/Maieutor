import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { getLocale, tr, trf } from '../../i18n'
import { getApiErrorMessage } from '../../services/apiClient'
import {
  getTaskArtifacts, rebuildTaskArtifacts, reviewTaskArtifact, revokeTaskArtifact, submitTaskArtifact, type TaskArtifact,
} from '../../services/outcomeApi'
import { useAuthStore } from '../../stores/authStore'
import { Button } from '../../ui'
import s from '../roadmap/goalOutcome.module.css'

function text(zh: string, en: string) {
  return getLocale() === 'en-US' ? en : zh
}

function criteria(): Record<string, string> {
  return {
    task_result: text('达到任务要求', 'Task requirements met'), reproduction: text('结果可复现', 'Reproducible result'),
    boundary_case: text('已检查边界情况', 'Boundary cases checked'),
  }
}

function verdict(item: TaskArtifact) {
  if (item.revoked) return text('已撤回，已移除对应能力证据', 'Withdrawn. Related evidence removed.')
  if (item.artifact_status === 'awaiting_review') return text('待人工核验', 'Awaiting human review')
  if (item.artifact_status === 'rejected_ai_demo') return text('示范作品，不计入独立表现', 'Demo only. No independent credit.')
  if (!item.result_verified) return text('依据不足，暂不能核验', 'Insufficient evidence for verification')
  if (!item.verification_passed) return text('已核验，所查项目未通过', 'Reviewed criteria did not pass')
  if (!item.formal_pass) return item.artifact_status === 'artifact_verified_assisted'
    ? text('作品已验证，使用过帮助', 'Verified with assistance') : text('作品已验证，独立性未知', 'Verified. Independence unknown.')
  return item.partial_coverage ? text('仅下列项目独立通过', 'Independent pass only for the criteria below')
    : text('本次验收项目独立通过', 'Independent pass on all reviewed criteria')
}

type Props = { taskId: number; evaluationId?: number }

export function TaskArtifacts(props: Props) {
  const [open, setOpen] = useState(false)
  return <details className={s.bank} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>{text('提交作品与查看核验记录', 'Submit work and view reviews')}</summary>
    {open && <ArtifactForm {...props} />}
  </details>
}

function ArtifactForm({ taskId, evaluationId }: Props) {
  const owner = useAuthStore(state => state.user?.id)
  const client = useQueryClient()
  const key = ['task-artifacts', owner, taskId]
  const [uri, setUri] = useState('')
  const query = useQuery({ queryKey: key, queryFn: () => getTaskArtifacts(taskId), retry: false, staleTime: 0 })
  const update = useMutation({
    mutationFn: async (action: 'submit' | 'rebuild' | { revoke: string }) => {
      if (action === 'submit') {
        const result = await submitTaskArtifact(taskId, uri.trim(), evaluationId)
        setUri('')
        return verdict(result)
      }
      if (action === 'rebuild') {
        const result = await rebuildTaskArtifacts(taskId)
        return trf(text('已重建 {0} 条能力证据，跳过 {1} 份已撤回作品。', 'Evidence records rebuilt: {0}. Withdrawn works skipped: {1}.'), [result.projected_evidence_rows, result.skipped_revoked])
      }
      await revokeTaskArtifact(taskId, action.revoke)
      return text('核验记录已撤回。', 'Review withdrawn.')
    },
    onSuccess: async () => {
      for (const queryKey of [['learner'], ['today', 'primary-action', owner], ['coach', 'focus', owner]]) {
        void client.invalidateQueries({ queryKey })
      }
      await client.invalidateQueries({ queryKey: key })
    },
  })
  const busy = update.isPending
  return <div className={s.bankBody}>
    <label className={s.field}>{text('作品版本链接', 'Versioned work URL')}
      <input value={uri} type="url" maxLength={500} disabled={busy} placeholder="https://…/commit/…"
        onChange={e => setUri(e.target.value)} />
      <small>{text('请提供固定版本地址。作品与 AI 评分分别记录，提交后由另一位管理员核验。', 'Link to a specific version for review by another administrator. AI scores are recorded separately.')}</small>
    </label>
    {evaluationId && <p>{trf(text('关联本任务的产出记录 #{0}', 'Linked to task output #{0}'), [evaluationId])}</p>}
    <div className={s.actions}>
      <Button size="sm" disabled={busy || !uri.trim()} onClick={() => update.mutate('submit')}>{text('提交作品引用', 'Submit work link')}</Button>
      <Button size="sm" disabled={busy || query.isFetching} onClick={() => void query.refetch()}>{text('刷新核验记录', 'Refresh reviews')}</Button>
      {!!query.data?.items.length && <Button size="sm" disabled={busy} onClick={() => update.mutate('rebuild')}>{text('重建作品证据', 'Rebuild evidence')}</Button>}
    </div>
    {query.isError && <p role="alert">{text('核验记录暂时无法读取，请刷新。', 'Could not load reviews. Please refresh.')}</p>}
    {update.isError && <p role="alert">{getApiErrorMessage(update.error, text('作品操作未确认，请重试。', 'Could not confirm the change. Please retry.'))}</p>}
    {update.data && <p role="status">{update.data}</p>}
    {query.data?.items.map(item => <div key={item.submission_id} className={s.retest}>
      <strong>{verdict(item)}</strong>
      <p>{typeof item.artifact_ref === 'string' ? item.artifact_ref : item.artifact_ref.uri}</p>
      <p>{text('判据版本', 'Criteria version')} · {item.criterion_version}</p>
      {!item.revoked && item.artifact_status === 'awaiting_review' && <>
        <p>{text('请将作品、任务要求、判据版本和以下提交码交给核验人。', 'Share the work, task requirements, criteria version and this code with the reviewer.')}</p>
        <p>{item.submission_id}</p>
      </>}
      {!!item.verified_result_criteria?.length && <p>{item.verified_result_criteria.map(c => criteria()[c] || c).join(' · ')}</p>}
      {typeof item.artifact_ref !== 'string' && item.artifact_ref.review_ref && <p>{text('核验依据', 'Review record')} · {item.artifact_ref.review_ref}</p>}
      {!item.revoked && <div><Button size="sm" disabled={busy} onClick={() => update.mutate({ revoke: item.submission_id })}>
        {text('撤回作品证据', 'Withdraw work')}
      </Button></div>}
    </div>)}
  </div>
}

export function ArtifactReviewer() {
  const isAdmin = useAuthStore(state => state.user?.is_admin)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  if (!isAdmin) return null
  return <details className={s.bank}>
    <summary>{text('人工核验他人作品', 'Review another learner’s work')}</summary>
    <form className={s.bankBody} onSubmit={async event => {
      event.preventDefault()
      const form = event.currentTarget
      const values = new FormData(form)
      const field = (key: string) => String(values.get(key) ?? '').trim()
      setBusy(true)
      setMessage('')
      try {
        await reviewTaskArtifact(field('submission'), {
          criterion_version: field('version'), review_ref: field('review'), artifact_ref: field('work'),
          covered_criteria: values.getAll('criteria').map(String), verification_passed: field('passed') === 'yes',
          author_attribution: field('author'), assistance_level: field('help'),
        })
        form.reset()
        setMessage(text('核验已记录，提交人可刷新查看。', 'Review saved. The learner can refresh to see the result.'))
      } catch (error) { setMessage(getApiErrorMessage(error, text('核验失败，请核对提交码和判据。', 'Review failed. Check the code and criteria.'))) }
      finally { setBusy(false) }
    }}>
      <p>{text('请先对照原任务核对作品，只勾选实际检查过的项目。无法确认过程时保留“未知”。', 'Check the work against the original task. Select only criteria you checked. Leave uncertain details unknown.')}</p>
      <label className={s.field}>{text('提交码', 'Submission code')}<input name="submission" required pattern="[a-f0-9]{64}" /></label>
      <label className={s.field}>{text('作品版本链接', 'Versioned work URL')}<input name="work" type="url" required maxLength={500} /></label>
      <label className={s.field}>{text('判据版本', 'Criteria version')}<input name="version" required maxLength={64} /></label>
      <label className={s.field}>{text('核验记录链接', 'Review record URL')}<input name="review" type="url" required maxLength={500} /></label>
      {Object.entries(criteria()).map(([key, label]) => <label key={key} className={s.checkbox}>
        <input type="checkbox" name="criteria" value={key} />{label}
      </label>)}
      <label className={s.field}>{text('作品归属', 'Authorship')}<select name="author">
        <option value="unknown">{tr('未知')}</option><option value="learner_owned">{text('学员本人', 'Learner')}</option>
        <option value="collaborative">{text('协作', 'Collaborative')}</option><option value="ai_demo">{text('AI 或示范作品', 'AI or demo')}</option>
      </select></label>
      <label className={s.field}>{text('帮助情况', 'Assistance')}<select name="help">
        <option value="unknown">{tr('未知')}</option><option value="assisted">{text('使用过帮助', 'Assisted')}</option>
        <option value="none">{text('有过程证据确认独立完成', 'Process evidence confirms independent work')}</option>
      </select></label>
      <label className={s.field}>{text('所查项目结果', 'Result for checked criteria')}<select name="passed" required defaultValue="">
        <option value="">{text('请选择', 'Select')}</option><option value="yes">{text('通过', 'Passed')}</option><option value="no">{text('未通过', 'Failed')}</option>
      </select></label>
      <Button type="submit" size="sm" disabled={busy}>{text('提交人工核验', 'Submit review')}</Button>
      {message && <p role="status">{message}</p>}
    </form>
  </details>
}
