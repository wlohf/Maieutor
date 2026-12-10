import { useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Plus } from 'lucide-react'
import {
  Badge,
  Button,
  Field,
  Input,
  Notice,
  Select,
  SwitchField,
  Textarea,
  toast,
} from '../../../ui'
import {
  getAllProviders,
  getRagSettings,
  getRoutingSettings,
  getSearchSettings,
  notifyAIProvidersUpdated,
  reindexAllRagMaterials,
  testRagEmbedding,
  testSearchSettings,
  updateRagSettings,
  updateRoutingSetting,
  updateSearchSettings,
  type AIProvider,
  type SearchKeyProvider,
  type SearchSettings,
  type WebSearchProvider,
} from '../../../services/aiSettingsApi'
import { AIIssuePanel } from '../../aiIssues/AIIssuePanel'
import { aiIssuesKeyPrefix } from '../../aiIssues/useAIIssues'
import { recoverAIIssue, type AIIssue } from '../../../services/aiIssuesApi'
import { useShell } from '../../../app/shell/shellStore'
import { captureApiSession } from '../../../services/sessionScope'
import { modelFailureMessage, modelRequestError } from '../../../services/modelFailure'
import { getApiErrorMessage } from '../../../services/apiClient'
import { getCoachPrivacy, updateCoachPrivacy } from '../../../services/conversationApi'
import { localeTag, tr, trf } from '../../../i18n'
import { getProviderModels, getSelectableChatProviders } from '../../coach/chatModelOptions'
import { ModelConnection, type InspectedModelIssue } from './ModelConnection'
import { ToolRouterPanel } from './ToolRouterPanel'
import a from './modelConnection.module.css'
import { qk } from '../../../app/queryClient'
import { Group, Row, Rows, settingsStyles as s } from '../SettingsDialog'

const WEB_PROVIDERS: Array<{ value: WebSearchProvider; label: string }> = [
  { value: 'auto', label: '自动' },
  { value: 'random', label: '随机轮换' },
  { value: 'exa', label: 'Exa' },
  { value: 'firecrawl', label: 'Firecrawl' },
  { value: 'parallel', label: 'Parallel' },
  { value: 'tinyfish', label: 'TinyFish' },
  { value: 'tavily', label: 'Tavily' },
  { value: 'ddgs', label: 'DDGS' },
  { value: 'local_fallback', label: 'DuckDuckGo / Bing' },
]

const SEARCH_KEY_PROVIDERS: Array<{ id: SearchKeyProvider; label: string }> = [
  { id: 'tavily', label: 'Tavily' },
  { id: 'exa', label: 'Exa' },
  { id: 'firecrawl', label: 'Firecrawl' },
  { id: 'parallel', label: 'Parallel' },
  { id: 'tinyfish', label: 'TinyFish' },
]

function isSearchKeyProvider(value: WebSearchProvider): value is SearchKeyProvider {
  return SEARCH_KEY_PROVIDERS.some(item => item.id === value)
}

const NEW_CONNECTION = '@new'
const routingKey = ['ai-settings', 'routing'] as const

