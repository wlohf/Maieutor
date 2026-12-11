import { useEffect, useRef, useState, type ReactNode } from 'react'
import { AlertTriangle, CheckCircle2, ChevronDown, ExternalLink, KeyRound, SlidersHorizontal, X, Zap } from 'lucide-react'
import { Button, Checkbox, Field, IconButton, Input, Notice, Select, toast } from '../../../ui'
import {
  createProvider, probeProviderConnection, probeProviderModels, searchProviderModels, testProvider, updateModelLimits, updateProvider,
  type AIProtocol, type AIProvider, type AIRoutingItem, type ModelLimits, type TestResult,
} from '../../../services/aiSettingsApi'
import { modelFailureMessage, modelRequestError } from '../../../services/modelFailure'
import { tr } from '../../../i18n'
import { getProviderModels } from '../../coach/chatModelOptions'
import { Group } from '../SettingsDialog'
import { ConnectionOptions } from './ConnectionOptions'
import { ModelCatalog, type ModelLimitValues } from './ModelCatalog'
import s from './modelConnection.module.css'

const PROTOCOLS: Array<{ value: AIProtocol; label: string; url: string }> = [
  { value: 'chat_completions', label: 'OpenAI Chat Completions', url: 'https://api.openai.com/v1' },
  { value: 'responses', label: 'OpenAI Responses', url: 'https://api.openai.com/v1' },
  { value: 'messages', label: 'Anthropic Messages', url: 'https://api.anthropic.com' },
  { value: 'gemini_generate_content', label: 'Gemini GenerateContent', url: 'https://generativelanguage.googleapis.com/v1beta' },
]

const QUICK_PRESETS: Array<{
  key: string
  label: string
  protocol: AIProtocol
  url: string
  name: string
  id: string
  defaultKey?: string
  local?: boolean
}> = [
  { key: 'deepseek', label: 'DeepSeek', protocol: 'chat_completions', url: 'https://api.deepseek.com/v1', name: 'DeepSeek', id: 'deepseek' },
  { key: 'openai', label: 'OpenAI', protocol: 'chat_completions', url: 'https://api.openai.com/v1', name: 'OpenAI', id: 'openai' },
  { key: 'anthropic', label: 'Claude', protocol: 'messages', url: 'https://api.anthropic.com', name: 'Claude', id: 'claude' },
  { key: 'siliconflow', label: '硅基流动', protocol: 'chat_completions', url: 'https://api.siliconflow.cn/v1', name: 'SiliconFlow', id: 'siliconflow' },
  { key: 'ollama', label: 'Ollama (本地)', protocol: 'chat_completions', url: 'http://localhost:11434/v1', name: 'Ollama', id: 'ollama', defaultKey: 'ollama', local: true },
  { key: 'lmstudio', label: 'LM Studio (本地)', protocol: 'chat_completions', url: 'http://localhost:1234/v1', name: 'LM Studio', id: 'lm-studio', defaultKey: 'lm-studio', local: true },
]

export interface InspectedModelIssue {
  issueId?: number | null
  providerName: string
  model: string | null
  scenario: string | null
  scenarioLabel: string
  nonce: number
}

function parseUrl(value: string) {
  try {
    const url = new URL(value)
    return ['https:', 'http:'].includes(url.protocol) && !url.username && !url.password ? url : null
  } catch { return null }
}

function toLimitMap(provider?: AIProvider): Record<string, ModelLimitValues> {
  const entries = Object.entries(provider?.model_limits ?? {})
  const next: Record<string, ModelLimitValues> = {}
  for (const [modelId, value] of entries) {
    next[modelId] = {
      max_context_tokens: value.max_context_tokens ?? null,
      max_output_tokens: value.max_output_tokens ?? null,
    }
  }
  return next
}

interface ModelConnectionProps {
  provider?: AIProvider
  primary?: AIProvider
  locked: boolean
  onLock: (locked: boolean) => void
  onSaved: (provider: AIProvider) => void
  onDeleted: (providerName: string) => void
  routeOverride?: string
  inspectTarget?: InspectedModelIssue | null
  onClearInspect?: () => void
  onIssueRecovered?: (issueId: number) => Promise<void> | void
  onModelTestPassed?: (providerName: string, model: string) => Promise<void> | void
  onAvailabilityChanged?: () => void
  scenarioRoute?: AIRoutingItem
  configuredProviders?: AIProvider[]
  onReplaceScenarioModel?: (scenario: string, providerName: string | null, model: string | null) => Promise<boolean>
  children?: ReactNode
}

