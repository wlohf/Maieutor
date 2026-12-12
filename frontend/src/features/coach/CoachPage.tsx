import { apiFetch, getApiErrorMessage } from '../../services/apiClient'
import type { CoachPracticeFeedback } from './PracticeFeedback'
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { qk } from '../../app/queryClient'
import { ConnectAIPanel } from '../onboarding/ConnectAIPanel'
import { useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { BookOpen, Brain, Compass, Lightbulb, MessagesSquare, MoveHorizontal, NotebookPen, X } from 'lucide-react'
import { BrandMark, Button, Dialog, Field, Input, Popover, Skeleton, Textarea, toast, useSoftReveal } from '../../ui'
import { parseConversationRouteId, getConversationPath } from '../../services/conversationRoute'
import { listConversations, listProjects, type ChatProject } from '../../services/conversationApi'
import { saveChapterMindmap } from '../../services/materialApi'
import { getLearningFocus, type LearningFocusHook } from '../../services/coachApi'
import { createNote, dismissNoteDiagnosisProbe, suggestNoteMetadata } from '../../services/noteApi'
import { adoptServerNote } from '../../sync/adoptServerNote'
import { mergeQuoteMetadata, type QuoteDraft } from './quoteMetadata'
import { formatMonthDay, localDay } from '../../lib/dates'
import { tr, trf } from '../../i18n'
import { getCurrentStudySession } from '../../services/studySessionApi'
import { usePageChrome, useRightRailObstruction } from '../../app/shell/shellStore'
import { useAuthStore } from '../../stores/authStore'
import { CoachPersonaGreeting, CoachPersonaName } from './CoachPersona'
import { CoachBreakNotice } from './CoachBreakNotice'
import { CoachDependencyNotice } from './CoachDependencyNotice'
import { CoachTurn, UserTurn, useCoachTurnSelection } from './Turns'
import { Composer, type ComposerHandle, type ComposerReplyQuote, type ComposerSubmit } from './Composer'
import { SelectionPopover } from './SelectionPopover'
import { ProjectDialog } from './ProjectDialog'
import { ProjectWorkspace } from './ProjectWorkspace'
import { SourceReaderPanel, type ReaderSelectionAction } from './SourceReaderPanel'
import { CoachNotesSplitPanel } from './CoachNotesSplitPanel'
import { COACH_NOTE_INSERT_EVENT, type ChatDraggableBlock } from '../../lib/chatBlockDrag'
import { createSideThread, relevantParkedThread, type SideThreadItem } from '../../services/sideThreadsApi'
import { useCompanion } from '../companion/companionStore'
import { displayTitle } from '../materials/materialModel'
import { WriteDraftDialog } from './WriteDraftDialog'
import { ChapterFocusBanner, ChapterFocusHero } from './ChapterFocusHero'
import { ChapterContinuationBanner } from './ChapterContinuationBanner'
import { SessionSettlementBar, useConversationSettlement } from './SessionSettlementBar'
import { useChatController } from './useChatController'
import { getStoredChatModelSelection, readStoredChatWebSearch, readStoredReasoningEffort } from './chatModelOptions'
import s from './coach.module.css'

interface EphemeralOpeningProbe {
  hookId?: string
  role: 'check' | 'explore'
  badge: string
  title: string
  question: string
  evidenceLabel?: string
  conceptId?: number | null
  conceptName?: string | null
  commitmentId?: string | null
  nudgeId?: string | null
  noteId?: number | null
  noteTitle?: string | null
  noteExcerpt?: string | null
  materialEvidence?: string | null
  diagnosisProbeId?: number | null
}

function selectBalancedHooks(hooks: LearningFocusHook[] | undefined): LearningFocusHook[] {
  if (!hooks || hooks.length === 0) return []
  const check = hooks.find(item => item.role === 'check')
  const explore = hooks.find(item => item.role === 'explore')
  return [check, explore].filter((item): item is LearningFocusHook => Boolean(item))
}

export function CoachPage() {
  const params = useParams()
  const [searchParams, setSearchParams] = useSearchParams()
  const navigate = useNavigate()
  const qc = useQueryClient()
  const routeId = parseConversationRouteId(params.conversationId)
  const practice = useQuery({
    queryKey: ['coach', 'practice-feedback', routeId],
    queryFn: () => apiFetch<CoachPracticeFeedback[]>(`/api/learner-model/practice-feedback?conversation_id=${routeId}`),
    enabled: !!routeId,
  })
  const chat = useChatController(routeId)
  const user = useAuthStore(st => st.user)
  const lastTurnId = chat.messages[chat.messages.length - 1]?.id
  const parked = useQuery({
    queryKey: ['side-threads', 'relevant', routeId, user?.id, lastTurnId],
    queryFn: () => relevantParkedThread(routeId!),
    enabled: !!user && !!routeId && !!lastTurnId && !chat.busy && !chat.loadingConversation,
    retry: false,
    staleTime: 60_000,
  }).data
  const composerRef = useRef<ComposerHandle | null>(null)
  const scrollRef = useRef<HTMLDivElement | null>(null)
  const streamRef = useRef<HTMLDivElement | null>(null)
  const pinnedToBottom = useRef(true)
  const [projectId, setProjectId] = useState<number | null>(() => {
    if ((searchParams.get('probe') || searchParams.get('ask')) && !searchParams.get('project_id')) {
      return null
    }
    const raw = localStorage.getItem('chat_activeProjectId')
    return raw ? Number(raw) || null : null
  })
  const heroRef = useRef<HTMLDivElement | null>(null)
  const [readerOpen, setReaderOpen] = useState(false)
  const [notesSplitOpen, setNotesSplitOpen] = useState(false)
  const [notesSplitSide, setNotesSplitSide] = useState<'left' | 'right'>(() => {
    const saved = localStorage.getItem('mx_chat_notes_side')
    return saved === 'left' ? 'left' : 'right'
  })
  const [notesWidthPct, setNotesWidthPct] = useState(() => {
    const saved = Number(localStorage.getItem('mx_chat_notes_width_pct'))
    return Number.isFinite(saved) && saved >= 28 && saved <= 62 ? saved : 44
  })
  const [pendingNoteBlock, setPendingNoteBlock] = useState<{ block: ChatDraggableBlock; nonce: number } | null>(null)
  useRightRailObstruction(readerOpen || notesSplitOpen)
  const [readerMaterialId, setReaderMaterialId] = useState<number | null>(null)
  const [readerPageTarget, setReaderPageTarget] = useState<{ page: number; key: number } | null>(null)
  const [readerWidthPct, setReaderWidthPct] = useState(() => {
    const saved = Number(localStorage.getItem('mx_chat_reader_width_pct'))
    return Number.isFinite(saved) && saved >= 30 && saved <= 62 ? saved : 44
  })
  const CHAT_WIDTH_MIN = 540
  const CHAT_WIDTH_MAX = 1280
  const CHAT_WIDTH_DEFAULT = 768
  const [chatWidthPx, setChatWidthPx] = useState(() => {
    const saved = Number(localStorage.getItem('mx_chat_column_width_px'))
    return Number.isFinite(saved) && saved >= CHAT_WIDTH_MIN && saved <= CHAT_WIDTH_MAX ? Math.round(saved) : CHAT_WIDTH_DEFAULT
  })
  const [resizingChatWidthPx, setResizingChatWidthPx] = useState<number | null>(null)
  const threadRef = useRef<HTMLElement | null>(null)
  const launchSideThread = async (term: string, sourceExcerpt?: string, materialId?: number | null, turnIndex?: number) => {
    const cleanTerm = term.trim().slice(0, 120)
    if (!cleanTerm) return
    try {
      const created = await createSideThread({
        term: cleanTerm,
        source_excerpt: sourceExcerpt?.slice(0, 1200),
        conversation_id: routeId,
        main_question_id: routeId && turnIndex != null && turnIndex >= 0
          ? chat.messages.slice(0, turnIndex + 1).reverse().find(m => m.role === 'user')?.id : undefined,
        material_id: materialId ?? (readerOpen ? readerMaterialId : null),
        inject_main_context: true,
      })
      qc.setQueryData<SideThreadItem[]>(['side-threads', routeId ?? 'none'], prev => [created, ...(prev ?? [])])
      void qc.invalidateQueries({ queryKey: ['side-threads'] })
      useCompanion.getState().openSideThread(created.id)
    } catch {
      toast.error('无法打开临时追问小窗，请稍后重试')
    }
  }
  const rootRef = useRef<HTMLDivElement | null>(null)
  const [context, setContext] = useState<string | null>(null)
  const [replyQuotes, setReplyQuotes] = useState<ComposerReplyQuote[]>([])
  const [focusQuote, setFocusQuote] = useState<{ id: string; nonce: number } | null>(null)
  const [quote, setQuote] = useState<QuoteDraft | null>(null)
  const quoteSequence = useRef(0)
  const [connectAI, setConnectAI] = useState(false)
  const [projectDialogOpen, setProjectDialogOpen] = useState(false)
  const [editingProject, setEditingProject] = useState<ChatProject | null>(null)
  const projectsQuery = useQuery({
    queryKey: qk.projects,
    queryFn: listProjects,
    enabled: !!user,
    staleTime: 60_000,
  })
  const activeProject = useMemo(
    () => (projectId !== null ? (projectsQuery.data ?? []).find(p => p.id === projectId && !p.is_archived) ?? null : null),
    [projectId, projectsQuery.data],
  )
  const activeStudy = useQuery({
    queryKey: qk.currentStudySession,
    queryFn: getCurrentStudySession,
    enabled: !!user,
    refetchOnWindowFocus: true,
    refetchInterval: 60_000,
  })
  const sessionId = activeStudy.data?.session?.id ?? null
  const detachKey = sessionId && user
    ? `mnemox.study-detach:${user.id}:${sessionId}:${routeId ?? 'new'}` : null
  const [detachedKey, setDetachedKey] = useState<string | null>(null)
  const detached = !!detachKey && (detachedKey === detachKey
    || (routeId !== null && sessionStorage.getItem(detachKey) === '1'))

  useEffect(() => {
    if (params.conversationId !== undefined && routeId === null) navigate('/', { replace: true })
  }, [navigate, params.conversationId, routeId])

  useEffect(() => {
    setReplyQuotes([])
    setFocusQuote(null)
  }, [routeId])

  const appendReplyQuote = (excerpt: string) => {
    const clean = excerpt.trim()
    if (!clean) return
    const existing = replyQuotes.find(item => item.excerpt === clean)
    if (existing) {
      setFocusQuote({ id: existing.id, nonce: Date.now() })
      return
    }
    const id = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID()
      : `q-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`
    setReplyQuotes(prev => [...prev.slice(-7), { id, excerpt: clean, comment: '' }])
    setFocusQuote({ id, nonce: Date.now() })
  }

  const [activeProbe, setActiveProbe] = useState<EphemeralOpeningProbe | null>(null)
  const [pendingChapterFocus, setPendingChapterFocus] = useState<{ materialId: number; chapterId: number } | null>(null)
  const [highlightedMsgId, setHighlightedMsgId] = useState<number | null>(null)
  const highlightTimerRef = useRef<number | null>(null)
  const [draftHasText, setDraftHasText] = useState(false)
  const muteKey = `mx_coach_hooks_muted:${user?.id ?? 0}:${localDay()}`
  const [hooksMuted, setHooksMuted] = useState(() => {
    try {
      return localStorage.getItem(muteKey) === '1'
    } catch {
      return false
    }
  })

  const formatOutgoingWithQuote = (rawText: string) => {
    const trimmed = rawText.trim()
    const withContext = context && chat.messages.length === 0 && trimmed && !trimmed.includes(context)
      ? `关于「${context}」：${trimmed}`
      : trimmed
    const blocks: string[] = []
    if (activeProbe && chat.messages.length === 0 && trimmed) {
      blocks.push(`> ${tr('教练开场问题')}：${activeProbe.question}`)
    }
    for (const item of replyQuotes) {
      const quoted = item.excerpt
        .split('\n')
        .map(line => `> ${line}`)
        .join('\n')
      const note = item.comment.trim()
      blocks.push(note ? `${quoted}\n\n${note}` : quoted)
    }
    if (withContext) blocks.push(withContext)
    return blocks.join('\n\n')
  }

  useEffect(() => {
    if (projectId === null) localStorage.removeItem('chat_activeProjectId')
    else localStorage.setItem('chat_activeProjectId', String(projectId))
  }, [projectId])
  useEffect(() => localStorage.setItem('mx_chat_reader_width_pct', String(readerWidthPct)), [readerWidthPct])
  useEffect(() => localStorage.setItem('mx_chat_column_width_px', String(chatWidthPx)), [chatWidthPx])

  const resetChatWidth = useCallback(() => {
    setChatWidthPx(CHAT_WIDTH_DEFAULT)
    const container = rootRef.current
    if (container) {
      container.style.setProperty('--mx-chat-width', `${CHAT_WIDTH_DEFAULT}px`)
      container.style.setProperty('--mx-chat-composer-width', `${CHAT_WIDTH_DEFAULT - 32}px`)
    }
  }, [])

  const startResizeChatWidth = useCallback((side: 'left' | 'right', startX: number) => {
    const container = rootRef.current
    if (!container) return
    const threadWidth = threadRef.current?.getBoundingClientRect().width || container.getBoundingClientRect().width
    const maxAllowed = threadWidth > 0
      ? Math.min(CHAT_WIDTH_MAX, Math.max(CHAT_WIDTH_MIN, Math.floor(threadWidth - 40)))
      : CHAT_WIDTH_MAX
    const startWidth = Math.min(chatWidthPx, maxAllowed)
    let latestWidth = startWidth
    let rafId = 0

    container.dataset.resizing = 'true'
    const prevCursor = document.body.style.cursor
    document.body.style.cursor = 'ew-resize'
    setResizingChatWidthPx(Math.round(startWidth))

    const applyWidth = () => {
      rafId = 0
      const rounded = Math.round(latestWidth)
      container.style.setProperty('--mx-chat-width', `${rounded}px`)
      container.style.setProperty('--mx-chat-composer-width', `${Math.max(500, rounded - 32)}px`)
      setResizingChatWidthPx(rounded)
    }

    const onMove = (e: PointerEvent | MouseEvent) => {
      const dx = e.clientX - startX
      // Column is horizontally centered, so moving either edge shifts total width by 2 * delta.
      const signedDelta = side === 'right' ? dx * 2 : -dx * 2
      latestWidth = Math.max(CHAT_WIDTH_MIN, Math.min(maxAllowed, startWidth + signedDelta))
      if (!rafId) {
        rafId = window.requestAnimationFrame(applyWidth)
      }
    }

    const onUp = () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
      window.removeEventListener('mousemove', onMove)
      window.removeEventListener('mouseup', onUp)
      if (rafId) {
        window.cancelAnimationFrame(rafId)
        rafId = 0
      }
      delete container.dataset.resizing
      document.body.style.cursor = prevCursor
      const committed = Math.round(latestWidth)
      container.style.setProperty('--mx-chat-width', `${committed}px`)
      container.style.setProperty('--mx-chat-composer-width', `${Math.max(500, committed - 32)}px`)
      setResizingChatWidthPx(null)
      setChatWidthPx(committed)
    }

    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    window.addEventListener('pointercancel', onUp)
    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', onUp)
  }, [chatWidthPx])

  const openReaderWithMaterial = useCallback((matId?: number | null, page?: number | null) => {
    if (matId && matId > 0) setReaderMaterialId(matId)
    if (page && page >= 1) setReaderPageTarget({ page, key: Date.now() })
    setNotesSplitOpen(false)
    setReaderOpen(true)
  }, [])

  const toggleNotesSplit = useCallback(() => {
    setNotesSplitOpen(prev => {
      const next = !prev
      if (next) setReaderOpen(false)
      return next
    })
  }, [])

  const toggleNotesSplitSide = useCallback(() => {
    setNotesSplitSide(prev => {
      const next = prev === 'right' ? 'left' : 'right'
      try { localStorage.setItem('mx_chat_notes_side', next) } catch { /* ignore */ }
      return next
    })
  }, [])

  const startResizeNotes = useCallback((startX: number) => {
    const container = rootRef.current
    if (!container) return
    const totalWidth = container.getBoundingClientRect().width
    if (totalWidth <= 0) return
    const startPct = notesWidthPct
    const isLeft = notesSplitSide === 'left'
    let latestPct = startPct
    let rafId = 0

    container.dataset.resizing = 'true'
    const prevCursor = document.body.style.cursor
    document.body.style.cursor = 'col-resize'

    const applyWidth = () => {
      rafId = 0
      container.style.setProperty('--mx-notes-width', `${latestPct.toFixed(2)}%`)
    }

    const onMove = (e: PointerEvent | MouseEvent) => {
      const deltaPx = isLeft ? e.clientX - startX : startX - e.clientX
      const deltaPct = (deltaPx / totalWidth) * 100
      latestPct = Math.max(28, Math.min(62, startPct + deltaPct))
      if (!rafId) {
        rafId = window.requestAnimationFrame(applyWidth)
      }
    }

    const onUp = () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
      window.removeEventListener('mousemove', onMove)
      window.removeEventListener('mouseup', onUp)
      if (rafId) {
        window.cancelAnimationFrame(rafId)
        rafId = 0
      }
      delete container.dataset.resizing
      document.body.style.cursor = prevCursor
      const committed = Number(latestPct.toFixed(2))
      setNotesWidthPct(committed)
      try { localStorage.setItem('mx_chat_notes_width_pct', String(committed)) } catch { /* ignore */ }
    }

    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    window.addEventListener('pointercancel', onUp)
    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', onUp)
  }, [notesSplitSide, notesWidthPct])

  // One-click "移入笔记" on any rich AI block auto-opens the split notes panel and implants the block.
  useEffect(() => {
    const onInsert = (event: Event) => {
      const custom = event as CustomEvent<ChatDraggableBlock>
      if (!custom.detail?.markdown) return
      event.preventDefault()
      setReaderOpen(false)
      setNotesSplitOpen(true)
      setPendingNoteBlock({ block: custom.detail, nonce: Date.now() })
    }
    window.addEventListener(COACH_NOTE_INSERT_EVENT, onInsert)
    return () => window.removeEventListener(COACH_NOTE_INSERT_EVENT, onInsert)
  }, [])

  const startResizeReader = (startX: number) => {
    const container = rootRef.current
    if (!container) return
    const totalWidth = container.getBoundingClientRect().width
    if (totalWidth <= 0) return
    const startPct = readerWidthPct
    let latestPct = startPct
    let rafId = 0

    container.dataset.resizing = 'true'
    const prevCursor = document.body.style.cursor
    document.body.style.cursor = 'col-resize'

    const applyWidth = () => {
      rafId = 0
      container.style.setProperty('--mx-reader-width', `${latestPct.toFixed(2)}%`)
    }

    const onMove = (e: PointerEvent | MouseEvent) => {
      const deltaPct = ((startX - e.clientX) / totalWidth) * 100
      latestPct = Math.max(28, Math.min(64, startPct + deltaPct))
      if (!rafId) {
        rafId = window.requestAnimationFrame(applyWidth)
      }
    }

    const onUp = () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
      window.removeEventListener('mousemove', onMove)
      window.removeEventListener('mouseup', onUp)
      if (rafId) {
        window.cancelAnimationFrame(rafId)
        rafId = 0
      }
      delete container.dataset.resizing
      document.body.style.cursor = prevCursor
      const committed = Number(latestPct.toFixed(1))
      container.style.setProperty('--mx-reader-width', `${committed}%`)
      setReaderWidthPct(committed)
    }

    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    window.addEventListener('pointercancel', onUp)
    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', onUp)
  }

  // Chapter-focused entry (/coach?material_id=X&chapter_id=Y):
  // Phase 3 T3.2: default back to the chapter's latest active conversation when one exists
  // (unless ?fresh=1 is explicitly requested); otherwise show the dual-entry hero.
  useEffect(() => {
    const rawMat = Number(searchParams.get('material_id'))
    const rawChap = Number(searchParams.get('chapter_id'))
    const wantFresh = searchParams.get('fresh') === '1'
    if (routeId !== null || !Number.isSafeInteger(rawMat) || rawMat <= 0 || !Number.isSafeInteger(rawChap) || rawChap <= 0) return
    let cancelled = false
    setProjectId(null)
    setActiveProbe(null)
    // Removing the search params triggers this effect's cleanup. Only consume
    // them after the lookup, otherwise every slow resume cancels itself.
    const showChapter = () => {
      if (cancelled) return
      setPendingChapterFocus({ materialId: rawMat, chapterId: rawChap })
      setSearchParams(prev => {
        const next = new URLSearchParams(prev)
        next.delete('material_id')
        next.delete('chapter_id')
        next.delete('fresh')
        return next
      }, { replace: true })
    }
    if (wantFresh) {
      showChapter()
      return
    }
    void listConversations({ chapter_id: rawChap, archived: false, limit: 1 })
      .then(rows => {
        if (cancelled) return
        if (rows.length > 0 && rows[0].chapter_id === rawChap && (!rows[0].material_id || rows[0].material_id === rawMat)) {
          navigate(getConversationPath(rows[0].id), { replace: true })
        } else {
          showChapter()
        }
      })
      .catch(showChapter)
    return () => { cancelled = true }
  }, [navigate, routeId, searchParams, setSearchParams])

  const jumpToMessage = useCallback((messageId: number) => {
    if (!Number.isFinite(messageId) || messageId <= 0) return
    setHighlightedMsgId(messageId)
    if (highlightTimerRef.current !== null) window.clearTimeout(highlightTimerRef.current)
    highlightTimerRef.current = window.setTimeout(() => setHighlightedMsgId(null), 2600)
    window.requestAnimationFrame(() => {
      const el = streamRef.current?.querySelector<HTMLElement>(`[data-message-id="${messageId}"]`)
      if (el) el.scrollIntoView({ behavior: 'smooth', block: 'center' })
    })
  }, [])

  useEffect(() => () => {
    if (highlightTimerRef.current !== null) window.clearTimeout(highlightTimerRef.current)
  }, [])

  // Cross-page provenance jump: /c/{id}?highlight_msg={msgId}
  useEffect(() => {
    const rawHighlight = Number(searchParams.get('highlight_msg'))
    if (!Number.isSafeInteger(rawHighlight) || rawHighlight <= 0) return
    if (chat.loadingConversation || chat.messages.length === 0) return
    jumpToMessage(rawHighlight)
    setSearchParams(prev => {
      const next = new URLSearchParams(prev)
      next.delete('highlight_msg')
      return next
    }, { replace: true })
  }, [chat.loadingConversation, chat.messages.length, jumpToMessage, searchParams, setSearchParams])

  // Clear pending chapter focus once navigating into a concrete conversation.
  useEffect(() => {
    if (routeId !== null) setPendingChapterFocus(null)
  }, [routeId])

  // A new chat launched from a sidebar project must use that project's ID.
  // Clear the navigation hint after applying it so future plain chats do not
  // accidentally inherit a previously selected project.
  useEffect(() => {
    const value = searchParams.get('project_id')
    if (value === null || routeId !== null) return
    if (value !== 'none' && (!/^\d+$/.test(value) || Number(value) <= 0)) return
    setProjectId(value === 'none' ? null : Number(value))
    setSearchParams(prev => {
      const next = new URLSearchParams(prev)
      next.delete('project_id')
      return next
    }, { replace: true })
  }, [routeId, searchParams, setSearchParams])

  // Onboarding can prefill the first question without sending it.
  useEffect(() => {
    const draft = searchParams.get('draft')
    if (!draft) return
    composerRef.current?.fill(draft)
    setSearchParams(prev => {
      const next = new URLSearchParams(prev)
      next.delete('draft')
      return next
    }, { replace: true })
  }, [searchParams, setSearchParams])

  // Open right-side source reader directly via /?material_id=123&reader=1
  useEffect(() => {
    const wantReader = searchParams.get('reader') === '1'
    const sourceId = Number(searchParams.get('material_id'))
    const hasAsk = Boolean(searchParams.get('ask'))
    if (!wantReader || hasAsk) return
    openReaderWithMaterial(Number.isSafeInteger(sourceId) && sourceId > 0 ? sourceId : null)
    setSearchParams(prev => {
      const next = new URLSearchParams(prev)
      next.delete('reader')
      next.delete('material_id')
      return next
    }, { replace: true })
  }, [searchParams, setSearchParams])

  // Ephemeral read-only opening probe (zero DB writes before user's first original answer): /?probe=…
  useEffect(() => {
    const probe = searchParams.get('probe')
    if (!probe) return
    if (projectId !== null && !searchParams.get('project_id')) {
      setProjectId(null)
      return
    }
    const hookId = searchParams.get('probe_hook_id') || undefined
    const noteMatch = hookId?.match(/^chk:note_diag:([1-9]\d*)$/)
    const title = searchParams.get('probe_title') || ''
    const badge = searchParams.get('probe_badge') || tr('1 分钟回想')
    const role = searchParams.get('probe_role') === 'explore' ? 'explore' : 'check'
    const evidenceLabel = searchParams.get('probe_evidence') || undefined
    const commitmentId = searchParams.get('probe_commitment_id') || null
    const ctx = searchParams.get('context')
    setActiveProbe({
      hookId,
      diagnosisProbeId: noteMatch ? Number(noteMatch[1]) : null,
      role,
      badge,
      title,
      question: probe,
      evidenceLabel,
      conceptName: ctx,
      commitmentId,
    })
    if (ctx) setContext(ctx)
    setSearchParams(prev => {
      const next = new URLSearchParams(prev)
      next.delete('probe')
      next.delete('probe_hook_id')
      next.delete('probe_title')
      next.delete('probe_badge')
      next.delete('probe_role')
      next.delete('probe_evidence')
      next.delete('probe_commitment_id')
      next.delete('context')
      next.delete('coach_attempt')
      next.delete('coach_nudge')
      return next
    }, { replace: true })
    composerRef.current?.focus()
  }, [projectId, searchParams, setSearchParams])

  // Handoff from other pages / command palette: prefill into composer instead of auto-sending behind the user's back.
  const lastHandledAsk = useRef<string | null>(null)
  useEffect(() => {
    const ask = searchParams.get('ask')
    if (!ask) {
      lastHandledAsk.current = null
      return
    }
    if (projectId !== null && !searchParams.get('project_id')) {
      setProjectId(null)
      return
    }
    const ctx = searchParams.get('context')
    const hasCaptureImg = searchParams.get('capture_img') === '1'
    const askKey = `${ask}\0${ctx ?? ''}\0${searchParams.get('coach_nudge') ?? ''}\0${searchParams.get('material_id') ?? ''}\0${hasCaptureImg ? '1' : ''}`
    if (lastHandledAsk.current === askKey) return
    lastHandledAsk.current = askKey
    const sourceId = Number(searchParams.get('material_id'))
    if (Number.isSafeInteger(sourceId) && sourceId > 0 && searchParams.get('reader') === '1') {
      openReaderWithMaterial(sourceId)
    }
    if (ctx) setContext(ctx)
    let handoffImages: string[] = []
    if (hasCaptureImg) {
      try {
        const raw = sessionStorage.getItem('mx_pending_coach_images')
        sessionStorage.removeItem('mx_pending_coach_images')
        const parsed = raw ? JSON.parse(raw) : []
        if (Array.isArray(parsed)) {
          handoffImages = parsed.filter((u): u is string => typeof u === 'string' && u.startsWith('data:image/'))
        }
      } catch {
        // ignore storage errors
      }
    }
    setSearchParams(prev => {
      const next = new URLSearchParams(prev)
      next.delete('ask')
      next.delete('context')
      next.delete('material_id')
      next.delete('reader')
      next.delete('capture_img')
      next.delete('coach_attempt')
      next.delete('coach_nudge')
      return next
    }, { replace: true })
    if (handoffImages.length) {
      composerRef.current?.attachImages?.(handoffImages)
    }
    composerRef.current?.fill(ask)
    composerRef.current?.focus()
  }, [projectId, searchParams, setSearchParams])

  const threadTitle =
    routeId && chat.conversationTitle && chat.conversationTitle !== '新对话' && chat.conversationTitle !== 'New chat'
      ? chat.conversationTitle
      : null

  const toggleReader = useCallback(() => {
    if (readerOpen) setReaderOpen(false)
    else openReaderWithMaterial()
  }, [readerOpen, openReaderWithMaterial])

  usePageChrome({
    title: threadTitle ?? activeProject?.name ?? '教练对话',
    bare: true,
    titleActions: (
      <div className={s.titleActionsRow}>
        <CoachPersonaName />
        <Popover
          align="start"
          trigger={
            <button
              type="button"
              className={s.chatWidthBtn}
              data-custom={chatWidthPx !== CHAT_WIDTH_DEFAULT || undefined}
              aria-label={tr('调整聊天框宽度')}
              title={tr('调整聊天框宽度')}
            >
              <MoveHorizontal size={14} aria-hidden />
            </button>
          }
        >
          <div className={s.chatWidthPop}>
            <div className={s.chatWidthHead}>
              <span>{tr('聊天区宽度')}</span>
              <span className={s.chatWidthMeta}>
                <span>{chatWidthPx} px</span>
                {chatWidthPx !== CHAT_WIDTH_DEFAULT && (
                  <button type="button" className={s.chatWidthReset} onClick={resetChatWidth}>
                    {tr('重置')}
                  </button>
                )}
              </span>
            </div>
            <div className={s.chatWidthPresets} role="group" aria-label={tr('宽度预设')}>
              {[
                { label: tr('紧凑'), px: 640 },
                { label: tr('标准'), px: 768 },
                { label: tr('宽屏'), px: 960 },
                { label: tr('超宽'), px: 1160 },
              ].map(preset => (
                <button
                  key={preset.px}
                  type="button"
                  className={s.chatWidthPreset}
                  data-active={Math.abs(chatWidthPx - preset.px) <= 16 || undefined}
                  onClick={() => setChatWidthPx(preset.px)}
                >
                  {preset.label}
                </button>
              ))}
            </div>
            <input
              type="range"
              className={s.chatWidthSlider}
              aria-label={tr('自定义聊天框宽度像素')}
              min={CHAT_WIDTH_MIN}
              max={CHAT_WIDTH_MAX}
              step={8}
              value={chatWidthPx}
              onChange={e => setChatWidthPx(Number(e.target.value))}
            />
            <p className={s.chatWidthHint}>
              {tr('也可直接拖拽输入框左右边缘缩放，双击边缘恢复默认。')}
            </p>
          </div>
        </Popover>
      </div>
    ),
    actions: (
      <button
        type="button"
        className={s.readerToggleBtn}
        data-active={notesSplitOpen || undefined}
        onClick={toggleNotesSplit}
        title={notesSplitOpen ? tr('收起分栏笔记') : tr('打开左右双栏笔记（支持拖拽图表与卡片）')}
      >
        <NotebookPen size={14} aria-hidden />
        <span>{notesSplitOpen ? tr('收起笔记') : tr('分栏笔记')}</span>
      </button>
    ),
    railAction: {
      id: 'source-reader',
      label: readerOpen ? tr('收起原文') : tr('对照原文'),
      icon: <BookOpen />,
      active: readerOpen,
      onToggle: toggleReader,
    },
  })

  // Stick to bottom while streaming unless the learner scrolled up.
  useEffect(() => {
    const el = scrollRef.current
    if (!el || !pinnedToBottom.current) return
    el.scrollTop = el.scrollHeight
  }, [chat.messages.length, chat.streaming])

  const lastAssistant = useMemo(() => {
    for (let i = chat.messages.length - 1; i >= 0; i--) if (chat.messages[i].role === 'assistant') return i
    return -1
  }, [chat.messages])

  const empty = chat.messages.length === 0 && !chat.busy && !chat.loadingConversation
  const showProjectWorkspace = empty && Boolean(activeProject) && !activeProbe && !pendingChapterFocus
  const { target: selectionTarget, dismiss: dismissSelection } = useCoachTurnSelection(
    streamRef,
    !empty && !chat.loadingConversation,
  )
  useEffect(() => {
    if (readerOpen) dismissSelection()
  }, [readerOpen, dismissSelection])
  const learningFocus = useQuery({
    queryKey: ['coach', 'focus', user?.id],
    queryFn: () => getLearningFocus(),
    enabled: Boolean(user?.id) && empty && !activeProject,
    staleTime: 20_000,
  })
  const visibleHooks = useMemo(
    () => selectBalancedHooks(learningFocus.data?.starter_hooks),
    [learningFocus.data?.starter_hooks],
  )
  useEffect(() => {
    if (!empty && activeProbe) setActiveProbe(null)
  }, [empty, activeProbe])
  useSoftReveal(heroRef, [empty])

  const openHookProbe = (hook: LearningFocusHook) => {
    setActiveProbe({
      hookId: hook.hook_id,
      role: hook.role,
      badge: hook.badge || (hook.role === 'check' ? tr('1 分钟回想') : tr('关联延展')),
      title: hook.title,
      question: hook.prompt_question,
      evidenceLabel: hook.evidence_label,
      conceptId: hook.concept_id ?? null,
      conceptName: hook.concept_name,
      commitmentId: hook.commitment_id ?? null,
      nudgeId: hook.nudge_id ?? null,
      noteId: hook.note_id ?? null,
      noteTitle: hook.note_title ?? null,
      noteExcerpt: hook.note_excerpt ?? null,
      materialEvidence: hook.material_evidence ?? null,
      diagnosisProbeId: hook.diagnosis_probe_id ?? null,
    })
    if (hook.concept_name) setContext(hook.concept_name)
    else if (hook.note_title) setContext(`笔记《${hook.note_title}》`)
    composerRef.current?.focus()
  }

  const muteHooksToday = () => {
    try {
      localStorage.setItem(muteKey, '1')
    } catch { /* ignore */ }
    setHooksMuted(true)
  }

  const beginQuote = (content: string, context?: string) => {
    const version = ++quoteSequence.current
    setQuote({
      title: trf('对话摘录 {0}', [formatMonthDay(localDay())]),
      content, tags: ['对话摘录'], saving: false,
      metadataLoading: true, titleEdited: false, tagsEdited: false,
    })
    void suggestNoteMetadata(content, context).then(suggested => {
      if (version === quoteSequence.current)
        setQuote(prev => prev ? mergeQuoteMetadata(prev, suggested) : null)
    }).catch(() => setQuote(prev => prev && version === quoteSequence.current ? { ...prev, metadataLoading: false } : prev))
  }

  const saveQuote = async () => {
    if (!quote) return
    if (!quote.title.trim() || !quote.content.trim()) {
      toast.warning('标题和内容都不能为空')
      return
    }
    setQuote({ ...quote, saving: true })
    const created = await createNote({
      title: quote.title.trim(), content: quote.content.trim(), note_type: 'summary',
      tags: quote.tags.map(t => t.trim()).filter(Boolean).slice(0, 8),
    })
    if (created) {
      await adoptServerNote(created)
      toast.success('已摘录到笔记', { actions: [{ label: '打开笔记', onClick: () => navigate(`/notes?noteId=${created.id}`) }] })
      setQuote(null)
    } else {
      toast.error('创建笔记失败，请稍后重试')
      setQuote(q => (q ? { ...q, saving: false } : q))
    }
  }

  const formatSelectionPrefix = ({ text, material, page }: ReaderSelectionAction) => {
    const title = displayTitle(material.title)
    const loc = page ? `（第 ${page} 页）` : ''
    return `关于《${title}》${loc}的这段原文：\n> ${text}\n\n`
  }

  const activeBinding = chat.conversationBinding
  const sessionSettlement = useConversationSettlement({
    conversationId: routeId,
    messageCount: chat.messages.length,
    disabled: chat.busy,
  })
  const handleSaveChapterMindmap = useMemo(() => {
    const matId = activeBinding?.materialId
    const chId = activeBinding?.chapterId
    if (!matId || !chId) return undefined
    return async (nextSource: string) => {
      await saveChapterMindmap(matId, chId, nextSource)
      void qc.invalidateQueries({ queryKey: ['material', 'workspace', matId] })
    }
  }, [activeBinding?.chapterId, activeBinding?.materialId, qc])

  const startChapterStudyMode = useCallback((
    mode: 'guided' | 'diagnostic',
    meta: { materialTitle: string; chapterTitle: string },
  ) => {
    if (!pendingChapterFocus) return
    const { materialId, chapterId } = pendingChapterFocus
    const sel = getStoredChatModelSelection()
    const openingText = mode === 'guided'
      ? `请先为「${meta.chapterTitle}」画出细粒度思维导图，然后从第 1 个核心知识点开始，用大白话和现实小例子带我学。`
      : `「${meta.chapterTitle}」我之前学过，请直接用交互表单题卡给我出 2–3 道核心测漏题，我提交后你再针对薄弱点精讲。`
    setPendingChapterFocus(null)
    void chat.send(openingText, {
      materialId,
      chapterId,
      studyMode: mode,
      conversationTitle: `${meta.chapterTitle} · ${mode === 'guided' ? '精讲' : '测漏'}`.slice(0, 120),
      providerName: sel.providerName,
      model: sel.model,
      reasoningEffort: readStoredReasoningEffort(),
      webSearch: readStoredChatWebSearch(),
      excludeStudySession: detached,
    })
  }, [chat, detached, pendingChapterFocus])

  const effectiveProjectId = showProjectWorkspace && activeProject ? activeProject.id : projectId
  const buildSendOptions = (v: ComposerSubmit) => ({
    images: v.images,
    providerName: v.providerName,
    model: v.model,
    reasoningEffort: v.reasoningEffort,
    webSearch: v.webSearch,
    skillId: v.skillId,
    projectId: effectiveProjectId,
    materialId: pendingChapterFocus?.materialId,
    chapterId: pendingChapterFocus?.chapterId,
    studyMode: pendingChapterFocus ? ('free' as const) : undefined,
    materialIds: readerOpen && readerMaterialId ? [readerMaterialId] : undefined,
    excludeStudySession: detached,
  })
  const sharedComposerProps = {
    userId: user?.id,
    conversationId: routeId,
    busy: chat.busy || chat.writeBusy,
    streaming: chat.busy,
    onStop: chat.stop,
    queue: chat.queue.map(item => ({ id: item.id, text: item.text, images: item.opts.images })),
    queuePaused: chat.queuePaused,
    onEnqueue: (v: ComposerSubmit) => {
      const ok = chat.enqueue(formatOutgoingWithQuote(v.text), buildSendOptions(v))
      if (ok && replyQuotes.length > 0) setReplyQuotes([])
      return ok
    },
    onSteer: async (v: ComposerSubmit) => {
      const ok = await chat.steer(formatOutgoingWithQuote(v.text), buildSendOptions(v))
      if (ok && replyQuotes.length > 0) setReplyQuotes([])
      return ok
    },
    onSteerQueued: (id: string) => void chat.steerQueued(id),
    onPromoteQueued: chat.promoteQueued,
    onRemoveQueued: chat.removeQueued,
    onResumeQueue: chat.resumeQueue,
    onClearQueue: chat.clearQueue,
    quotes: replyQuotes,
    focusQuote,
    onUpdateQuoteComment: (id: string, comment: string) =>
      setReplyQuotes(prev => prev.map(item => (item.id === id ? { ...item, comment } : item))),
    onRemoveQuote: (id: string) => setReplyQuotes(prev => prev.filter(item => item.id !== id)),
    onClearQuotes: () => setReplyQuotes([]),
    context: context ? { label: context, onRemove: () => setContext(null) } : null,
    showFooterHint: empty,
    onDraftChange: setDraftHasText,
    onStartResizeWidth: startResizeChatWidth,
    onResetWidth: resetChatWidth,
    resizingWidthPx: resizingChatWidthPx,
    onImportRoadmap: (text: string) => navigate('/roadmap', { state: { roadmapOutline: text } }),
    onSubmit: async (v: ComposerSubmit) => {
      const openingProbe =
        activeProbe && chat.messages.length === 0 && v.text.trim()
          ? {
              hook_id: activeProbe.hookId || `probe:${activeProbe.role}:${activeProbe.commitmentId || 'adhoc'}`,
              role: activeProbe.role,
              user_answer: v.text.trim(),
              concept_id: activeProbe.conceptId ?? null,
              commitment_id: activeProbe.commitmentId ?? null,
              nudge_id: activeProbe.nudgeId ?? null,
              prompt_question: activeProbe.question,
            }
          : undefined
      const ok = await chat.sendDraft(formatOutgoingWithQuote(v.text), {
        ...buildSendOptions(v),
        openingProbe,
      })
      if (ok) {
        if (replyQuotes.length > 0) setReplyQuotes([])
        if (activeProbe) setActiveProbe(null)
      }
      return ok
    },
  }

  return (
    <div
      ref={rootRef}
      className={s.root}
      data-reader={readerOpen ? 'open' : undefined}
      data-notes-split={notesSplitOpen ? notesSplitSide : undefined}
      style={{
        '--mx-reader-width': `${readerWidthPct}%`,
        '--mx-notes-width': `${notesWidthPct}%`,
        '--mx-chat-width': `${chatWidthPx}px`,
        '--mx-chat-composer-width': `${Math.max(500, chatWidthPx - 32)}px`,
      } as CSSProperties}
    >
      <CoachDependencyNotice userId={user?.id} />

      <section ref={threadRef} className={s.thread} data-empty={empty || undefined} aria-label="对话">
        <div
          ref={scrollRef}
          className={s.scroller}
          onScroll={e => {
            const el = e.currentTarget
            pinnedToBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 96
          }}
        >
          <CoachBreakNotice userId={user?.id} />
          {chat.loadingConversation ? (
            <div className={s.stream} aria-busy="true">
              <Skeleton width="40%" height={40} radius={14} style={{ marginLeft: 'auto' }} />
              <Skeleton height={16} style={{ marginTop: 28 }} />
              <Skeleton height={16} width="88%" style={{ marginTop: 10 }} />
              <Skeleton height={16} width="72%" style={{ marginTop: 10 }} />
            </div>
          ) : empty && activeProbe ? (
            <div ref={heroRef} className={s.probeStage}>
              <article className={s.openingProbe} role="region" aria-label={tr('教练开场微探针')}>
                <header className={s.probeHead}>
                  <span className={s.probeBadge} data-role={activeProbe.role}>{activeProbe.badge}</span>
                  {activeProbe.evidenceLabel && <span className={s.probeEvidence}>{activeProbe.evidenceLabel}</span>}
                  <button
                    type="button"
                    className={s.probeDismiss}
                    onClick={() => {
                      if (activeProbe.diagnosisProbeId) {
                        void dismissNoteDiagnosisProbe(activeProbe.diagnosisProbeId)
                      }
                      setActiveProbe(null)
                      setContext(null)
                    }}
                  >
                    <X size={13} aria-hidden />
                    {tr('直接自由聊')}
                  </button>
                </header>
                <p className={s.probeQuestion}>{activeProbe.question}</p>
                {(activeProbe.noteExcerpt || activeProbe.materialEvidence) && (
                  <details className={s.probeEvidenceDetails}>
                    <summary>{tr('查看对应的笔记与资料线索')}</summary>
                    <div className={s.probeEvidenceBox}>
                      {activeProbe.noteExcerpt && <p><strong>笔记：</strong>{activeProbe.noteExcerpt}</p>}
                      {activeProbe.materialEvidence && <p><strong>资料：</strong>{activeProbe.materialEvidence}</p>}
                    </div>
                  </details>
                )}
                <p className={s.probeHint}>{tr('在下方直接写下你的想法或猜测，提交后才会开始对话。')}</p>
              </article>
            </div>
          ) : showProjectWorkspace && activeProject ? (
            <ProjectWorkspace
              project={activeProject}
              onOpenConversation={id => navigate(getConversationPath(id))}
              onEditProject={() => {
                setEditingProject(activeProject)
                setProjectDialogOpen(true)
              }}
              onOpenReader={matId => openReaderWithMaterial(matId)}
              onExitProject={() => setProjectId(null)}
              composer={
                <Composer
                  key={`proj-${user?.id}-${activeProject.id}`}
                  ref={composerRef}
                  {...sharedComposerProps}
                  placeholder={`在“${activeProject.name}”中新建聊天`}
                />
              }
            />
          ) : empty && pendingChapterFocus ? (
            <div ref={heroRef} className={s.hero}>
              <ChapterFocusHero
                materialId={pendingChapterFocus.materialId}
                chapterId={pendingChapterFocus.chapterId}
                busy={chat.busy || chat.writeBusy}
                onStartMode={startChapterStudyMode}
                onExit={() => setPendingChapterFocus(null)}
              />
            </div>
          ) : empty ? (
            <div ref={heroRef} className={s.hero}>
              <BrandMark size={36} className={s.editorialMark} />
              <h1 className={s.heroTitle}><CoachPersonaGreeting /></h1>
              <p className={s.heroLead}>
                {tr('今天想弄明白什么？可直接贴一段资料或问题。')}
              </p>
            </div>
          ) : (
            <div ref={streamRef} className={s.stream} aria-live="polite" aria-busy={chat.busy}>
              {activeBinding?.materialId && activeBinding?.chapterId && (
                <ChapterFocusBanner
                  materialId={activeBinding.materialId}
                  chapterId={activeBinding.chapterId}
                  studyMode={activeBinding.studyMode}
                />
              )}
              {routeId !== null && activeBinding?.chapterId && (
                <ChapterContinuationBanner
                  conversationId={routeId}
                  chapterId={activeBinding.chapterId}
                  messageCount={chat.messages.length}
                />
              )}
              {chat.messages.map((m, i) =>
                m.role === 'user' ? (
                  <UserTurn
                    key={m.id ?? i}
                    message={m}
                    highlighted={highlightedMsgId !== null && m.id === highlightedMsgId}
                    disabled={chat.busy}
                    onEdit={next => void chat.editAndResend(i, next, {
                      excludeStudySession: detached,
                      materialIds: readerOpen && readerMaterialId ? [readerMaterialId] : undefined,
                    })}
                  />
                ) : (
                  <CoachTurn
                    key={m.id ?? i}
                    messageId={m.id}
                    highlighted={highlightedMsgId !== null && m.id === highlightedMsgId}
                    turnIndex={i}
                    questionSets={user && m.id ? {
                      userId: user.id, messageId: m.id, blocks: m.ui_blocks,
                      onAppend: (text, source) => composerRef.current?.appendDraft(text, source) ?? false,
                    } : undefined}
                    practiceFeedback={m.turn_id ? practice.data?.filter(row => row.turn_id === m.turn_id) : undefined}
                    content={m.content}
                    status={m.status}
                    failure={m.failure}
                    failureProvider={m.failure_provider}
                    failureModel={m.failure_model}
                    runId={m.turn_id}
                    conversationId={routeId}
                    onResumed={chat.refreshConversation}
                    memoryEvents={m.memory_events}
                    drafts={m.drafts}
                    last={i === lastAssistant && !chat.busy}
                    context={(() => {
                      const isLatest = i === lastAssistant && !chat.busy
                      const msgConsulted = m.consulted
                      const hasMsgConsulted = Boolean(
                        msgConsulted?.materials?.length
                        || msgConsulted?.notes?.length
                        || msgConsulted?.memories?.length
                        || msgConsulted?.web?.length
                        || msgConsulted?.notice,
                      )
                      const memories = hasMsgConsulted ? (msgConsulted?.memories ?? []) : (isLatest ? chat.turn.memories : [])
                      const notes = hasMsgConsulted ? (msgConsulted?.notes ?? []) : (isLatest ? chat.turn.notes : [])
                      const web = hasMsgConsulted ? (msgConsulted?.web ?? []) : (isLatest ? chat.turn.web : [])
                      const materials = hasMsgConsulted ? (msgConsulted?.materials ?? []) : (isLatest ? chat.turn.materials : [])
                      const notice = hasMsgConsulted ? msgConsulted?.notice : (isLatest ? chat.turn.notice : undefined)
                      const hasAnySources = Boolean(memories.length || notes.length || web.length || materials.length || notice)
                      if (m.timeline?.length || m.process?.length || hasAnySources) {
                        return {
                          memories,
                          notes,
                          web,
                          materials,
                          notice,
                          process: m.process || (isLatest ? chat.turn.process : []),
                          timeline: m.timeline ?? (isLatest ? chat.turn.timeline : undefined),
                          execution: m.execution ?? (isLatest ? chat.turn.execution : undefined),
                          drafts: m.drafts || (isLatest ? chat.turn.drafts : []),
                          stopReason: m.stop_reason ?? (isLatest ? chat.turn.stopReason : undefined),
                        }
                      }
                      return isLatest ? chat.turn : undefined
                    })()}
                    onRegenerate={chat.busy ? undefined : () => void chat.regenerate(i, {
                      excludeStudySession: detached,
                      materialIds: readerOpen && readerMaterialId ? [readerMaterialId] : undefined,
                    })}
                    onBranch={chat.busy ? undefined : () => void chat.branchAt(i)}
                    onQuote={() => beginQuote(m.content, chat.messages.slice(0, i).reverse().find(turn => turn.role === 'user')?.content)}
                    onSideAsk={(term, excerpt) => void launchSideThread(term, excerpt, null, i)}
                    onOpenMaterial={openReaderWithMaterial}
                    onImportRoadmap={() => navigate('/roadmap', { state: { roadmapOutline: m.content } })}
                    onOpenRoadmapDraft={path => navigate(path)}
                    onConnectAI={() => setConnectAI(true)}
                    onSaveMindmap={handleSaveChapterMindmap}
                    onSettleSession={
                      i === lastAssistant && !chat.busy && routeId !== null && chat.messages.length >= 2
                        ? () => void sessionSettlement.handleSettle()
                        : undefined
                    }
                    settlingSession={i === lastAssistant ? sessionSettlement.settling : undefined}
                    unsettledCount={i === lastAssistant ? sessionSettlement.unsettled : undefined}
                  />
                ),
              )}
              {chat.busy && <CoachTurn content={chat.streaming} streaming context={chat.turn}
                runId={chat.turn.execution?.runId} conversationId={routeId}
                drafts={chat.turn.drafts} />}
              {!chat.busy && parked && (
                <Button size="sm" variant="ghost" onClick={() => {
                  qc.setQueryData<SideThreadItem[]>(['side-threads', 'all'], old => [parked, ...(old ?? []).filter(t => t.id !== parked.id)])
                  useCompanion.getState().openSideThread(parked.id)
                }}>
                  {tr('接上相关追问：')}{(parked.parked_question || parked.term).slice(0, 60)}
                </Button>
              )}
              {routeId !== null && chat.messages.length >= 2 && !chat.busy && (
                <SessionSettlementBar
                  conversationId={routeId}
                  messageCount={chat.messages.length}
                  disabled={chat.busy}
                  onJumpToMessage={jumpToMessage}
                  settlement={sessionSettlement}
                  hideIdleBar
                />
              )}
              <SelectionPopover
                target={selectionTarget}
                onComment={(_term, excerpt) => appendReplyQuote(excerpt)}
                onSideAsk={(term, excerpt) => void launchSideThread(term, excerpt, null, selectionTarget?.turnIndex)}
                onAddToNote={selectedText => {
                  const idx = selectionTarget?.turnIndex
                  const userCtx = typeof idx === 'number' && idx >= 0
                    ? chat.messages.slice(0, idx).reverse().find(turn => turn.role === 'user')?.content
                    : undefined
                  beginQuote(selectedText, userCtx)
                }}
                onDismiss={dismissSelection}
              />
            </div>
          )}
        </div>

        {sessionId && !detached && (
          <div className={s.studyCapsuleWrap}>
            <div className={s.studyCapsule} role="status">
              <span className={s.studyCapsuleDot} aria-hidden="true" />
              <span className={s.studyCapsuleText}>
                {trf('计入「{0}」· {1} 分钟', [
                  activeStudy.data?.task?.title ?? '',
                  Math.floor((activeStudy.data?.elapsed_seconds ?? 0) / 60),
                ])}
              </span>
              <Button
                size="sm"
                variant="editorial"
                className={s.studyCapsuleDetach}
                aria-label={tr('这次对话不计入这段学习')}
                title={tr('这次对话不计入这段学习')}
                onClick={() => {
                  if (!detachKey) return
                  if (routeId !== null) sessionStorage.setItem(detachKey, '1')
                  setDetachedKey(detachKey)
                }}
              >
                {tr('暂不计入')}
              </Button>
            </div>
          </div>
        )}
        {!showProjectWorkspace && (
          <Composer
            key={user?.id}
            ref={composerRef}
            {...sharedComposerProps}
          />
        )}
        {empty && !activeProject && !activeProbe && !draftHasText && !hooksMuted && visibleHooks.length > 0 && (
          <div className={s.focusHooks} aria-label={tr('可选起手问题')}>
            <div className={s.focusHookRow}>
              {visibleHooks.map(hook => (
                <button
                  key={hook.hook_id}
                  type="button"
                  className={s.focusHook}
                  data-role={hook.role}
                  onClick={() => openHookProbe(hook)}
                >
                  {hook.role === 'check' ? <Lightbulb size={14} aria-hidden /> : <Compass size={14} aria-hidden />}
                  <span className={s.focusHookBody}>
                    <span className={s.focusHookMeta}>
                      <span>{hook.badge || (hook.role === 'check' ? tr('1 分钟回想') : tr('关联延展'))}</span>
                      {hook.evidence_label && <span className={s.focusHookEvidence}>· {hook.evidence_label}</span>}
                    </span>
                    <span className={s.focusHookTitle}>{hook.title}</span>
                  </span>
                </button>
              ))}
            </div>
            <button type="button" className={s.focusMute} onClick={muteHooksToday}>
              {tr('今天不提问')}
            </button>
          </div>
        )}
      </section>

      <ProjectDialog
        open={projectDialogOpen}
        project={editingProject}
        onOpenChange={open => {
          setProjectDialogOpen(open)
          if (!open) setEditingProject(null)
        }}
        onSaved={(saved, isNew) => {
          if (isNew) {
            setProjectId(saved.id)
            if (routeId !== null) navigate('/')
          }
        }}
      />

      {readerOpen && (
        <div className={s.readerPane}>
          <SourceReaderPanel
            materialId={readerMaterialId}
            targetPage={readerPageTarget?.page ?? null}
            targetPageKey={readerPageTarget?.key}
            onSelectMaterial={id => {
              setReaderMaterialId(id)
              setReaderPageTarget(null)
            }}
            onClose={() => setReaderOpen(false)}
            onOpenInLibrary={id => navigate(id > 0 ? `/materials?id=${id}` : '/materials?upload=1')}
            onAskSelection={payload => {
              composerRef.current?.fill(`${formatSelectionPrefix(payload)}请帮我解释这段内容：`)
              composerRef.current?.focus()
            }}
            onDeepReadSelection={payload => {
              const currentModel = getStoredChatModelSelection()
              void chat.send(`${formatSelectionPrefix(payload)}帮我精读这段内容`, {
                projectId,
                materialIds: [payload.material.id],
                skillId: 'deepread',
                excludeStudySession: detached,
                webSearch: readStoredChatWebSearch(),
                reasoningEffort: readStoredReasoningEffort(),
                providerName: currentModel.providerName,
                model: currentModel.model,
              })
            }}
            onQuoteSelection={payload => {
              const title = displayTitle(payload.material.title)
              beginQuote(payload.text, payload.page ? `${title} 第 ${payload.page} 页` : title)
            }}
            onSideAskSelection={payload => {
              const term = payload.text.length <= 48 ? payload.text : payload.text.slice(0, 48)
              void launchSideThread(term, payload.text, payload.material.id)
            }}
            onAskPdfPage={async payload => {
              const title = displayTitle(payload.material.title)
              try {
                const dataUrl = await new Promise<string>((resolve, reject) => {
                  const reader = new FileReader()
                  reader.onload = () => resolve(String(reader.result || ''))
                  reader.onerror = () => reject(new Error(tr('读取当前页截图失败')))
                  reader.readAsDataURL(payload.blob)
                })
                const currentModel = getStoredChatModelSelection()
                const prompt = `帮我精讲《${title}》第 ${payload.page} 页的核心内容`
                await chat.send(prompt, {
                  images: [dataUrl],
                  projectId,
                  materialIds: [payload.material.id],
                  excludeStudySession: detached,
                  webSearch: readStoredChatWebSearch(),
                  reasoningEffort: readStoredReasoningEffort(),
                  providerName: currentModel.providerName,
                  model: currentModel.model,
                })
              } catch (err) {
                toast.error(getApiErrorMessage(err, tr('当前页截图发送失败，请稍后重试')))
              }
            }}
            onQuickSkill={(skillId, material) => {
              const title = displayTitle(material.title)
              const currentModel = getStoredChatModelSelection()
              const prompt = skillId === 'mindmap'
                ? `为《${title}》整理核心知识思维导图`
                : `带我精读《${title}》`
              void chat.send(prompt, {
                projectId,
                materialIds: [material.id],
                skillId,
                excludeStudySession: detached,
                webSearch: readStoredChatWebSearch(),
                reasoningEffort: readStoredReasoningEffort(),
                providerName: currentModel.providerName,
                model: currentModel.model,
              })
            }}
            onResizeStart={startResizeReader}
          />
        </div>
      )}

      {notesSplitOpen && (
        <div className={s.notesPane}>
          <CoachNotesSplitPanel
            side={notesSplitSide}
            defaultNoteTitle={threadTitle ?? activeProject?.name ?? null}
            pendingBlock={pendingNoteBlock}
            onPendingBlockConsumed={() => setPendingNoteBlock(null)}
            onToggleSide={toggleNotesSplitSide}
            onOpenFullNotes={noteId => {
              navigate(noteId ? `/notes?noteId=${encodeURIComponent(String(noteId))}` : '/notes')
            }}
            onClose={() => setNotesSplitOpen(false)}
            onResizeStart={startResizeNotes}
          />
        </div>
      )}

      <Dialog open={connectAI} onOpenChange={setConnectAI} title="连接 AI" width={38}>
        <ConnectAIPanel onConnected={() => setConnectAI(false)} onSkip={() => setConnectAI(false)} />
      </Dialog>

      <WriteDraftDialog
        draft={chat.writeDraft}
        busy={chat.writeBusy}
        onChange={chat.setWriteDraft}
        onCancel={chat.cancelWrite}
        onConfirm={() => chat.writeDraft && void chat.confirmWrite(chat.writeDraft, projectId)}
      />

      <Dialog
        open={!!quote}
        onOpenChange={v => !v && !quote?.saving && setQuote(null)}
        width={38}
        title="摘录到笔记"
        description="把这段回答保存成一条笔记，之后教练回答时也能引用它。"
        footer={
          <>
            <Button variant="ghost" onClick={() => setQuote(null)} disabled={quote?.saving}>
              取消
            </Button>
            <Button variant="primary" loading={quote?.saving} onClick={() => void saveQuote()} icon={<Brain />}>
              保存为笔记
            </Button>
          </>
        }
      >
        {quote && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <Field label="标题" htmlFor="quote-title">
              <Input id="quote-title" value={quote.title} onChange={e => setQuote({ ...quote, title: e.target.value, titleEdited: true })} />
            </Field>
            <Field label="标签（使用逗号分隔，最多8个）" htmlFor="quote-tags">
              <Input id="quote-tags" value={quote.tags.join('，')} onChange={e => setQuote({
                ...quote, tags: e.target.value.split(/[,，]/).slice(0, 8), tagsEdited: true,
              })} />
            </Field>
            {quote.metadataLoading && <small role="status">正在推荐标题与标签…（可以直接修改）</small>}
            <Field label="内容" htmlFor="quote-content">
              <Textarea id="quote-content" reading autoGrow maxHeight={360} value={quote.content} onChange={e => setQuote({ ...quote, content: e.target.value })} />
            </Field>
          </div>
        )}
      </Dialog>
    </div>
  )
}

export const CoachPageIcon = MessagesSquare