export function AISection({ focusIssues = false }: { focusIssues?: boolean }) {
  const connectionHeading = useRef<HTMLHeadingElement>(null)
  const qc = useQueryClient()
  const settingsFocus = useShell(st => st.settingsFocus)
  const clearSettingsFocus = useShell(st => st.clearSettingsFocus)
  const providers = useQuery({ queryKey: qk.providers, queryFn: getAllProviders })
  const routing = useQuery({ queryKey: routingKey, queryFn: getRoutingSettings })
  const [editing, setEditing] = useState<string | null>(null)
  const [inspected, setInspected] = useState<InspectedModelIssue | null>(null)
  const [locked, setLocked] = useState(false)
  const [savingRoute, setSavingRoute] = useState<string | null>(null)
  const list = providers.data ?? []
  const configured = getSelectableChatProviders(list).filter(p => !p.requires_key_confirmation)
  const primary = configured.find(p => p.is_active && p.model)
  const fallback = primary ?? configured[0] ?? list.find(p => p.is_active) ?? list[0]
  const current = editing === NEW_CONNECTION ? undefined : list.find(p => p.provider_name === editing) ?? fallback
  const chatRoute = routing.data?.find(r => r.scenario === 'chat_main')
  const pinned = list.find(p => p.provider_name === chatRoute?.provider_name)
  const routeOverride = chatRoute?.provider_name
    ? [pinned?.display_name || chatRoute.provider_name, chatRoute.model || pinned?.model].filter(Boolean).join(' · ')
    : chatRoute?.model || undefined

  function inspectTargetModel(target: {
    issueId?: number | null
    providerName?: string | null
    model?: string | null
    scenario?: string | null
    title?: string | null
    nonce?: number
  }) {
    const route = target.scenario ? routing.data?.find(r => r.scenario === target.scenario) : undefined
    const byExplicit = target.providerName ? list.find(p => p.provider_name === target.providerName) : undefined
    const byRoute = route?.provider_name ? list.find(p => p.provider_name === route.provider_name) : undefined
    const resolvedProvider = byExplicit ?? byRoute ?? primary ?? fallback
    if (!resolvedProvider) {
      connectionHeading.current?.focus()
      return
    }
    const routeModel = route?.model && (!route.provider_name || route.provider_name === resolvedProvider.provider_name)
      ? route.model : null
    const resolvedModel = target.model?.trim() || routeModel || resolvedProvider.model || null
    setEditing(resolvedProvider.provider_name)
    setInspected({
      issueId: target.issueId ?? null,
      providerName: resolvedProvider.provider_name,
      model: resolvedModel,
      scenario: target.scenario ?? null,
      scenarioLabel: route?.label || target.title || '',
      nonce: target.nonce ?? Date.now(),
    })
  }

  async function handleIssueRecovered(issueId: number) {
    const scope = captureApiSession()
    const owner = scope.userId
    if (owner === null) return
    try {
      await recoverAIIssue(owner, scope, issueId)
      const issuesPrefix = aiIssuesKeyPrefix(owner)
      await qc.cancelQueries({ queryKey: issuesPrefix })
      qc.setQueriesData<{ items: AIIssue[]; retry_limit: number }>({ queryKey: issuesPrefix }, data => data && ({
        ...data,
        items: data.items.filter(item => item.id !== issueId),
      }))
      void qc.invalidateQueries({ queryKey: ['notifications', owner] })
      void qc.invalidateQueries({ queryKey: issuesPrefix })
    } catch {
      // Keep the verified UI state; user can still manually retry/dismiss from the issue panel.
    }
  }

  async function handleModelTestPassed(providerName: string, testedModel: string) {
    const scope = captureApiSession()
    const owner = scope.userId
    if (owner === null) return
    const cachedQueries = qc.getQueriesData<{ items: AIIssue[]; retry_limit: number }>({
      queryKey: aiIssuesKeyPrefix(owner),
    })
    const seen = new Set<number>()
    const matches: AIIssue[] = []
    for (const [, cached] of cachedQueries) {
      if (!cached?.items.length) continue
      for (const item of cached.items) {
        if (seen.has(item.id)) continue
        const sameProvider = !item.provider_name || item.provider_name.toLowerCase() === providerName.toLowerCase()
        const sameModel = !item.model_name || item.model_name === testedModel
        if (sameProvider && sameModel) {
          seen.add(item.id)
          matches.push(item)
        }
      }
    }
    for (const item of matches) {
      await handleIssueRecovered(item.id)
    }
  }

  useEffect(() => {
    if (!settingsFocus || !providers.data) return
    if (settingsFocus.scenario && routing.isPending) return
    inspectTargetModel(settingsFocus)
    clearSettingsFocus()
  }, [settingsFocus?.nonce, providers.data, routing.data, routing.isPending])

  function saved(provider: AIProvider) {
    qc.setQueryData<AIProvider[]>(qk.providers, (previous = []) => {
      const others = previous.map(p => p.provider_name === provider.provider_name ? provider
        : provider.is_active && p.is_active ? { ...p, is_active: false } : p)
      return others.some(p => p.provider_name === provider.provider_name) ? others : [...others, provider]
    })
    setEditing(provider.provider_name)
    notifyAIProvidersUpdated({ providerName: provider.provider_name, model: provider.model, availableModels: provider.available_models })
    void qc.invalidateQueries({ queryKey: qk.providers })
    void qc.invalidateQueries({ queryKey: aiIssuesKeyPrefix(captureApiSession().userId) })
  }
  function deleted(name: string) {
    qc.setQueryData<AIProvider[]>(qk.providers, (previous = []) => previous.filter(p => p.provider_name !== name))
    setEditing(null)
    setInspected(cur => (cur?.providerName === name ? null : cur))
    notifyAIProvidersUpdated({ resetChatModel: true })
    void qc.invalidateQueries({ queryKey: qk.providers })
    void qc.invalidateQueries({ queryKey: routingKey })
  }
  async function setRoute(scenario: string, providerName?: string | null, model?: string | null): Promise<boolean> {
    setSavingRoute(scenario)
    try {
      await updateRoutingSetting(scenario, providerName, model)
      await qc.invalidateQueries({ queryKey: routingKey })
      notifyAIProvidersUpdated(scenario === 'chat_main' ? { resetChatModel: true } : undefined)
      return true
    } catch (error) {
      toast.error(getApiErrorMessage(error, '保存失败'))
      return false
    } finally {
      setSavingRoute(null)
    }
  }

  const issuePanel = <AIIssuePanel
    autoFocus={focusIssues}
    checkingDisabled={locked || !providers.data}
    onCheckSettings={providerName => {
      inspectTargetModel({ providerName })
    }}
    onInspectIssue={issue => {
      inspectTargetModel({
        issueId: issue.id,
        providerName: issue.provider_name,
        model: issue.model_name ?? null,
        scenario: issue.operation,
        title: issue.title,
      })
    }}
  />

  if (providers.isPending) return <div className={a.workspace}>{issuePanel}<div className={a.loading} role="status">正在读取模型配置…</div></div>
  if (!providers.data) return <div className={a.workspace}>{issuePanel}<Notice tone="danger" title="没能读取模型配置" actions={
    <Button size="sm" onClick={() => void providers.refetch()}>重试</Button>
  }>{getApiErrorMessage(providers.error, '请确认本地服务已启动')}</Notice></div>

  const connections = list.filter(p => p.api_key_masked)
  const presets = list.filter(p => !p.api_key_masked)
  const choices = (items: AIProvider[]) => items.map(p => ({
    value: p.provider_name, label: p.display_name,
    hint: !p.enabled ? tr('已停用') : p === primary ? tr('主用连接') : p.model || undefined,
  }))
  return (
    <div className={a.workspace}>
      {issuePanel}
      <div className={a.connectionHead}>
        <h3 tabIndex={-1} ref={connectionHeading}>模型连接</h3>
        <div className={a.picker}>
          <Select ariaLabel="模型连接" size="sm" disabled={locked} value={current?.provider_name ?? NEW_CONNECTION} onValueChange={value => { setEditing(value); setInspected(null) }}
            groups={[
              ...(connections.length ? [{ label: '已保存的连接', options: choices(connections) }] : []),
              ...(presets.length ? [{ label: '待配置的连接', options: choices(presets) }] : []),
              ...(!current ? [{ label: '自定义', options: [{ value: NEW_CONNECTION, label: '新连接' }] }] : []),
            ]} />
          {current && <Button size="sm" variant="ghost" icon={<Plus />} disabled={locked} onClick={() => { setEditing(NEW_CONNECTION); setInspected(null) }}>新建</Button>}
        </div>
      </div>
      <ModelConnection
        key={current?.provider_name ?? NEW_CONNECTION}
        provider={current}
        primary={primary}
        locked={locked}
        onLock={setLocked}
        onSaved={saved}
        onDeleted={deleted}
        routeOverride={routeOverride}
        inspectTarget={inspected && current?.provider_name === inspected.providerName ? inspected : null}
        onClearInspect={() => setInspected(null)}
        onIssueRecovered={handleIssueRecovered}
        onModelTestPassed={handleModelTestPassed}
        onAvailabilityChanged={() => {
          void qc.invalidateQueries({ queryKey: qk.providers })
          notifyAIProvidersUpdated()
        }}
        scenarioRoute={inspected?.scenario ? routing.data?.find(r => r.scenario === inspected.scenario) : undefined}
        configuredProviders={configured}
        onReplaceScenarioModel={setRoute}
      >
        <Group title="按场景指定模型" desc="各场景默认跟随主用模型，可为个别任务单独指定。">
          {routing.isError && <Notice tone="warning" actions={<Button size="sm" onClick={() => void routing.refetch()}>重试</Button>}>未能读取场景路由</Notice>}
          <Rows>
            {(routing.data ?? []).map(r => {
              const prov = list.find(p => p.provider_name === r.provider_name)
              const models = [...new Set([...(prov ? getProviderModels(prov) : []), ...(r.model ? [r.model] : [])])]
              const options = r.provider_name && !configured.some(p => p.provider_name === r.provider_name)
                ? [{ value: r.provider_name, label: prov?.display_name || r.provider_name, disabled: true }] : []
              return (
                <div key={r.scenario} className={s.routeRow}>
                  <span className={s.routeLabel}>{r.label}</span>
                  <Select size="sm" ariaLabel={`${r.label}使用的供应商`} disabled={savingRoute !== null}
                    value={r.provider_name ?? '__active__'}
                    onValueChange={value => void setRoute(r.scenario, value === '__active__' ? null : value, null)}
                    options={[{ value: '__active__', label: '跟随主用模型' }, ...options, ...configured.map(p => ({ value: p.provider_name, label: p.display_name }))]} />
                  <Select size="sm" ariaLabel={`${r.label}使用的模型`} disabled={(!r.provider_name && !r.model) || savingRoute !== null}
                    value={r.model ?? '__provider_default__'}
                    onValueChange={value => void setRoute(r.scenario, r.provider_name, value === '__provider_default__' ? null : value)}
                    options={[
                      { value: '__provider_default__', label: r.provider_name ? tr('连接默认模型') : tr('跟随主用模型') },
                      ...models.map(m => ({
                        value: m,
                        label: m,
                        ...(prov?.model_statuses?.[m]?.status === 'unavailable' ? { hint: tr('不可用') } : {}),
                      })),
                    ]} />
                  {r.scenario === 'vision_fallback' && (
                    <p className={s.routeHint}>
                      当主对话模型不支持识图（如纯文本 DeepSeek）时自动调用；未自定义时默认优先尝试使用 gpt-6.2-sol，若不可用则如实提示且不编造图片内容。
                    </p>
                  )}
                  {r.scenario === 'pdf_ocr' && (
                    <p className={s.routeHint}>
                      用于扫描版 PDF 懒识别与公式转 Markdown；未单独指定时优先复用主对话视觉模型，主模型为纯文本时自动回落到识图兜底模型。
                    </p>
                  )}
                </div>
              )
            })}
          </Rows>
        </Group>
        <CoachToolPrivacyGroup />
        <ToolRouterPanel />
        <WebSearchGroup />
        <RagGroup />
      </ModelConnection>
    </div>
  )
}