export function ModelConnection({
  provider,
  primary,
  locked,
  onLock,
  onSaved,
  onDeleted,
  routeOverride,
  inspectTarget,
  onClearInspect,
  onIssueRecovered,
  onModelTestPassed,
  onAvailabilityChanged,
  scenarioRoute,
  configuredProviders = [],
  onReplaceScenarioModel,
  children,
}: ModelConnectionProps) {
  const initialProtocol = provider?.api_protocol ?? 'chat_completions'
  const officialUrl = (protocol: AIProtocol) => PROTOCOLS.find(item => item.value === protocol)!.url
  const initialUrl = provider ? provider.base_url || officialUrl(initialProtocol) : ''
  const [protocol, setProtocol] = useState(initialProtocol)
  const [baseUrl, setBaseUrl] = useState(initialUrl)
  const [urlTouched, setUrlTouched] = useState(false)
  const [key, setKey] = useState('')
  const [name, setName] = useState(provider?.display_name ?? '')
  const [identifier, setIdentifier] = useState('')
  const [selected, setSelected] = useState(() => provider ? getProviderModels(provider) : [])
  const [preferred, setPreferred] = useState(provider?.model || selected[0] || '')
  const [catalog, setCatalog] = useState<string[] | null>(null)
  const [promote, setPromote] = useState(false)
  const [advanced, setAdvanced] = useState(false)
  const [action, setAction] = useState<'fetch' | 'preview' | 'verify' | 'save' | null>(null)
  const [testId, setTestId] = useState<string | null>(null)
  const [feedback, setFeedback] = useState<TestResult | null>(null)
  const [modelTestStatus, setModelTestStatus] = useState<Record<string, 'passed' | 'failed'>>({})
  const [inspectRecovered, setInspectRecovered] = useState(false)
  const [modelLimitsMap, setModelLimitsMap] = useState<Record<string, ModelLimitValues>>(() => toLimitMap(provider))
  const [replaceProvider, setReplaceProvider] = useState<string>(scenarioRoute?.provider_name ?? '__active__')
  const [replaceModel, setReplaceModel] = useState<string>(scenarioRoute?.model ?? '__provider_default__')
  const [replacingRoute, setReplacingRoute] = useState(false)
  const [probing, setProbing] = useState(false)
  const requestRef = useRef<AbortController | null>(null)
  const mounted = useRef(true)
  const unlockRef = useRef(onLock)
  unlockRef.current = onLock
  const ownsLock = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      requestRef.current?.abort()
      if (ownsLock.current) {
        ownsLock.current = false
        unlockRef.current(false)
      }
    }
  }, [])

  async function probe<T>(work: (signal: AbortSignal) => Promise<T>): Promise<T> {
    setProbing(true)
    const controller = requestRef.current!
    const { signal } = controller
    const timer = window.setTimeout(() => controller.abort(new DOMException('timeout', 'TimeoutError')), 18000)
    let stop: () => void = () => {}
    try {
      const result = await Promise.race([
        work(signal),
        new Promise<never>((_, reject) => {
          stop = () => reject(signal.reason ?? new DOMException('cancelled', 'AbortError'))
          if (signal.aborted) stop()
          else signal.addEventListener('abort', stop, { once: true })
        }),
      ])
      if (signal.aborted) throw signal.reason
      return result
    } finally {
      window.clearTimeout(timer)
      signal.removeEventListener('abort', stop)
      if (mounted.current) setProbing(false)
    }
  }

  useEffect(() => {
    setModelLimitsMap(toLimitMap(provider))
  }, [provider?.provider_name, provider?.model_limits])

  useEffect(() => {
    setName(provider?.display_name ?? '')
  }, [provider?.provider_name, provider?.display_name])

  useEffect(() => {
    setReplaceProvider(scenarioRoute?.provider_name ?? '__active__')
    setReplaceModel(scenarioRoute?.model ?? '__provider_default__')
    setInspectRecovered(false)
  }, [inspectTarget?.nonce, scenarioRoute?.provider_name, scenarioRoute?.model])

  const url = parseUrl(baseUrl.trim())
  const savedKey = Boolean(provider?.api_key_masked && !provider.requires_key_confirmation)
  const originChanged = savedKey && url != null && url.origin !== parseUrl(initialUrl)?.origin
  const canConnect = Boolean(url && (key.trim() || (savedKey && !originChanged)))
  const enabled = provider?.enabled !== false
  const useAsPrimary = enabled && (provider?.is_active || !primary || promote)
  const nameValid = !provider || Boolean(name.trim()) || !provider.display_name.trim()
  const ready = canConnect && Boolean(preferred) && nameValid

  function clearDiscovery() {
    setCatalog(null)
    setFeedback(null)
    setModelTestStatus({})
  }
  function selectModels(next: string[]) {
    setSelected(next)
    if (!next.includes(preferred)) setPreferred(next[0] ?? '')
    setFeedback(null)
  }
  function connection() {
    return { api_protocol: protocol, base_url: baseUrl.trim(), ...(key.trim() ? { api_key: key.trim() } : {}) }
  }
  function check(model: string) {
    const request = { ...connection(), model }
    return probe(signal => provider ? testProvider(provider.provider_name, request, signal) : probeProviderConnection(request, signal))
  }
  async function run(kind: NonNullable<typeof action>, work: () => Promise<void>) {
    if (locked || action || requestRef.current) return
    const controller = new AbortController()
    requestRef.current = controller
    setAction(kind)
    setFeedback(null)
    try {
      await work()
    } catch (error) {
      if (mounted.current) setFeedback({ success: false, message: controller.signal.aborted
        ? controller.signal.reason?.name === 'TimeoutError'
          ? '客户端等待超时（18 秒），已停止等待；服务端可能仍在处理。'
          : '已取消客户端等待；服务端可能仍在处理。'
        : modelRequestError(error) })
    } finally {
      requestRef.current = null
      if (mounted.current) {
        setTestId(null)
        setAction(null)
      }
      if (ownsLock.current) {
        ownsLock.current = false
        unlockRef.current(false)
      }
    }
  }
  function fetchModels() {
    void run('fetch', async () => {
      const config = connection()
      const searchingSavedConfig = Boolean(provider && !key.trim() && protocol === initialProtocol && baseUrl.trim() === initialUrl)
      const result = await probe(signal => provider
        ? searchProviderModels(provider.provider_name, { ...config, model_hint: preferred || undefined }, signal)
        : probeProviderModels({ ...config, model: preferred || undefined }, signal))
      setCatalog([...new Set(result.models.map(id => id.trim()).filter(Boolean))])
      if (searchingSavedConfig) onAvailabilityChanged?.()
    })
  }
  function preview(model: string) {
    void run('preview', async () => {
      setTestId(model)
      const result = await check(model)
      setModelTestStatus(prev => ({ ...prev, [model]: result.success ? 'passed' : 'failed' }))
      const isInspected = Boolean(inspectTarget && model === (inspectTarget.model || preferred))
      const testingSavedConfig = Boolean(provider && !key.trim() && protocol === initialProtocol && baseUrl.trim() === initialUrl)
      if (testingSavedConfig) onAvailabilityChanged?.()
      if (result.success && provider && testingSavedConfig && onModelTestPassed) {
        await onModelTestPassed(provider.provider_name, model)
      }
      if (result.success && isInspected) {
        setInspectRecovered(true)
        if (inspectTarget?.issueId && testingSavedConfig && onIssueRecovered) {
          await onIssueRecovered(inspectTarget.issueId)
          setFeedback({ success: true, model, message: tr('连接测试通过，已取消异常状态并重新排入后台重试。') })
          return
        }
        setFeedback({ success: true, model, message: tr('连接测试通过，异常状态已取消。') })
        return
      }
      setFeedback({ success: result.success, model, message: result.success
        ? tr('连接测试通过。') : modelFailureMessage(result.code, result.message, result.upstream_status) })
    })
  }
  async function saveModelLimits(modelId: string, values: ModelLimitValues): Promise<ModelLimits | null> {
    if (provider) {
      const updated = await updateModelLimits(provider.provider_name, modelId, values)
      setModelLimitsMap(prev => ({
        ...prev,
        [modelId]: {
          max_context_tokens: updated.max_context_tokens,
          max_output_tokens: updated.max_output_tokens,
        },
      }))
      const isReset = updated.max_context_tokens == null && updated.max_output_tokens == null
      toast.success(isReset ? `已恢复 ${modelId} 的默认配置` : `已保存 ${modelId} 的上下文与输出配置`)
      return updated
    }
    setModelLimitsMap(prev => ({ ...prev, [modelId]: values }))
    const isReset = values.max_context_tokens == null && values.max_output_tokens == null
    toast.success(isReset ? `已恢复 ${modelId} 的默认配置` : `已暂存 ${modelId} 的配置，保存连接后生效`)
    return null
  }
  function save(verify: boolean) {
    if (!url || !ready) return
    void run(verify ? 'verify' : 'save', async () => {
      if (verify) {
        const result = await check(preferred)
        setModelTestStatus(prev => ({ ...prev, [preferred]: result.success ? 'passed' : 'failed' }))
        const testingSavedConfig = Boolean(provider && !key.trim() && protocol === initialProtocol && baseUrl.trim() === initialUrl)
        if (!result.success) {
          if (testingSavedConfig) onAvailabilityChanged?.()
          setFeedback({ success: false, model: preferred, message: modelFailureMessage(result.code, result.message, result.upstream_status) })
          return
        }
      }
      const trimmedName = name.trim()
      if (provider && !trimmedName && provider.display_name.trim()) {
        setFeedback({ success: false, message: tr('显示名称不能为空') })
        return
      }
      const data = {
        ...connection(),
        ...(provider && trimmedName && trimmedName !== provider.display_name ? { display_name: trimmedName } : {}),
        model: preferred, available_models: selected,
        ...(useAsPrimary && !provider?.is_active ? { make_active: true } : {}),
      }
      // Persisting configuration is not a cancellable probe.
      setAction('save')
      ownsLock.current = true
      onLock(true)
      const saved = provider ? await updateProvider(provider.provider_name, data)
        : await createProvider({ ...data, display_name: name.trim() || url.host.slice(0, 100), provider_name: identifier.trim() || undefined })
      if (!provider) {
        const pendingEntries = Object.entries(modelLimitsMap).filter(
          ([, v]) => v.max_context_tokens != null || v.max_output_tokens != null,
        )
        for (const [modelId, values] of pendingEntries) {
          try {
            await updateModelLimits(saved.provider_name, modelId, values)
          } catch {
            toast.warning(`连接已保存，但 ${modelId} 的自定义上限未保存成功`)
          }
        }
      }
      setKey('')
      setPromote(false)
      const message = verify ? tr('测试通过，连接配置已保存。') : tr('连接配置已保存。')
      setFeedback({ success: true, message, model: preferred })
      if (verify && inspectTarget) {
        setInspectRecovered(true)
        if (inspectTarget.issueId && onIssueRecovered) {
          await onIssueRecovered(inspectTarget.issueId)
        }
      }
      onSaved(saved)
      toast.success(message)
    })
  }

  async function applyScenarioReplacement() {
    if (!inspectTarget?.scenario || !onReplaceScenarioModel) return
    setReplacingRoute(true)
    try {
      const nextProv = replaceProvider === '__active__' ? null : replaceProvider
      const nextModel = nextProv && replaceModel !== '__provider_default__' ? replaceModel : null
      const ok = await onReplaceScenarioModel(inspectTarget.scenario, nextProv, nextModel)
      if (ok) {
        setInspectRecovered(true)
        if (inspectTarget.issueId && onIssueRecovered) {
          await onIssueRecovered(inspectTarget.issueId)
        }
        toast.success(`已更新「${inspectTarget.scenarioLabel || inspectTarget.scenario}」使用的模型`)
      }
    } finally {
      setReplacingRoute(false)
    }
  }

  const busy = locked || action !== null
  const isLocalEndpoint = !!url && /^(?:localhost|127\.0\.0\.1|host\.docker\.internal)$/i.test(url.hostname)
  const inspectedModel = inspectTarget ? (inspectTarget.model || preferred || null) : null
  const inspectedVerified = Boolean(
    inspectTarget && (inspectRecovered || (inspectedModel && modelTestStatus[inspectedModel] === 'passed')),
  )
  const replaceProvObj = configuredProviders.find(p => p.provider_name === replaceProvider)
  const replaceModels = replaceProvObj ? getProviderModels(replaceProvObj) : []
  const routeChanged = Boolean(
    scenarioRoute && (
      (replaceProvider === '__active__' ? null : replaceProvider) !== (scenarioRoute.provider_name ?? null)
      || (replaceProvider !== '__active__' && replaceModel !== '__provider_default__' ? replaceModel : null) !== (scenarioRoute.model ?? null)
    ),
  )

  return (
    <>
      {inspectTarget && (
        <section
          className={s.inspectBanner}
          data-state={inspectedVerified ? 'verified' : 'issue'}
          role="region"
          aria-label={tr('排查出问题的模型')}
        >
          <div className={s.inspectHead}>
            <div className={s.inspectTitleWrap}>
              {inspectedVerified
                ? <CheckCircle2 size={15} className={s.inspectIconOk} aria-hidden />
                : <AlertTriangle size={15} className={s.inspectIcon} aria-hidden />}
              <div>
                <h4 className={s.inspectTitle}>
                  {inspectedVerified
                    ? (inspectTarget.scenarioLabel ? `「${inspectTarget.scenarioLabel}」${tr('模型测试通过')}` : tr('模型测试通过'))
                    : (inspectTarget.scenarioLabel ? `排查「${inspectTarget.scenarioLabel}」出问题的模型` : tr('排查出问题的模型'))}
                </h4>
                <p className={s.inspectMeta}>
                  {inspectedVerified
                    ? `当前定位：${provider?.display_name || inspectTarget.providerName}${inspectedModel ? ` · ${inspectedModel}` : ''} 连接正常，已取消该模型的异常标记。`
                    : `当前定位：${provider?.display_name || inspectTarget.providerName}${inspectedModel ? ` · ${inspectedModel}` : ''}。请在下方高亮行点击「测试」验证，若有问题可直接替换。`}
                </p>
              </div>
            </div>
            {onClearInspect && (
              <div className={s.inspectActions}>
                <IconButton size="sm" label={tr('收起排查提示')} onClick={onClearInspect}>
                  <X />
                </IconButton>
              </div>
            )}
          </div>
          {feedback && inspectedModel && feedback.model === inspectedModel && (
            <Notice role={feedback.success ? 'status' : 'alert'} tone={feedback.success ? 'success' : 'danger'}>
              {feedback.message}
              {!feedback.success && ` ${tr('可在下方直接更换其他可用模型。')}`}
            </Notice>
          )}
          {inspectTarget.scenario && scenarioRoute && onReplaceScenarioModel && configuredProviders.length > 0 && (
            <div className={s.inspectReplace}>
              <span className={s.inspectReplaceLabel}>
                {`快速替换「${inspectTarget.scenarioLabel || scenarioRoute.label}」所用模型：`}
              </span>
              <div className={s.inspectReplaceControls}>
                <Select
                  size="sm"
                  ariaLabel="替换为供应商"
                  disabled={busy || replacingRoute}
                  value={replaceProvider}
                  onValueChange={value => { setReplaceProvider(value); setReplaceModel('__provider_default__') }}
                  options={[
                    { value: '__active__', label: '跟随主用模型' },
                    ...configuredProviders.map(p => ({ value: p.provider_name, label: p.display_name })),
                  ]}
                />
                <Select
                  size="sm"
                  ariaLabel="替换为模型"
                  disabled={busy || replacingRoute || replaceProvider === '__active__'}
                  value={replaceModel}
                  onValueChange={setReplaceModel}
                  options={[
                    { value: '__provider_default__', label: replaceProvider === '__active__' ? tr('跟随主用模型') : tr('连接默认模型') },
                    ...replaceModels.map(m => ({
                      value: m,
                      label: m,
                      ...(replaceProvObj?.model_statuses?.[m]?.status === 'unavailable' ? { hint: tr('不可用') } : {}),
                    })),
                  ]}
                />
                <Button
                  size="sm"
                  variant="secondary"
                  loading={replacingRoute}
                  disabled={busy || replacingRoute || !routeChanged}
                  onClick={() => void applyScenarioReplacement()}
                >
                  {tr('应用替换')}
                </Button>
              </div>
            </div>
          )}
        </section>
      )}
      <div className={s.selfHostPromo}>
        <span className={s.selfHostText}>{tr('作者自建 Sub2 站点自荐：欢迎体验个人搭建的模型聚合中转站')}</span>
        <a
          className={s.selfHostLink}
          href="https://api.xyleisure.site/"
          target="_blank"
          rel="noopener noreferrer"
        >
          <span>api.xyleisure.site</span>
          <ExternalLink size={12} aria-hidden />
        </a>
      </div>
      <div className={s.credentials}>
        {provider && (
          <div className={s.address}>
            <Field
              label="显示名称"
              htmlFor="ai-name"
              error={provider.display_name.trim() && !name.trim() ? tr('显示名称不能为空') : undefined}
            >
              <Input
                id="ai-name"
                value={name}
                maxLength={100}
                disabled={busy}
                placeholder={provider.display_name || url?.host || tr('默认使用服务地址')}
                onChange={event => { setName(event.target.value); setFeedback(null) }}
              />
            </Field>
            <Field label="标识" htmlFor="ai-identifier">
              <Input id="ai-identifier" value={provider.provider_name} disabled readOnly />
            </Field>
          </div>
        )}
        {!provider && (
          <div className={s.presetRow} aria-label={tr('常用服务商预设')}>
            <span className={s.presetLabel}>{tr('快捷预设')}</span>
            {QUICK_PRESETS.map(preset => (
              <button
                key={preset.key}
                type="button"
                className={baseUrl.trim() === preset.url ? `${s.presetChip} ${s.presetChipActive}` : s.presetChip}
                disabled={busy}
                onClick={() => {
                  setProtocol(preset.protocol)
                  setBaseUrl(preset.url)
                  setName(preset.name)
                  setIdentifier(preset.id)
                  if (preset.defaultKey && !key.trim()) setKey(preset.defaultKey)
                  clearDiscovery()
                }}
              >
                {tr(preset.label)}
              </button>
            ))}
          </div>
        )}
        <div className={s.address}>
          <Field label="请求协议" htmlFor="ai-protocol">
            <Select id="ai-protocol" ariaLabel="请求协议" value={protocol} options={PROTOCOLS} disabled={busy}
              onValueChange={value => {
                const next = value as AIProtocol
                if (baseUrl === officialUrl(protocol)) setBaseUrl(officialUrl(next))
                setProtocol(next)
                clearDiscovery()
              }} />
          </Field>
          <Field label="Base URL" htmlFor="ai-base-url"
            hint={isLocalEndpoint ? tr('Docker 部署连接宿主机 Ollama / LM Studio 时，请将 localhost 改为 host.docker.internal 并在 .env 开启 ALLOW_PRIVATE_AI_ENDPOINTS=true。') : undefined}
            error={urlTouched && baseUrl.trim() && !url ? '请输入完整的 HTTP 或 HTTPS 地址' : undefined}>
            <Input id="ai-base-url" type="url" spellCheck={false} autoComplete="off" disabled={busy} value={baseUrl}
              placeholder={officialUrl(protocol)} onBlur={() => setUrlTouched(true)}
              onChange={event => { setBaseUrl(event.target.value); clearDiscovery() }} />
          </Field>
        </div>
        <Field label="API Key" htmlFor="ai-api-key" hint={originChanged ? '服务地址已更换，请输入该地址的 Key。' :
          provider?.requires_key_confirmation ? tr('请重新输入自己的 API Key 以启用此连接。') : undefined}>
          <Input id="ai-api-key" type="password" autoComplete="new-password" spellCheck={false} prefix={<KeyRound />}
            placeholder={savedKey && !originChanged ? `已保存 ${provider?.api_key_masked}，留空沿用` : '输入 API Key'}
            value={key} disabled={busy} onChange={event => { setKey(event.target.value); clearDiscovery() }} />
        </Field>
      </div>
      <ModelCatalog
        providerName={provider?.provider_name}
        catalog={catalog}
        selected={selected}
        onChange={selectModels}
        onFetch={fetchModels}
        onTest={preview}
        canConnect={canConnect}
        busy={busy}
        fetching={action === 'fetch'}
        testing={testId}
        highlightedModel={inspectedVerified ? null : inspectedModel}
        highlightNonce={inspectTarget?.nonce ?? 0}
        modelTestStatus={modelTestStatus}
        modelStatuses={provider?.model_statuses}
        modelLimits={modelLimitsMap}
        onSaveModelLimits={saveModelLimits}
      />
      <div className={s.defaults}>
        {probing && (
          <Button variant="ghost" onClick={() => requestRef.current?.abort()}>取消等待</Button>
        )}
        <div className={s.defaultLine}>
          <Field label={useAsPrimary ? '主用模型' : '连接默认模型'} htmlFor="ai-default-model">
            <Select id="ai-default-model" value={preferred} placeholder="先勾选可用模型" disabled={!selected.length || busy}
              onValueChange={value => { setPreferred(value); setFeedback(null) }}
              options={selected.map(value => {
                const unavailable = modelTestStatus[value] !== 'passed' && (
                  modelTestStatus[value] === 'failed' || provider?.model_statuses?.[value]?.status === 'unavailable'
                )
                return { value, label: value, ...(unavailable ? { hint: tr('不可用') } : {}) }
              })} />
          </Field>
          <div className={s.saveActions}>
            <Button variant="ghost" disabled={busy || !ready} loading={action === 'save'} onClick={() => save(false)}>仅保存</Button>
            <Button variant="primary" icon={<Zap />} disabled={busy || !ready} loading={action === 'verify'} onClick={() => save(true)}>测试并保存</Button>
          </div>
        </div>
        {primary && !provider?.is_active && enabled && (
          <div className={s.primaryChoice}>
            <Checkbox checked={promote} disabled={busy} onCheckedChange={setPromote} label="将此连接设为主用" />
            <span className={s.subtle}>{`当前主用：${primary.display_name} · ${primary.model}`}</span>
          </div>
        )}
        {feedback && (!inspectTarget || !inspectedModel || feedback.model !== inspectedModel) && (
          <Notice role={feedback.success ? 'status' : 'alert'} tone={feedback.success ? 'success' : 'danger'}>
            {feedback.message}{feedback.model && <span className={s.feedbackModel}> · {feedback.model}</span>}
          </Notice>
        )}
      </div>
      {routeOverride && <p className={s.routeHint}>{`主对话已单独指定：${routeOverride}。可在高级设置中切回主用模型。`}</p>}
      <div className={s.advanced}>
        <button type="button" className={s.disclosure} aria-expanded={advanced} aria-controls="ai-advanced" onClick={() => setAdvanced(!advanced)}>
          <SlidersHorizontal aria-hidden /><span>高级设置</span><ChevronDown aria-hidden className={s.chevron} />
        </button>
        {advanced && <div id="ai-advanced" className={s.advancedBody}>
          {provider ? (
            <ConnectionOptions
              provider={provider}
              locked={busy}
              onLock={onLock}
              onSaved={onSaved}
              onDeleted={onDeleted}
            />
          ) : (
            <Group title="连接名称">
              <div className={s.address}>
                <Field label="显示名称" htmlFor="ai-name" optional>
                  <Input id="ai-name" value={name} maxLength={100} disabled={busy} placeholder={url?.host || tr('默认使用服务地址')}
                    onChange={event => setName(event.target.value)} />
                </Field>
                <Field label="标识" htmlFor="ai-identifier" optional>
                  <Input id="ai-identifier" value={identifier} maxLength={50} disabled={busy} placeholder="自动生成" onChange={event => setIdentifier(event.target.value)} />
                </Field>
              </div>
            </Group>
          )}
          {children}
        </div>}
      </div>
    </>
  )
}
