import { useEffect, useId, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { localeTag, tr, trf } from '../../i18n'
import { parseServerTime } from '../../lib/dates'
import { changeAIIssue, type AIIssue } from '../../services/aiIssuesApi'
import { modelFailure } from '../../services/modelFailure'
import { Badge, Button } from '../../ui'
import { useAIIssues } from './useAIIssues'
import s from './aiIssues.module.css'

interface AIIssuePanelProps {
  autoFocus?: boolean
  checkingDisabled?: boolean
  onCheckSettings: (providerName: string | null) => void
  onInspectIssue?: (issue: AIIssue) => void
}

const operations: Record<string, string> = {
  adaptive_schedule: '自适应学习计划',
  memory_embedding: '记忆索引',
  knowledge_embedding: '知识索引',
  material_embedding: '资料索引',
  obsidian_sync: 'Obsidian 同步',
  projection_outbox: '学习数据更新',
  coach_nudge: '教练建议',
  chat: '教练对话',
  conversation_digest: '对话摘要',
}

const UNSAFE_LABEL_RE = /https?:\/\/|[{}<>]|\bbearer\s+|\b(?:sk[-_]|AIza|gsk_|xai-)[\w-]{8,}|\b(?:api[_-]?key|token|secret|password)\s*[:=]\s*\S/i

function safeLabel(value: string | null | undefined) {
  if (!value) return ''
  const label = value.trim()
  // These fields are application-authored labels and instructions. Drop legacy
  // values that resemble a returned URL, response body, or credential.
  if (UNSAFE_LABEL_RE.test(label)) return ''
  return tr(label)
}

function safeIdentifier(value: string | null | undefined) {
  if (!value) return ''
  const label = value.trim()
  if (UNSAFE_LABEL_RE.test(label)) return ''
  return label
}

export function AIIssuePanel({ autoFocus, checkingDisabled, onCheckSettings, onInspectIssue }: AIIssuePanelProps) {
  const headingId = useId()
  const heading = useRef<HTMLHeadingElement>(null)
  const client = useQueryClient()
  const { query, queryKey, scope, owner, active, items } = useAIIssues()
  const lock = useRef(false)
  const mounted = useRef(false)
  const [pending, setPending] = useState<{ id: number; action: 'retry' | 'dismiss' } | null>(null)
  const [feedback, setFeedback] = useState<{ id: number; message: string; error: boolean } | null>(null)

  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  useEffect(() => {
    if (autoFocus && active) heading.current?.focus()
  }, [autoFocus, active])

  async function change(issue: AIIssue, action: 'retry' | 'dismiss') {
    if (!active || owner === undefined || lock.current || scope.signal.aborted) return
    lock.current = true
    setPending({ id: issue.id, action })
    setFeedback(null)
    try {
      await changeAIIssue(owner, scope, issue.id, action)
      if (action === 'dismiss') {
        // A poll already in flight may still contain the dismissed notice.
        await client.cancelQueries({ queryKey, exact: true })
        scope.assertActive()
        if (mounted.current) heading.current?.focus()
        client.setQueryData<typeof query.data>(queryKey, data => data && ({
          ...data, items: data.items.filter(item => item.id !== issue.id),
        }))
      }
      void client.invalidateQueries({ queryKey: ['notifications', owner] })
      await client.invalidateQueries({ queryKey, exact: true })
      if (action === 'retry' && mounted.current && !scope.signal.aborted) {
        setFeedback({ id: issue.id, message: tr('已提交重试。'), error: false })
      }
    } catch {
      if (mounted.current && !scope.signal.aborted) {
        setFeedback({
          id: issue.id, error: true,
          message: action === 'retry' ? tr('未能提交重试，请刷新列表后再试。') : tr('未能关闭这条通知，请稍后再试。'),
        })
      }
    } finally {
      lock.current = false
      if (mounted.current && !scope.signal.aborted) setPending(null)
    }
  }

  if (!active) return null
  const numbers = new Intl.NumberFormat(localeTag())
  const dates = new Intl.DateTimeFormat(localeTag(), { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })

  return (
    <section className={s.panel} aria-labelledby={headingId}>
      <h3 id={headingId} tabIndex={-1} ref={heading}>{tr('模型问题')}</h3>
      {query.isError && (
        <div className={s.actions}>
          <p role="alert">{tr('无法刷新模型问题。请检查网络后刷新。')}</p>
          <Button size="sm" variant="ghost" loading={query.isFetching} onClick={() => void query.refetch()}>{tr('刷新列表')}</Button>
        </div>
      )}
      {query.isPending && <p role="status">{tr('正在读取模型问题…')}</p>}
      {query.isSuccess && items.length === 0 && <p>{tr('当前没有模型问题。')}</p>}
      {feedback && !feedback.error && <p role="status">{feedback.message}</p>}
      {items.length > 0 && <ul className={s.list}>{items.map(issue => {
        const retrying = issue.status === 'retrying'
        const operation = Object.prototype.hasOwnProperty.call(operations, issue.operation) ? operations[issue.operation] : undefined
        const title = safeLabel(issue.title) || (operation ? tr(operation) : tr('后台模型任务'))
        const { cause, instruction } = modelFailure(issue.code, issue.message, issue.upstream_status)
        const next = parseServerTime(issue.next_retry_at)
        const providedInstruction = safeLabel(issue.action)
        // Never keep the exhausted-retries text once a manual retry is queued.
        const staleExhausted = retrying && Boolean(providedInstruction) && /自动重试次数已用完|automatic retries exhausted/i.test(providedInstruction)
        // The localized guidance is available even from older servers that
        // return issue instructions in Chinese for all accounts.
        const guidance = staleExhausted
          ? tr('已重新加入重试队列，系统将很快自动执行。')
          : providedInstruction && !(localeTag() === 'en-US' && /[\u3400-\u9fff]/.test(providedInstruction))
            ? providedInstruction : instruction
        const activeAction = pending?.id === issue.id ? pending.action : null
        const providerLabel = safeIdentifier(issue.provider_display_name) || safeIdentifier(issue.provider_name)
        const modelLabel = safeIdentifier(issue.model_name)
        const sourceTag = modelLabel
          ? (issue.model_source === 'provider_default'
              ? tr('默认模型')
              : issue.model_source === 'scenario_route'
                ? tr('场景路由')
                : '')
          : ''

        return (
          <li className={s.item} key={issue.id}>
            <div className={s.summary}>
              <h4>{title}</h4>
              <Badge tone={retrying ? 'warning' : 'danger'}>{retrying ? tr('正在重试') : tr('已暂停')}</Badge>
            </div>
            {(providerLabel || modelLabel) && (
              <p className={s.target}>
                <span className={s.targetLabel}>{modelLabel ? tr('命中模型') : tr('命中连接')}</span>
                {providerLabel && <span className={s.targetProvider}>{providerLabel}</span>}
                {providerLabel && modelLabel && <span aria-hidden="true">·</span>}
                {modelLabel && <code className={s.targetModel}>{modelLabel}</code>}
                {sourceTag && <span className={s.targetSource}>{sourceTag}</span>}
              </p>
            )}
            <p className={s.cause}>{cause}</p>
            <p className={s.progress}>
              {trf('尝试 {0}/{1}', [numbers.format(issue.attempts), numbers.format(issue.max_attempts || query.data?.retry_limit || 0)])}
              {retrying && <> · {next
                ? trf('下次重试 {0}', [dates.format(next)])
                : tr('重试队列处理中')}</>}
              {!retrying && <> · {issue.retryable && issue.attempts >= issue.max_attempts ? tr('自动重试已用完') : tr('等待手动重试')}</>}
            </p>
            <p>{guidance}</p>
            <div className={s.actions}>
              <Button size="sm" variant="soft" disabled={checkingDisabled} onClick={() => {
                if (onInspectIssue) onInspectIssue(issue)
                else onCheckSettings(issue.provider_name)
              }}>
                {tr('检查模型设置')}
              </Button>
              <Button size="sm" variant="secondary" disabled={retrying || pending !== null}
                loading={activeAction === 'retry'} onClick={() => void change(issue, 'retry')}>
                {tr('重新尝试')}
              </Button>
              <Button size="sm" variant="ghost" disabled={pending !== null} loading={activeAction === 'dismiss'}
                onClick={() => void change(issue, 'dismiss')}>
                {tr('关闭通知')}
              </Button>
            </div>
            {feedback?.id === issue.id && feedback.error && <p role="alert">{feedback.message}</p>}
          </li>
        )
      })}</ul>}
    </section>
  )
}