/* ---------------------------------------------------------------------------
   Coach recall and bounded tools
--------------------------------------------------------------------------- */
function CoachToolPrivacyGroup() {
  const english = localeTag() === 'en-US'
  const client = useQueryClient()
  const query = useQuery({ queryKey: ['coach', 'privacy'], queryFn: getCoachPrivacy })
  const [enabled, setEnabled] = useState(true)
  const [rounds, setRounds] = useState('30')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    if (!query.data) return
    setEnabled(query.data.cross_conversation_enabled)
    setRounds(String(query.data.max_tool_rounds))
  }, [query.data])

  const save = async (nextEnabled = enabled, nextRounds = rounds) => {
    const count = Number(nextRounds)
    if (!Number.isInteger(count) || count < 1 || count > 30) {
      toast.warning(english ? 'Tool rounds must be between 1 and 30' : '工具轮数需为 1–30 的整数')
      return
    }
    setBusy(true)
    try {
      await updateCoachPrivacy({ cross_conversation_enabled: nextEnabled, max_tool_rounds: count })
      await client.invalidateQueries({ queryKey: ['coach', 'privacy'] })
      toast.success(english ? 'Coach preferences saved' : '教练设置已保存')
    } catch (error) {
      toast.error(getApiErrorMessage(error, english ? 'Failed to save' : '保存失败'))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Group
      title={english ? 'Coach memory and tools' : '教练记忆与工具'}
      desc={english
        ? 'Control cross-chat recall and tool steps. Context is summarized near 80% usage; your source messages remain saved.'
        : '控制跨对话引用和工具查询轮数。上下文使用到约 80% 会整理较早内容，原始聊天记录仍保留。'}
    >
      <Rows>
        <div className={s.row}>
          <div className={s.rowText} style={{ flex: 1 }}>
            <SwitchField
              label={english ? 'Let the coach refer to my other conversations' : '允许教练参考我的其他对话'}
              description={english ? 'On by default. Disable to limit reads to this conversation.' : '默认开启。关闭后，跨对话搜索和原文读取都会被服务端限制。'}
              checked={enabled}
              disabled={busy || query.isLoading}
              onCheckedChange={v => { setEnabled(v); void save(v, rounds) }}
            />
          </div>
        </div>
        <Row label={english ? 'Maximum tool rounds' : '单轮最多工具查询次数'}
          hint={english ? '1–30 rounds, default 30. Final response is tool-free.' : '1–30，默认 30。触达上限后直接回答，不再调用工具。'}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <Input inputMode="numeric" value={rounds} onChange={e => setRounds(e.target.value)}
              aria-label={english ? 'Tool rounds' : '工具查询轮数'} style={{ width: 100 }} />
            <Button variant="ghost" size="sm" loading={busy} onClick={() => void save()}>
              {english ? 'Save' : '保存'}
            </Button>
          </div>
        </Row>
        <Row label={english ? 'Default context budget' : '上下文默认上限'}
          hint={english ? 'Uses official model windows by default (GPT 500k, Gemini/DeepSeek V4 1M); unknown models fall back to 258k.' : '默认按模型配置生效（GPT 500K，Gemini / DeepSeek V4 1M），未知模型回退 258K；可在上方模型列表展开单独调整。'}>
          <span>{english ? 'By model' : '按模型默认'}</span>
        </Row>
        <Row label={english ? 'Default output ceiling' : '输出默认上限'}
          hint={english ? 'Uses official model output ceilings by default (GPT 128k, Gemini 64k, DeepSeek V4 384k); capped by remaining window.' : '默认按模型配置生效（GPT 128K，Gemini 64K，DeepSeek V4 384K），受剩余窗口与服务商限制约束。'}>
          <span>{english ? 'By model' : '按模型默认'}</span>
        </Row>
      </Rows>
    </Group>
  )
}

