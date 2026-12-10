import { forwardRef, useCallback, useEffect, useId, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  ArrowUp,
  AtSign,
  Check,
  ChevronDown,
  ChevronRight,
  CornerDownRight,
  Globe,
  ImagePlus,
  ListPlus,
  MessageSquareQuote,
  Pencil,
  Play,
  Square,
  X,
} from 'lucide-react'
import { IconButton, LiquidSlider, Popover, PopoverClose, toast } from '../../ui'
import { tr } from '../../i18n'
import { getAllProviders, AI_PROVIDERS_UPDATED_EVENT, type AIProvidersUpdatedDetail } from '../../services/aiSettingsApi'
import { getChatSkills } from '../../services/chatSkillsApi'
import {
  CHAT_MODEL_CHANGE_EVENT,
  CHAT_REASONING_EFFORT_CHANGE_EVENT,
  CHAT_WEB_SEARCH_STORAGE_KEY,
  REASONING_EFFORT_OPTIONS,
  getProviderModels,
  getSelectableChatProviders,
  indexToReasoningEffort,
  isModelUnavailable,
  parseChatModelOverride,
  readStoredChatModelOverride,
  readStoredChatWebSearch,
  readStoredReasoningEffortIndex,
  writeStoredChatModelOverride,
  writeStoredReasoningEffortIndex,
  type ReasoningEffort,
} from './chatModelOptions'
import { qk } from '../../app/queryClient'
import { useShell } from '../../app/shell/shellStore'
import s from './coach.module.css'

const HIDDEN_METHOD_SKILL_IDS = new Set([
  'review', 'plan', 'mindmap', 'diagram', 'deepread', 'feynman', 'socratic', 'compare', 'quiz',
])

const CHAT_SKILLS = [
  { id: 'roadmap', command: '/roadmap', name: '路线规划', description: '导入已有方案或与教练协作规划' },
  { id: 'review', command: '/review', name: '复习规划', description: '根据到期记录规划复习' },
  { id: 'plan', command: '/plan', name: '每日计划', description: '根据时间预算安排下一步' },
  { id: 'mindmap', command: '/mindmap', name: '思维导图', description: '将主题拆解为可渲染的层级思维导图' },
  { id: 'diagram', command: '/diagram', name: '原理图解', description: '绘制流程图、架构图或图文卡片' },
  { id: 'deepread', command: '/deepread', name: '原文精读', description: '拆解原文论点、假设、术语与逻辑链' },
  { id: 'feynman', command: '/feynman', name: '费曼检验', description: '用白话复述原理并揪出模糊跳步' },
  { id: 'socratic', command: '/socratic', name: '苏格拉底追问', description: '用最小脚手架问题引导自己推导' },
  { id: 'compare', command: '/compare', name: '概念对比', description: '对比易混概念的差异与适用场景' },
  { id: 'quiz', command: '/quiz', name: '递进自测', description: '出 3 道递进检验题并独立作答纠错' },
] as const

function composerDraftKey(userId: number | undefined, conversationId: number | null | undefined, compact?: boolean): string {
  const scope = userId != null ? `u${userId}` : 'anon'
  const conv = conversationId != null ? `c${conversationId}` : 'new'
  return `mx_composer_draft:${scope}:${compact ? 'quick' : 'main'}:${conv}`
}

function readComposerDraft(key: string): string {
  try {
    return localStorage.getItem(key) ?? ''
  } catch {
    return ''
  }
}

function writeComposerDraft(key: string, value: string): void {
  try {
    if (value) localStorage.setItem(key, value)
    else localStorage.removeItem(key)
  } catch {
    /* ignore storage errors */
  }
}

const MAX_IMAGE_BYTES = 5 * 1024 * 1024
// Formats every supported model provider accepts; the server checks the bytes too.
const IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/gif', 'image/webp']

export interface ComposerSubmit {
  text: string
  images: string[]
  providerName?: string
  model?: string
  reasoningEffort?: ReasoningEffort
  webSearch: boolean
  skillId?: string
}

export interface ComposerQueueItem {
  id: string
  text: string
  images?: string[]
}

export interface ComposerReplyQuote {
  id: string
  excerpt: string
  comment: string
}

export interface ComposerHandle {
  fill: (text: string) => void
  attachImages?: (dataUrls: string[]) => void
  appendDraft: (fragment: string, sourceId: string) => boolean
  focus: () => void
}

