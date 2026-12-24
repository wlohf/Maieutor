import { useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, ChevronDown } from 'lucide-react'
import { Button, Field, Input, Notice, Select, toast } from '../../ui'
import { ApiRequestError, getApiErrorMessage } from '../../services/apiClient'
import { modelRequestError } from '../../services/modelFailure'
import { getPublicSystemConfig } from '../../services/systemApi'
import { getDesktopBridge } from '../../services/desktopBridge'
import { tr } from '../../i18n'
import { quickConnectAI, updateProvider, notifyAIProvidersUpdated, type QuickConnectResult } from '../../services/aiSettingsApi'
import { qk } from '../../app/queryClient'
import s from './onboarding.module.css'

const AUTO_PROVIDER = '__auto__'

const PROVIDERS = [
  ['openai', 'OpenAI'], ['claude', 'Anthropic'], ['openrouter', 'OpenRouter'],
  ['deepseek', 'DeepSeek'], ['qwen', '通义千问'], ['gemini', 'Google Gemini'],
  ['groq', 'Groq'], ['xai', 'xAI'],
] as const

export function ConnectAIPanel({ onConnected, onSkip, initialBaseUrl = '' }: {
  onConnected?: (provider: QuickConnectResult) => void
  onSkip?: () => void
  initialBaseUrl?: string
}) {
  const [apiKey, setApiKey] = useState('')
  const [baseUrl, setBaseUrl] = useState(initialBaseUrl)
  const [providerHint, setProviderHint] = useState('')
  const [manualModel, setManualModel] = useState('')
  const [advanced, setAdvanced] = useState(!!initialBaseUrl)
  const [connecting, setConnecting] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [result, setResult] = useState<QuickConnectResult | null>(null)
  const [model, setModel] = useState('')
  const [error, setError] = useState('')
  const [showProviderChoice, setShowProviderChoice] = useState(false)
  const [showMcp, setShowMcp] = useState(false)
  const showAdvanced = advanced || showProviderChoice
  const guide = useQuery({ queryKey: ['public', 'system-config'], queryFn: getPublicSystemConfig, staleTime: 60_000 })
  const qc = useQueryClient()
  const revision = useRef(0)
  const clientSessionId = useRef(
    typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID()
      : `qc-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`,
  )
  const requestConnection = () => setAttempt(value => value + 1)
  const handleKeyPaste = (event: React.ClipboardEvent<HTMLInputElement>) => {
    if (showAdvanced) return
    const pasted = event.clipboardData?.getData('text')?.trim() ?? ''
    if (/^(?:sk-ant-|AIza|gsk_|xai-)/.test(pasted)) {
      requestConnection()
    }
  }
  const providerOptions = useMemo(
    () => [
      { value: AUTO_PROVIDER, label: '自动识别' },
      ...PROVIDERS.map(([id, label]) => ({ value: id, label })),
    ],
    [],
  )
  const modelOptions = useMemo(
    () => Array.from(new Set([model, ...(result?.models ?? [])])).filter(Boolean).map(name => ({ value: name, label: name })),
    [model, result?.models],
  )

  useEffect(() => {
    if (!attempt || result) return
    setConnecting(false)
    if (apiKey.trim().length < 12) {
      setError(apiKey.trim() ? tr('Key 太短，请检查是否粘贴完整。') : '')
      return
    }
    const current = ++revision.current
    const controller = new AbortController()
    const timer = setTimeout(async () => {
      setConnecting(true)
      setError('')
      try {
        const connected = await quickConnectAI({
          api_key: apiKey.trim(), base_url: baseUrl.trim() || undefined,
          provider_hint: providerHint || undefined,
          model: manualModel.trim() || undefined,
          client_session_id: clientSessionId.current,
          attempt: current,
        }, controller.signal)
        if (current !== revision.current) return
        setResult(connected)
        setModel(connected.model)
        setApiKey('')
        setShowProviderChoice(false)
        void qc.invalidateQueries({ queryKey: qk.providers })
        notifyAIProvidersUpdated({ providerName: connected.provider_name, model: connected.model, resetChatModel: true })
      } catch (reason) {
        if (current !== revision.current) return
        if (
          reason instanceof ApiRequestError &&
          (reason.code === 'unknown_provider' || reason.code === 'model_required')
        ) {
          setShowProviderChoice(true)
        }
        setError(modelRequestError(reason))
      } finally {
        if (current === revision.current) setConnecting(false)
      }
    }, 600)
    return () => { clearTimeout(timer); revision.current++; controller.abort() }
  }, [apiKey, baseUrl, providerHint, manualModel, qc, result, attempt])

  const chooseModel = async (chosen: string) => {
    if (!result || !chosen || chosen === model) return
    try {
      await updateProvider(result.provider_name, { model: chosen })
      setModel(chosen)
      setResult(current => current ? { ...current, model: chosen } : null)
      await qc.invalidateQueries({ queryKey: qk.providers })
      notifyAIProvidersUpdated({ providerName: result.provider_name, model: chosen, resetChatModel: true })
    } catch (reason) {
      toast.error(getApiErrorMessage(reason, '切换模型失败'))
    }
  }

  const configured = guide.data
  const isDesktop = Boolean(getDesktopBridge())
  return (
    <section aria-label="连接 AI" className={s.connectPanel}>
      <div className={s.connectHead}>
        <strong className={s.connectTitle}>先连上一个 AI</strong>
        <p className={s.connectLead}>
          {isDesktop
            ? 'Key 仅加密保存在你本机。支持 OpenAI / Anthropic / Gemini 或本机 Ollama / LM Studio，对话和蒸馏可能消耗对应额度。'
            : 'Key 在服务端加密保存。对话、备课和课后整理可能调用你的模型并消耗额度。'}
        </p>
      </div>
      {!result ? (
        <>
          <Input
            id="connect-ai-api-key"
            aria-label="粘贴 API Key"
            type="password"
            size="lg"
            autoComplete="off"
            invalid={Boolean(error)}
            value={apiKey}
            onPaste={handleKeyPaste}
            onChange={event => { setApiKey(event.target.value); setError('') }}
            placeholder="粘贴 API Key（使用中转站请先展开下方高级选项）"
          />
          <div className={s.connectActionRow}>
            <Button
              variant="primary"
              size="sm"
              disabled={connecting || !apiKey.trim()}
              onClick={requestConnection}
            >
              {connecting ? '连接中…' : '手动连接'}
            </Button>
          </div>
          <button
            type="button"
            className={s.connectDisclosure}
            aria-expanded={showAdvanced}
            onClick={() => setAdvanced(value => !value)}
          >
            <ChevronDown
              size={14}
              className={s.connectChevron}
              data-open={showAdvanced || undefined}
              aria-hidden="true"
            />
            <span>高级：中转 Base URL / 供应商 / 手填模型 ID</span>
          </button>
          {showAdvanced && (
            <div className={s.connectAdvanced}>
              <Input
                id="connect-ai-base-url"
                aria-label="自定义 Base URL"
                placeholder="Base URL（可选，例如 https://example.com/v1）"
                value={baseUrl}
                onChange={event => { setBaseUrl(event.target.value); setAttempt(0); setError('') }}
              />
              <Select
                id="connect-ai-provider"
                ariaLabel="供应商"
                value={providerHint || AUTO_PROVIDER}
                onValueChange={value => {
                  setProviderHint(value === AUTO_PROVIDER ? '' : value)
                  setAttempt(0)
                  setError('')
                }}
                options={providerOptions}
              />
              <Input
                id="connect-ai-model-id"
                aria-label="模型 ID"
                placeholder="模型 ID（可选，列表为空或无 /models 接口时填写，如 gpt-4o-mini）"
                value={manualModel}
                onChange={event => { setManualModel(event.target.value); setAttempt(0); setError('') }}
              />
            </div>
          )}
          {error ? (
            <Notice tone="danger" role="alert">
              {error}
            </Notice>
          ) : (
            <div role="status" aria-live="polite" className={s.connectStatus}>
              {connecting ? '正在识别供应商、验证连接并获取模型…' : '粘贴 Key 后自动连接，无需手动保存。'}
            </div>
          )}
        </>
      ) : (
        <>
          <Notice tone="success" role="status" icon={<Check />}>
            <div className={s.connectChecks}>
              <span className={s.connectCheckItem}>
                已识别为 {result.display_name}
              </span>
              <span className={s.connectCheckItem}>
                <Check size={14} className={s.connectCheckIcon} aria-hidden="true" />
                连接成功
              </span>
              <span className={s.connectCheckItem}>
                <Check size={14} className={s.connectCheckIcon} aria-hidden="true" />
                找到 {result.models.length} 个模型
              </span>
            </div>
          </Notice>
          <Field label="默认模型（可更换）" htmlFor="connect-ai-model">
            <Select
              id="connect-ai-model"
              ariaLabel="默认聊天模型"
              value={model}
              onValueChange={value => void chooseModel(value)}
              options={modelOptions}
            />
          </Field>
          <Button variant="primary" onClick={() => onConnected?.({ ...result, model })}>
            完成，问教练第一个问题
          </Button>
        </>
      )}
      <div className={s.connectLinks}>
        {!isDesktop && (
          <button type="button" className={s.connectTextBtn} onClick={() => setShowMcp(value => !value)}>
            我主要在 ChatGPT 里学（不需要 Key）
          </button>
        )}
        {onSkip && (
          <button type="button" className={s.connectTextBtn} onClick={onSkip}>
            先跳过
          </button>
        )}
      </div>
      {configured?.community_group_text && (
        <p className={s.connectNote}>交流群：{configured.community_group_text}</p>
      )}
      {showMcp && (
        <Notice tone="ink">
          <div className={s.connectMcpBody}>
            <span>
              ① 获取启问的 MCP 公网地址；② 在 ChatGPT 插件/连接器中添加地址；③ 授权后直接在 ChatGPT 里使用启问，无需另配模型 Key。
            </span>
            {configured?.mcp_public_url?.startsWith('https://') && (
              <Button
                size="sm"
                variant="secondary"
                onClick={() => void navigator.clipboard?.writeText(configured.mcp_public_url || '')}
              >
                一键复制 MCP 地址
              </Button>
            )}
          </div>
        </Notice>
      )}
    </section>
  )
}