/* ---------------------------------------------------------------------------
   Web search
--------------------------------------------------------------------------- */
function WebSearchGroup() {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['ai-settings', 'search'], queryFn: getSearchSettings })
  const [draft, setDraft] = useState<Partial<SearchSettings>>({})
  const [keyDrafts, setKeyDrafts] = useState<Partial<Record<SearchKeyProvider, string>>>({})
  const [clearedProviders, setClearedProviders] = useState<Partial<Record<SearchKeyProvider, boolean>>>({})
  const [selectedKeyProvider, setSelectedKeyProvider] = useState<SearchKeyProvider>('tavily')
  const [busy, setBusy] = useState<'save' | 'test' | null>(null)
  const [testMsg, setTestMsg] = useState<{ ok: boolean; text: string } | null>(null)
  const cur = useMemo(() => ({ ...(q.data ?? {}), ...draft }) as SearchSettings, [q.data, draft])
  if (!q.data) return null

  const set = (p: Partial<SearchSettings>) => setDraft(d => ({ ...d, ...p }))
  const showKeyEditor = cur.provider !== 'ddgs' && cur.provider !== 'local_fallback'
  const activeKeyProvider: SearchKeyProvider = isSearchKeyProvider(cur.provider) ? cur.provider : selectedKeyProvider
  const activeProviderLabel = SEARCH_KEY_PROVIDERS.find(item => item.id === activeKeyProvider)?.label ?? 'Tavily'

  const getSavedMaskedList = (pid: SearchKeyProvider): string[] => {
    if (clearedProviders[pid]) return []
    const fromMap = q.data?.provider_api_keys_masked?.[pid]
    if (Array.isArray(fromMap)) return fromMap
    if (pid === 'tavily' && q.data?.tavily_api_key_masked) return [q.data.tavily_api_key_masked]
    return []
  }

  const buildPendingKeyPatch = (): Partial<Record<SearchKeyProvider, string>> => {
    const out: Partial<Record<SearchKeyProvider, string>> = {}
    for (const item of SEARCH_KEY_PROVIDERS) {
      const pid = item.id
      if (clearedProviders[pid]) {
        out[pid] = ''
      } else if (typeof keyDrafts[pid] === 'string' && keyDrafts[pid]!.trim()) {
        out[pid] = keyDrafts[pid]!.trim()
      }
    }
    return out
  }

  const pendingKeys = buildPendingKeyPatch()
  const hasChanges = Object.keys(draft).length > 0 || Object.keys(pendingKeys).length > 0

  const save = async () => {
    setBusy('save')
    try {
      const payload = {
        ...draft,
        fallback_enabled: true,
        ...(Object.keys(pendingKeys).length > 0 ? { provider_api_keys: pendingKeys } : {}),
      }
      await updateSearchSettings(payload)
      setDraft({})
      setKeyDrafts({})
      setClearedProviders({})
      await qc.invalidateQueries({ queryKey: ['ai-settings', 'search'] })
      toast.success('联网搜索设置已保存')
    } catch (e) {
      toast.error(getApiErrorMessage(e, '保存失败'))
    } finally {
      setBusy(null)
    }
  }

  const test = async () => {
    setBusy('test')
    try {
      const r = await testSearchSettings({
        provider: cur.provider,
        ...(Object.keys(pendingKeys).length > 0 ? { provider_api_keys: pendingKeys } : {}),
      })
      setTestMsg({
        ok: r.success,
        text: r.success
          ? (r.provider
            ? trf('连接测试通过（{0}，返回 {1} 条结果）。', [r.provider, r.result_count])
            : tr('连接测试通过。'))
          : modelFailureMessage(r.code, r.message, r.upstream_status),
      })
    } catch (e) {
      setTestMsg({ ok: false, text: modelRequestError(e) })
    } finally {
      setBusy(null)
    }
  }

  const activeSavedMasked = getSavedMaskedList(activeKeyProvider)
  const keyHint = clearedProviders[activeKeyProvider]
    ? tr('保存后将清空该引擎已保存的 Key。')
    : activeSavedMasked.length > 0
      ? trf('已保存 {0} 个 Key（{1}）。留空表示不修改；填写多行将在额度用尽时自动轮转下一个。', [
          activeSavedMasked.length,
          activeSavedMasked.slice(0, 2).join('、') + (activeSavedMasked.length > 2 ? '…' : ''),
        ])
      : tr('选填，每行一个 Key；支持填入多个 Key，额度用尽时自动切换下一个。')

  return (
    <Group title="联网搜索" desc="是否搜索及检索次数由模型自主判断，发生搜索时才会调用外部服务。">
      <Rows>
        <div className={s.row}>
          <div className={s.rowText} style={{ flex: 1 }}>
            <SwitchField label="允许教练联网搜索" description="默认开启。关闭后教练不会发起任何网页搜索。" checked={cur.coach_web_search_enabled} onCheckedChange={v => set({ coach_web_search_enabled: v })} />
          </div>
        </div>
        <Row label="搜索引擎">
          <div className={a.searchMode}>
            <Select ariaLabel="搜索引擎" value={cur.provider} onValueChange={v => set({ provider: v as WebSearchProvider })} options={WEB_PROVIDERS} />
          </div>
        </Row>
        {showKeyEditor && (
          <div className={s.row}>
            <div className={s.stack} style={{ flex: 1 }}>
              {!isSearchKeyProvider(cur.provider) && (
                <div className={a.searchKeyBar}>
                  <div className={a.searchKeyTabs} role="tablist" aria-label={tr('选择要配置 Key 的搜索引擎')}>
                    {SEARCH_KEY_PROVIDERS.map(item => {
                      const count = getSavedMaskedList(item.id).length
                      const isActive = activeKeyProvider === item.id
                      return (
                        <button
                          key={item.id}
                          type="button"
                          role="tab"
                          aria-selected={isActive}
                          className={isActive ? `${a.presetChip} ${a.presetChipActive}` : a.presetChip}
                          onClick={() => setSelectedKeyProvider(item.id)}
                        >
                          {count > 0 ? `${item.label} · ${count}` : item.label}
                        </button>
                      )
                    })}
                  </div>
                </div>
              )}
              <Field
                label={`${activeProviderLabel} API Key`}
                htmlFor="search-provider-keys"
                optional
                hint={keyHint}
              >
                <Textarea
                  id="search-provider-keys"
                  rows={3}
                  spellCheck={false}
                  autoComplete="off"
                  className={a.searchKeyArea}
                  placeholder={tr('每行填入一个 Key，支持多 Key 轮转（选填）')}
                  value={keyDrafts[activeKeyProvider] ?? ''}
                  onChange={e => {
                    const value = e.target.value
                    setClearedProviders(prev => {
                      if (!prev[activeKeyProvider]) return prev
                      const next = { ...prev }
                      delete next[activeKeyProvider]
                      return next
                    })
                    setKeyDrafts(prev => ({ ...prev, [activeKeyProvider]: value }))
                  }}
                />
              </Field>
              {activeSavedMasked.length > 0 && (
                <div>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => {
                      setKeyDrafts(prev => ({ ...prev, [activeKeyProvider]: '' }))
                      setClearedProviders(prev => ({ ...prev, [activeKeyProvider]: true }))
                    }}
                  >
                    {tr('清空已保存的 Key')}
                  </Button>
                </div>
              )}
            </div>
          </div>
        )}
      </Rows>
      {testMsg && (
        <Notice tone={testMsg.ok ? 'success' : 'danger'} className={s.testResult} role="status">
          {testMsg.text}
        </Notice>
      )}
      <div className={s.actions} style={{ marginTop: 12 }}>
        <Button variant="primary" loading={busy === 'save'} disabled={!hasChanges} onClick={() => void save()}>
          保存联网设置
        </Button>
        <Button loading={busy === 'test'} onClick={() => void test()}>
          测试搜索
        </Button>
      </div>
    </Group>
  )
}