export const Composer = forwardRef<
  ComposerHandle,
  {
    busy: boolean
    streaming: boolean
    onSubmit: (v: ComposerSubmit) => Promise<boolean> | boolean
    onStop: () => void
    queue?: ComposerQueueItem[]
    queuePaused?: boolean
    onEnqueue?: (v: ComposerSubmit) => boolean
    onSteer?: (v: ComposerSubmit) => Promise<boolean> | boolean
    onSteerQueued?: (id: string) => void
    onPromoteQueued?: (id: string) => void
    onRemoveQueued?: (id: string) => void
    onResumeQueue?: () => void
    onClearQueue?: () => void
    quotes?: ComposerReplyQuote[]
    focusQuote?: { id: string; nonce: number } | null
    onUpdateQuoteComment?: (id: string, comment: string) => void
    onRemoveQuote?: (id: string) => void
    onClearQuotes?: () => void
    context?: { label: string; onRemove: () => void; removeLabel?: string } | null
    placeholder?: string
    onImportRoadmap?: (text: string) => void
    conversationId?: number | null
    userId?: number
    compact?: boolean
    showFooterHint?: boolean
    onDraftChange?: (hasText: boolean) => void
    onStartResizeWidth?: (side: 'left' | 'right', startX: number) => void
    onResetWidth?: () => void
    resizingWidthPx?: number | null
  }
>(function Composer(
  {
    busy,
    streaming,
    onSubmit,
    onStop,
    queue = [],
    queuePaused = false,
    onEnqueue,
    onSteer,
    onSteerQueued,
    onPromoteQueued,
    onRemoveQueued,
    onResumeQueue,
    onClearQueue,
    quotes = [],
    focusQuote = null,
    onUpdateQuoteComment,
    onRemoveQuote,
    onClearQuotes,
    context,
    placeholder,
    onImportRoadmap,
    conversationId,
    userId,
    compact,
    showFooterHint = true,
    onDraftChange,
    onStartResizeWidth,
    onResetWidth,
    resizingWidthPx = null,
  },
  ref,
) {
  const draftKey = composerDraftKey(userId, conversationId, compact)
  const [text, setText] = useState(() => readComposerDraft(draftKey))
  useEffect(() => {
    onDraftChange?.(text.trim().length > 0)
    writeComposerDraft(draftKey, text)
  }, [draftKey, text, onDraftChange])
  const [activeSkillId, setActiveSkillId] = useState<string | null>(null)
  const lastConversationId = useRef(conversationId)
  const requestEpoch = useRef(0)
  const pending = useRef(false)
  const appended = useRef(new Map<string, string>())
  const lastAppend = useRef<{ source: string; before: string; after: string; prevFragment?: string } | null>(null)
  const [pickerClosed, setPickerClosed] = useState(false)
  const [showAdvancedSkills, setShowAdvancedSkills] = useState(false)
  const [activeIndex, setActiveIndex] = useState(0)
  const id = useId()
  const skillCatalog = useQuery({ queryKey: ['chat-skills', 'user-catalog', userId], queryFn: getChatSkills, staleTime: 15_000 })
  const availableSkills = skillCatalog.data?.items.filter(skill => skill.enabled) ?? CHAT_SKILLS
  const slash = /^\/([a-z]*)$/i.exec(text.trim())
  const slashQuery = slash ? slash[1].toLowerCase() : ''
  const allMatches = slash ? availableSkills.filter(skill => skill.command.startsWith('/' + slashQuery)) : []
  const hiddenMethodCount = !slashQuery
    ? allMatches.filter(skill => HIDDEN_METHOD_SKILL_IDS.has(skill.id)).length
    : 0
  const matches = !slashQuery && !showAdvancedSkills && hiddenMethodCount > 0
    ? allMatches.filter(skill => !HIDDEN_METHOD_SKILL_IDS.has(skill.id))
    : allMatches
  useEffect(() => {
    if (skillCatalog.data && activeSkillId &&
      !skillCatalog.data.items.some(skill => skill.id === activeSkillId && skill.enabled)) {
      setActiveSkillId(null)
    }
  }, [skillCatalog.data, activeSkillId])
  const [images, setImages] = useState<string[]>([])
  const [dragging, setDragging] = useState(false)
  const pickerOpen = (matches.length > 0 || hiddenMethodCount > 0) && !pickerClosed
  const highlighted = matches.length > 0 ? Math.min(activeIndex, matches.length - 1) : 0
  const [model, setModel] = useState(readStoredChatModelOverride)
  const selectModel = useCallback((next: string) => {
    setModel(next)
    writeStoredChatModelOverride(next)
  }, [])
  const [effortIndex, setEffortIndex] = useState<number>(readStoredReasoningEffortIndex)
  const [effortDragIntensity, setEffortDragIntensity] = useState<number | null>(null)
  const selectEffortIndex = useCallback((next: number) => {
    setEffortIndex(next)
    writeStoredReasoningEffortIndex(next)
  }, [])
  const reasoningEffortOption = REASONING_EFFORT_OPTIONS[effortIndex] ?? REASONING_EFFORT_OPTIONS[1]
  const reasoningEffort: ReasoningEffort = indexToReasoningEffort(effortIndex)
  const effortVisualFrac =
    effortDragIntensity !== null
      ? effortDragIntensity
      : effortIndex / Math.max(1, REASONING_EFFORT_OPTIONS.length - 1)
  const effortHeat = Math.pow(Math.max(0, Math.min(1, effortVisualFrac)), 1.35)
  const [webSearch, setWebSearch] = useState<boolean>(readStoredChatWebSearch)
  const areaRef = useRef<HTMLTextAreaElement | null>(null)
  const quoteInputRefs = useRef<Map<string, HTMLTextAreaElement>>(new Map())
  const fileRef = useRef<HTMLInputElement | null>(null)
  const openSettings = useShell(st => st.openSettings)
  const providers = useQuery({ queryKey: qk.providers, queryFn: getAllProviders, staleTime: 60_000 })

  useLayoutEffect(() => {
    const previous = lastConversationId.current
    lastConversationId.current = conversationId
    if (previous === conversationId) return
    if (previous == null && (pending.current || busy) && conversationId != null) {
      // New conversation just got its ID while sending: clear the temporary 'new' draft key.
      writeComposerDraft(composerDraftKey(userId, null, compact), '')
      return
    }
    requestEpoch.current += 1
    pending.current = false
    appended.current.clear()
    lastAppend.current = null
    setText(readComposerDraft(composerDraftKey(userId, conversationId, compact)))
    setImages([])
    setActiveSkillId(null)
    setActiveIndex(0)
    setPickerClosed(false)
  }, [busy, compact, conversationId, userId])

  useEffect(() => {
    if (compact) areaRef.current?.focus()
  }, [compact])

  useEffect(() => {
    if (!focusQuote) return
    const id = window.requestAnimationFrame(() => {
      const el = quoteInputRefs.current.get(focusQuote.id)
      if (!el) return
      el.focus()
      el.scrollIntoView?.({ block: 'nearest' })
      el.setSelectionRange(el.value.length, el.value.length)
    })
    return () => window.cancelAnimationFrame(id)
  }, [focusQuote])

  useImperativeHandle(ref, () => ({
    fill: v => {
      setPickerClosed(false)
      setActiveIndex(0)
      setText(v)
      requestAnimationFrame(() => {
        areaRef.current?.focus()
        areaRef.current?.setSelectionRange(v.length, v.length)
      })
    },
    attachImages: urls => {
      const clean = urls.filter(u => typeof u === 'string' && u.startsWith('data:image/'))
      if (!clean.length) return
      setImages(prev => [...prev, ...clean].slice(0, 6))
    },
    appendDraft: (fragment, sourceId) => {
      const trimmed = fragment.trim()
      if (!trimmed || busy || pending.current) return false
      const prevFragment = appended.current.get(sourceId)
      if (prevFragment === trimmed) return false
      const after = prevFragment && text.includes(prevFragment)
        ? text.replace(prevFragment, trimmed)
        : (text.trim() ? text + '\n\n' + trimmed : trimmed)
      appended.current.set(sourceId, trimmed)
      lastAppend.current = { source: sourceId, before: text, after, prevFragment }
      setText(after)
      setPickerClosed(true)
      areaRef.current?.focus()
      return true
    },
    focus: () => areaRef.current?.focus(),
  }))

  // Keep in sync with the AI settings drawer and other mounted composers.
  useEffect(() => {
    const onUpdate = (event: Event) => {
      const detail = (event as CustomEvent<AIProvidersUpdatedDetail | undefined>).detail
      if (detail?.resetChatModel) selectModel('__route__')
      void providers.refetch()
    }
    const onModelChanged = (event: Event) => {
      const next = (event as CustomEvent<{ value?: string } | undefined>).detail?.value
      if (typeof next === 'string') setModel(prev => (prev === next ? prev : next))
    }
    const onEffortChanged = (event: Event) => {
      const next = (event as CustomEvent<{ index?: number } | undefined>).detail?.index
      if (typeof next === 'number') setEffortIndex(prev => (prev === next ? prev : next))
    }
    window.addEventListener(AI_PROVIDERS_UPDATED_EVENT, onUpdate)
    window.addEventListener(CHAT_MODEL_CHANGE_EVENT, onModelChanged)
    window.addEventListener(CHAT_REASONING_EFFORT_CHANGE_EVENT, onEffortChanged)
    return () => {
      window.removeEventListener(AI_PROVIDERS_UPDATED_EVENT, onUpdate)
      window.removeEventListener(CHAT_MODEL_CHANGE_EVENT, onModelChanged)
      window.removeEventListener(CHAT_REASONING_EFFORT_CHANGE_EVENT, onEffortChanged)
    }
  }, [providers, selectModel])

  const groups = useMemo(
    () =>
      getSelectableChatProviders(providers.data ?? [])
        .map(p => ({ provider: p, name: p.provider_name, label: p.display_name, models: getProviderModels(p) }))
        .filter(g => g.models.length > 0),
    [providers.data],
  )
  const values = useMemo(() => new Set(['__route__', ...groups.flatMap(g => g.models.map(m => `${g.name}::${m}`))]), [groups])

  useEffect(() => {
    if (providers.data && !values.has(model)) selectModel('__route__')
  }, [model, providers.data, selectModel, values])

  // Auto-grow
  useEffect(() => {
    const el = areaRef.current
    if (!el) return
    el.style.height = 'auto'
    if (text) el.style.height = `${Math.min(el.scrollHeight, compact ? 112 : 240)}px`
  }, [text, compact])

  const { providerName, model: modelName } = parseChatModelOverride(model)
  const modelLabel = model === '__route__' ? '自动选择模型' : modelName
  const selectedProvider = useMemo(
    () => (providerName ? groups.find(g => g.name === providerName)?.provider : undefined),
    [groups, providerName],
  )
  const selectedUnavailable = Boolean(modelName && isModelUnavailable(selectedProvider, modelName))

  const addFiles = (files: FileList | File[]) => {
    for (const file of Array.from(files)) {
      if (!file.type.startsWith('image/')) continue
      if (!IMAGE_TYPES.includes(file.type)) {
        toast.warning('仅支持 PNG、JPEG、GIF 或 WebP 图片', { description: file.name })
        continue
      }
      if (file.size > MAX_IMAGE_BYTES) {
        toast.warning('图片不能超过 5MB', { description: file.name })
        continue
      }
      const reader = new FileReader()
      reader.onload = () => {
        const base64 = String(reader.result).split(',')[1]
        if (base64) setImages(prev => [...prev, base64].slice(0, 6))
      }
      reader.readAsDataURL(file)
    }
  }

  const selectSkill = (id: string) => {
    setActiveSkillId(id)
    setText('')
    setActiveIndex(0)
    setPickerClosed(false)
    areaRef.current?.focus()
  }

  const hasDraft = Boolean(text.trim() || activeSkillId || quotes.length > 0)
  const canQueueOrSteer = streaming && Boolean(onEnqueue || onSteer)

  const clearDraft = (sentText: string, sentImages: string[]) => {
    setText(current => {
      const next = current === sentText ? '' : current
      writeComposerDraft(draftKey, next)
      return next
    })
    setImages(current => (current === sentImages ? [] : current.filter(image => !sentImages.includes(image))))
    appended.current.clear()
    lastAppend.current = null
  }

  const buildPayload = () => {
    const value = text.trim()
    if (!value && !activeSkillId && quotes.length === 0) return null
    const explicit = availableSkills.find(skill => value === skill.command || value.startsWith(skill.command + ' '))
    const skillId = explicit?.id || activeSkillId
    const cleaned = explicit ? value.slice(explicit.command.length).trim() : value
    const outgoing = cleaned || (skillId ? (skillId === 'roadmap' ? '我想规划一条学习路线，请先了解我的目标和基础。' : '请帮我开始规划。') : '')
    return {
      explicit,
      sentText: text,
      sentImages: images,
      payload: { text: outgoing, images, providerName, model: modelName, reasoningEffort, webSearch, skillId: skillId ?? undefined } as ComposerSubmit,
    }
  }

  const submit = async (mode: 'send' | 'queue' | 'steer' = 'send') => {
    if (pickerOpen) {
      selectSkill(matches[highlighted].id)
      return
    }
    const built = buildPayload()
    if (!built) return

    if (mode === 'queue') {
      if (!onEnqueue) return
      const ok = onEnqueue(built.payload)
      if (ok) {
        if (built.explicit) setActiveSkillId(built.explicit.id)
        clearDraft(built.sentText, built.sentImages)
      }
      return
    }

    if (mode === 'steer') {
      if (!onSteer || pending.current) return
      const epoch = requestEpoch.current
      pending.current = true
      try {
        const ok = await onSteer(built.payload)
        if (ok && epoch === requestEpoch.current) {
          if (built.explicit) setActiveSkillId(built.explicit.id)
          clearDraft(built.sentText, built.sentImages)
        }
      } catch {
        toast.error('插队发送失败，请重试')
      } finally {
        if (epoch === requestEpoch.current) pending.current = false
      }
      return
    }

    if (busy || pending.current) return
    const epoch = requestEpoch.current
    pending.current = true
    try {
      const ok = await onSubmit(built.payload)
      if (ok && epoch === requestEpoch.current) {
        if (built.explicit) setActiveSkillId(built.explicit.id)
        clearDraft(built.sentText, built.sentImages)
      }
    } catch {
      toast.error('发送失败，请重试')
    } finally {
      if (epoch === requestEpoch.current) pending.current = false
    }
  }

  const editQueuedItem = (item: ComposerQueueItem) => {
    setText(item.text)
    if (item.images?.length) setImages(item.images)
    onRemoveQueued?.(item.id)
    requestAnimationFrame(() => {
      areaRef.current?.focus()
      areaRef.current?.setSelectionRange(item.text.length, item.text.length)
    })
  }

  const effectivePlaceholder = canQueueOrSteer
    ? (compact ? '继续输入：Enter 排队，Ctrl+Enter 插队…' : '继续输入：Enter 加入队列，Ctrl+Enter 立即插队纠偏…')
    : quotes.length > 1
      ? '补充整体总结或统一提问（选填，按 Enter 直接发送）…'
      : quotes.length === 1
        ? '也可以在这里补充整体问题（选填）…'
        : (placeholder ?? '问教练，或让它帮你记笔记、排计划…')

  return (
    <div className={s.dock} data-compact={compact || undefined}>
      {queue.length > 0 && (
        <div className={s.queueTray} role="region" aria-label="待发送队列">
          <div className={s.queueHead}>
            <span className={s.queueHeadLabel}>
              <ListPlus aria-hidden />
              <span>待发送队列 · {queue.length}</span>
              {queuePaused && <span className={s.queuePausedTag}>已暂停</span>}
            </span>
            <div className={s.queueHeadActions}>
              {queuePaused && !streaming && onResumeQueue && (
                <button type="button" className={s.queueResumeBtn} onClick={onResumeQueue}>
                  <Play aria-hidden />
                  <span>继续发送</span>
                </button>
              )}
              {onClearQueue && (
                <button type="button" className={s.queueClearBtn} onClick={onClearQueue}>
                  清空
                </button>
              )}
            </div>
          </div>
          <ol className={s.queueList}>
            {queue.map((item, idx) => (
              <li key={item.id} className={s.queueItem}>
                <span className={s.queueIndex} aria-hidden>{idx + 1}</span>
                <span className={s.queueText} title={item.text}>
                  {item.text}
                </span>
                {item.images && item.images.length > 0 && (
                  <span className={s.queueImgBadge}>{item.images.length} 图</span>
                )}
                <span className={s.queueItemActions}>
                  {onSteerQueued && (
                    <button
                      type="button"
                      className={`${s.queueActionBtn} ${s.queueSteerAction}`}
                      title={streaming ? '立即插队发送' : '立即发送'}
                      aria-label={(streaming ? '立即插队发送：' : '立即发送：') + item.text}
                      onClick={() => onSteerQueued(item.id)}
                    >
                      <CornerDownRight aria-hidden />
                      <span>{streaming ? '插队' : '发送'}</span>
                    </button>
                  )}
                  {idx > 0 && onPromoteQueued && (
                    <button
                      type="button"
                      className={s.queueActionBtn}
                      title="移到队首"
                      aria-label={'移到队首：' + item.text}
                      onClick={() => onPromoteQueued(item.id)}
                    >
                      <ArrowUp aria-hidden />
                    </button>
                  )}
                  <button
                    type="button"
                    className={s.queueActionBtn}
                    title="放回输入框编辑"
                    aria-label={'编辑排队消息：' + item.text}
                    onClick={() => editQueuedItem(item)}
                  >
                    <Pencil aria-hidden />
                  </button>
                  {onRemoveQueued && (
                    <button
                      type="button"
                      className={s.queueActionBtn}
                      title="移出队列"
                      aria-label={'移出队列：' + item.text}
                      onClick={() => onRemoveQueued(item.id)}
                    >
                      <X aria-hidden />
                    </button>
                  )}
                </span>
              </li>
            ))}
          </ol>
        </div>
      )}
      {pickerOpen && <div id={id + '-skills'} className={s.skillPicker} role="group" aria-label="选择聊天 Skill">
        {matches.map((skill, index) => <button
          type="button"
          key={skill.id}
          data-active={index === highlighted || undefined}
          aria-current={index === highlighted || undefined}
          onClick={() => selectSkill(skill.id)}
        >
          <strong>{skill.command} · {skill.name}</strong><small>{skill.description}</small>
        </button>)}
        {hiddenMethodCount > 0 && (
          <button
            type="button"
            className={s.skillManage}
            aria-expanded={showAdvancedSkills}
            onClick={() => setShowAdvancedSkills(prev => !prev)}
          >
            {showAdvancedSkills
              ? tr('收起高级学习方法指令')
              : `${tr('展开高级学习方法指令（默认已融入教练对话）')} (${hiddenMethodCount})`}
          </button>
        )}
        <button type="button" onClick={() => openSettings('skills')} className={s.skillManage}>管理 / 创建我的 Skill</button>
      </div>}
      {activeSkillId && <div className={s.skillActive}>
        <span>已启用 {availableSkills.find(skill => skill.id === activeSkillId)?.command ?? ('/' + activeSkillId)} · 多轮对话保持此模式</span>
        {activeSkillId === 'roadmap' && text.trim() && onImportRoadmap &&
          <button type="button" onClick={() => onImportRoadmap(text)}>将输入导入路线画布</button>}
        <button type="button" onClick={() => setActiveSkillId(null)}>退出 Skill ×</button>
      </div>}
      <div
        className={s.composer}
        data-dragging={dragging || undefined}
        onDragOver={e => {
          if (Array.from(e.dataTransfer.items).some(i => i.type.startsWith('image/'))) {
            e.preventDefault()
            setDragging(true)
          }
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={e => {
          e.preventDefault()
          setDragging(false)
          addFiles(e.dataTransfer.files)
        }}
      >
        {!compact && onStartResizeWidth && (
          <>
            <button
              type="button"
              className={s.chatResizeHandle}
              data-side="left"
              data-active={resizingWidthPx !== null || undefined}
              aria-label={tr('向左或向右拖拽调整聊天框宽度')}
              title={tr('拖拽调整聊天框宽度 · 双击恢复默认')}
              onPointerDown={e => {
                if (e.button !== 0) return
                e.preventDefault()
                onStartResizeWidth('left', e.clientX)
              }}
              onDoubleClick={() => onResetWidth?.()}
            />
            <button
              type="button"
              className={s.chatResizeHandle}
              data-side="right"
              data-active={resizingWidthPx !== null || undefined}
              aria-label={tr('向左或向右拖拽调整聊天框宽度')}
              title={tr('拖拽调整聊天框宽度 · 双击恢复默认')}
              onPointerDown={e => {
                if (e.button !== 0) return
                e.preventDefault()
                onStartResizeWidth('right', e.clientX)
              }}
              onDoubleClick={() => onResetWidth?.()}
            />
          </>
        )}
        {resizingWidthPx !== null && (
          <span className={s.chatWidthLiveBadge} role="status" aria-live="polite">
            {resizingWidthPx} px
          </span>
        )}
        {quotes.length > 0 && (
          <div className={s.quoteStack} role="region" aria-label="引用回复">
            {quotes.length > 1 && (
              <div className={s.quoteStackHead}>
                <span className={s.quoteStackTitle}>
                  <MessageSquareQuote aria-hidden="true" />
                  <span>已引用 {quotes.length} 段 · 可逐段补充说明</span>
                </span>
                {onClearQuotes && (
                  <button type="button" className={s.quoteClearAllBtn} onClick={onClearQuotes}>
                    全部清除
                  </button>
                )}
              </div>
            )}
            <div className={s.quoteCards}>
              {quotes.map((item, idx) => (
                <div key={item.id} className={s.quoteCard} data-multi={quotes.length > 1 || undefined}>
                  <div className={s.quoteCardHead}>
                    {quotes.length > 1 ? (
                      <span className={s.quoteCardNum} aria-hidden="true">
                        {idx + 1}
                      </span>
                    ) : (
                      <MessageSquareQuote className={s.quoteCardIcon} aria-hidden="true" />
                    )}
                    <p className={s.quoteCardExcerpt} title={item.excerpt}>
                      {item.excerpt}
                    </p>
                    {onRemoveQuote && (
                      <button
                        type="button"
                        className={s.replyQuoteDismiss}
                        aria-label={`移除引用 ${idx + 1}`}
                        onClick={() => onRemoveQuote(item.id)}
                      >
                        <X aria-hidden="true" />
                      </button>
                    )}
                  </div>
                  {onUpdateQuoteComment && (
                    <textarea
                      ref={node => {
                        if (node) quoteInputRefs.current.set(item.id, node)
                        else quoteInputRefs.current.delete(item.id)
                      }}
                      rows={1}
                      className={s.quoteCardInput}
                      aria-label={`针对引用 ${idx + 1} 的补充说明`}
                      placeholder="针对这段补充说明（选填）…"
                      value={item.comment}
                      onChange={e => {
                        onUpdateQuoteComment(item.id, e.target.value)
                        e.target.style.height = 'auto'
                        if (e.target.value) {
                          e.target.style.height = `${Math.min(e.target.scrollHeight, 96)}px`
                        }
                      }}
                      onKeyDown={e => {
                        if (e.nativeEvent.isComposing || e.keyCode === 229) {
                          e.stopPropagation()
                          return
                        }
                        if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
                          if (streaming && onSteer) {
                            e.preventDefault()
                            void submit('steer')
                          }
                          return
                        }
                        if (e.key === 'Enter' && !e.shiftKey) {
                          e.preventDefault()
                          if (streaming && onEnqueue) void submit('queue')
                          else void submit('send')
                        }
                      }}
                    />
                  )}
                </div>
              ))}
            </div>
          </div>
        )}
        {(context || images.length > 0) && (
          <div className={s.ctxRow}>
            {context && (
              <span className={s.ctxChip}>
                <AtSign aria-hidden />
                <span>{compact ? '@' : ''}{context.label}</span>
                <button type="button" aria-label={context.removeLabel ?? '移除上下文'} onClick={context.onRemove}>
                  <X />
                </button>
              </span>
            )}
            {images.map((img, i) => (
              <span key={i} className={s.thumb}>
                <img src={`data:image/png;base64,${img}`} alt={`待发送图片 ${i + 1}`} />
                <button type="button" aria-label="移除图片" onClick={() => setImages(prev => prev.filter((_, j) => j !== i))}>
                  <X />
                </button>
              </span>
            ))}
          </div>
        )}
        <textarea
          ref={areaRef}
          id={compact ? id : 'mnemox-chat-input'}
          aria-controls={pickerOpen ? id + '-skills' : undefined}
          className={s.textarea}
          rows={1}
          value={text}
          aria-label="问教练"
          placeholder={effectivePlaceholder}
          onChange={e => {
            setText(e.target.value)
            setActiveIndex(0)
            setPickerClosed(false)
          }}
          onPaste={e => {
            const files = Array.from(e.clipboardData.files).filter(f => f.type.startsWith('image/'))
            if (files.length) {
              e.preventDefault()
              addFiles(files)
            }
          }}
          onKeyDown={e => {
            if (e.nativeEvent.isComposing || e.keyCode === 229) {
              e.stopPropagation()
              return
            }
            const undo = lastAppend.current
            if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === 'z' && undo?.after === text) {
              e.preventDefault()
              setText(undo.before)
              if (undo.prevFragment) appended.current.set(undo.source, undo.prevFragment)
              else appended.current.delete(undo.source)
              lastAppend.current = null
              return
            }
            if (pickerOpen && ['ArrowDown', 'ArrowUp', 'Escape'].includes(e.key)) {
              e.preventDefault()
              if (e.key === 'Escape') setPickerClosed(true)
              else setActiveIndex((highlighted + (e.key === 'ArrowDown' ? 1 : -1) + matches.length) % matches.length)
              return
            }
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
              if (streaming && onSteer && hasDraft) {
                e.preventDefault()
                void submit('steer')
              }
              return
            }
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault()
              if (streaming && onEnqueue) {
                void submit('queue')
              } else {
                void submit('send')
              }
            }
          }}
        />
        <div className={s.bar}>
          <input
            ref={fileRef}
            type="file"
            accept={IMAGE_TYPES.join(',')}
            multiple
            hidden
            onChange={e => {
              if (e.target.files) addFiles(e.target.files)
              e.target.value = ''
            }}
          />
          <IconButton label="添加图片" size="sm" onClick={() => fileRef.current?.click()}>
            <ImagePlus />
          </IconButton>
          <button
            type="button"
            className={s.pill}
            aria-pressed={webSearch}
            aria-label={webSearch ? tr('关闭本轮联网搜索') : tr('开启本轮联网搜索')}
            title={webSearch ? tr('本轮允许联网搜索（点击切换为仅查本地资料）') : tr('本轮仅查本地资料（点击开启联网搜索）')}
            onClick={() => {
              setWebSearch(prev => {
                const next = !prev
                try { localStorage.setItem(CHAT_WEB_SEARCH_STORAGE_KEY, next ? '1' : '0') } catch { /* ignore */ }
                return next
              })
            }}
          >
            <Globe size={13} aria-hidden="true" />
            <span>{webSearch ? tr('联网') : tr('仅本地')}</span>
          </button>
          <span className={s.barSpacer} />
          <Popover
            align="end"
            side={compact ? 'top' : 'bottom'}
            sideOffset={10}
            width={310}
            className={s.editorialModelPopover}
            trigger={
              <button
                type="button"
                className={s.pill}
                data-unavailable={selectedUnavailable || undefined}
                aria-label={`聊天模型：${modelLabel} · ${tr('思考强度')}：${tr(reasoningEffortOption.label)}`}
              >
                <span>{modelLabel}</span>
                <span className={s.editorialModelDot} aria-hidden>·</span>
                <span className={s.editorialModelEffort}>{reasoningEffortOption.shortLabel}</span>
                <ChevronDown aria-hidden />
              </button>
            }
          >
            <div className={s.editorialModelHead}>
              <span>模型</span>
              <PopoverClose asChild>
                <button type="button" className={s.editorialModelManage} onClick={() => openSettings('ai')}>模型中心<ChevronRight aria-hidden /></button>
              </PopoverClose>
            </div>
            <div className={`${s.modelList} ${s.editorialModelList}`} role="radiogroup" aria-label="聊天模型">
              <PopoverClose asChild>
                <button type="button" role="radio" aria-checked={model === '__route__'} className={s.modelItem} onClick={() => selectModel('__route__')}>
                  <span className={s.editorialModelText}><span>自动选择模型</span><small>按学习场景智能路由</small></span>
                  {model === '__route__' && <Check aria-hidden />}
                </button>
              </PopoverClose>
              {groups.map(g => (
                <div key={g.name}>
                  <div className={s.modelGroup}>{g.label}</div>
                  {g.models.map(m => {
                    const v = `${g.name}::${m}`
                    const unavailable = isModelUnavailable(g.provider, m)
                    return (
                      <PopoverClose asChild key={v}>
                        <button
                          type="button"
                          role="radio"
                          aria-checked={model === v}
                          className={s.modelItem}
                          data-unavailable={unavailable || undefined}
                          onClick={() => selectModel(v)}
                        >
                          <span className={s.editorialModelText}>
                            <span>{m}</span>
                            <small>{unavailable ? `${g.label} · ${tr('当前不可用')}` : g.label}</small>
                          </span>
                          {model === v && <Check aria-hidden />}
                        </button>
                      </PopoverClose>
                    )
                  })}
                </div>
              ))}
              {groups.length === 0 && (
                <p className={s.modelEmpty}>
                  还没有可用的模型。
                  <PopoverClose asChild>
                    <button type="button" className={s.modelItem} style={{ padding: 0, minHeight: 0, color: 'var(--mx-ink-text)' }} onClick={() => openSettings('ai')}>
                      去配置 AI 模型
                    </button>
                  </PopoverClose>
                </p>
              )}
            </div>
            <div
              className={s.editorialModelFoot}
              data-heat-active={effortDragIntensity !== null || undefined}
              data-heat-level={effortVisualFrac >= 0.92 ? 'max' : effortVisualFrac >= 0.65 ? 'xhigh' : effortVisualFrac >= 0.4 ? 'high' : 'calm'}
              style={{ '--effort-heat': effortHeat.toFixed(3) } as CSSProperties}
            >
              <div className={s.editorialModelFootRow}>
                <span>{tr('思考强度')}</span>
                <span className={s.editorialModelEffortBadge}>{tr(reasoningEffortOption.label)}</span>
              </div>
              <LiquidSlider
                ariaLabel={tr('思考强度')}
                value={effortIndex}
                stops={REASONING_EFFORT_OPTIONS.map(opt => ({ label: opt.shortLabel }))}
                onValueChange={selectEffortIndex}
                onDragIntensityChange={setEffortDragIntensity}
                heatEffect
              />
            </div>
          </Popover>
          {streaming ? (
            <div className={s.busyControls}>
              {hasDraft && onSteer && (
                <button
                  type="button"
                  className={s.composerSteerBtn}
                  title="立即插队纠偏（Ctrl+Enter）"
                  aria-label="插队发送"
                  onClick={() => void submit('steer')}
                >
                  <CornerDownRight aria-hidden />
                  <span>插队</span>
                </button>
              )}
              {hasDraft && onEnqueue && (
                <button
                  type="button"
                  className={s.composerQueueBtn}
                  title="加入发送队列（Enter）"
                  aria-label="加入发送队列"
                  onClick={() => void submit('queue')}
                >
                  <ListPlus aria-hidden />
                  <span>排队</span>
                </button>
              )}
              <button type="button" className={s.send} data-stop="true" onClick={onStop} aria-label="停止生成">
                <Square />
              </button>
            </div>
          ) : (
            <button type="button" className={s.send} disabled={!hasDraft || busy} onClick={() => void submit('send')} aria-label="发送">
              <ArrowUp />
            </button>
          )}
        </div>
      </div>
      {!compact && showFooterHint && <div className={s.foot}>回答会标注参考来源；记笔记、排计划这类写入，都会先生成草案等你确认。</div>}
    </div>
  )
})