/* ---------------------------------------------------------------------------
   RAG embedding
--------------------------------------------------------------------------- */
function RagGroup() {
  const q = useQuery({ queryKey: ['rag', 'settings'], queryFn: getRagSettings, retry: false })
  const qc = useQueryClient()
  const [key, setKey] = useState('')
  const [url, setUrl] = useState('')
  const [model, setModel] = useState('')
  const [autoVectorize, setAutoVectorize] = useState(true)
  const [busy, setBusy] = useState<'save' | 'test' | 'reindex' | 'toggle' | null>(null)
  useEffect(() => {
    if (!q.data) return
    setUrl(q.data.base_url)
    setModel(q.data.model)
  }, [q.data?.base_url, q.data?.model])
  useEffect(() => {
    if (!q.data) return
    setAutoVectorize(q.data.auto_vectorize ?? true)
  }, [q.data?.auto_vectorize])
  if (q.isError || !q.data) return null
  const d = q.data
  const summary = d.projection_summary
  const toggleAutoVectorize = async (next: boolean) => {
    setAutoVectorize(next)
    setBusy('toggle')
    try {
      await updateRagSettings({ auto_vectorize: next })
      toast.success(next ? '已开启自动向量化' : '已关闭自动向量化')
      await qc.invalidateQueries({ queryKey: ['rag', 'settings'] })
    } catch (e) {
      setAutoVectorize(!next)
      toast.error(getApiErrorMessage(e, '操作失败'))
    } finally {
      setBusy(null)
    }
  }
  const run = async (kind: 'save' | 'test' | 'reindex') => {
    setBusy(kind)
    try {
      if (kind === 'save') {
        const r = await updateRagSettings({
          ...(key.trim() ? { api_key: key.trim() } : {}),
          base_url: url.trim(),
          model: model.trim(),
          auto_vectorize: autoVectorize,
        })
        setKey('')
        toast.success(r.message || '检索设置已保存', r.requires_reindex ? { description: '嵌入模型变了，建议重建索引。' } : undefined)
      } else if (kind === 'test') {
        const r = await testRagEmbedding({
          ...(key.trim() ? { api_key: key.trim() } : {}),
          ...(url.trim() ? { base_url: url.trim() } : {}),
          ...(model.trim() ? { model: model.trim() } : {}),
        })
        if (r.success) toast.success(r.message || tr('连接测试通过。'))
        else toast.error(modelFailureMessage(r.code, r.message, r.upstream_status))
      } else {
        const hasPendingChanges = Boolean(
          key.trim() || url.trim() !== (d.base_url || '') || model.trim() !== (d.model || ''),
        )
        if (hasPendingChanges) {
          await updateRagSettings({
            ...(key.trim() ? { api_key: key.trim() } : {}),
            base_url: url.trim(),
            model: model.trim(),
            auto_vectorize: autoVectorize,
          })
          setKey('')
        }
        const r = await reindexAllRagMaterials()
        const firstErr = r.failures?.find(item => item.error)?.error || undefined
        if ((r.failed ?? 0) > 0) {
          toast.error(r.message || `重建完成，但有 ${r.failed} 份资料失败`, firstErr ? { description: firstErr } : undefined)
        } else if ((r.degraded ?? 0) > 0) {
          toast.warning(r.message || `已重建 ${r.materials_indexed} 份资料，${r.degraded} 份仍为关键词检索`)
        } else {
          toast.success(r.message || `已重建 ${r.materials_indexed} 份资料的索引`)
        }
      }
      await qc.invalidateQueries({ queryKey: ['rag', 'settings'] })
    } catch (e) {
      toast.error(kind === 'test' ? modelRequestError(e) : getApiErrorMessage(e, '操作失败'))
    } finally {
      setBusy(null)
    }
  }
  return (
    <Group title="资料检索（Embedding）" desc="用于语义检索你上传的资料。没有配置或服务不可用时，会自动退回关键词检索，不影响使用。">
      <Rows>
        <Row
          label={d.fallback_active ? '当前使用关键词检索' : d.embedding_enabled ? '语义检索已启用' : '未启用语义检索'}
          hint={summary ? `已索引 ${summary.ready}/${summary.total} 份资料 · ${d.total_chunks} 个片段${summary.failed ? ` · ${summary.failed} 份失败` : ''}` : `${d.total_chunks} 个片段`}
        >
          <Badge tone={d.fallback_active ? 'warning' : d.embedding_enabled ? 'success' : 'neutral'}>{d.fallback_active ? '关键词回退' : d.embedding_enabled ? '正常' : '未配置'}</Badge>
        </Row>
        <div className={s.row}>
          <div className={s.rowText} style={{ flex: 1 }}>
            <SwitchField
              label="允许导入时自动向量化"
              description="默认开启。关闭后导入的资料仍会自动切片并保留关键词检索，不再自动调用 Embedding。"
              checked={autoVectorize}
              disabled={busy !== null}
              onCheckedChange={v => void toggleAutoVectorize(v)}
            />
          </div>
        </div>
        <div className={s.row}>
          <div className={s.stack} style={{ flex: 1 }}>
            <Field label="Embedding API Key" htmlFor="rag-key" optional hint={d.api_key_masked ? `已保存：${d.api_key_masked}` : undefined}>
              <Input id="rag-key" type="password" autoComplete="off" value={key} onChange={e => setKey(e.target.value)} />
            </Field>
            <div className={s.grid2}>
              <Field label="Base URL" htmlFor="rag-url">
                <Input id="rag-url" value={url} onChange={e => setUrl(e.target.value)} />
              </Field>
              <Field label="模型" htmlFor="rag-model">
                <Input id="rag-model" value={model} onChange={e => setModel(e.target.value)} />
              </Field>
            </div>
          </div>
        </div>
      </Rows>
      <div className={s.actions} style={{ marginTop: 12 }}>
        <Button variant="primary" loading={busy === 'save'} onClick={() => void run('save')}>
          保存
        </Button>
        <Button loading={busy === 'test'} onClick={() => void run('test')}>
          测试连接
        </Button>
        <Button variant="ghost" loading={busy === 'reindex'} onClick={() => void run('reindex')}>
          重建全部索引
        </Button>
      </div>
    </Group>
  )
}
