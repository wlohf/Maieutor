import { tr, trf } from '../../i18n'
import { Suspense, lazy, memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode, type RefObject } from 'react'
import { useQuery } from '@tanstack/react-query'
import { qk, queryClient } from '../../app/queryClient'
import { useRightRailObstruction } from '../../app/shell/shellStore'
import { getCurrentStudySession } from '../../services/studySessionApi'
import { createSideThread } from '../../services/sideThreadsApi'
import { createNote } from '../../services/noteApi'
import { adoptServerNote } from '../../sync/adoptServerNote'
import { uploadImage } from '../../services/imageApi'
import { stagePendingCoachImages } from '../../services/chatSession'
import { ChapterQuizDialog } from '../learning/ChapterQuizDialog'
import { MaterialWorkspacePanel } from './MaterialWorkspacePanel'
import { BookDistillationBar, ChapterDistillationBar } from './DistillationProgressBar'
import { ScannedPdfOcrBar } from './ScannedPdfOcrBar'
import { SelectionPopover, type SelectionTarget } from '../coach/SelectionPopover'
import { useCompanion } from '../companion/companionStore'
import { useNavigate, useSearchParams } from 'react-router-dom'
import {
  ArrowLeft,
  Check,
  ChevronDown,
  CircleAlert,
  CircleCheck,
  Eye,
  FileText,
  FileUp,
  FolderKanban,
  GraduationCap,
  Info,
  MessageSquareText,
  MoreHorizontal,
  PanelLeftOpen,
  PanelRightClose,
  PanelRightOpen,
  Pencil,
  RefreshCw,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react'
import {
  ActionStrip,
  Button,
  Checkbox,
  Confirm,
  Dialog,
  Empty,
  IconButton,
  InlineEditableTitle,
  MasteryPips,
  Menu,
  Notice,
  Segmented,
  Skeleton,
  Tooltip,
  toast,
} from '../../ui'
import { ImageLightbox } from '../../ui/ImageLightbox'
import { Prose } from '../../ui/Prose'
import { useReadingPrefs } from '../../ui/useReadingPrefs'
import { ReadingPrefsPopover } from '../../ui/ReadingPrefsPopover'
import { CompactOutlinePopover, DocumentOutlineRail, scrollToOutlineEntry, useOutlineScrollSpy } from '../../ui/DocumentOutline'
import { replaceMindmapBlockInMarkdown, sliceMarkdownSafely } from '../../lib/markdownVisuals'
import { PdfCanvasViewer } from './PdfCanvasViewer'
import { ReadingRuler } from './ReadingRuler'
import { materialAssetUrl, materialFileUrl, updateMaterialDocRole, type MaterialChapter, type MaterialDocRole, type MaterialItem, type MaterialPatch } from '../../services/materialApi'
import type { ChatProject } from '../../services/conversationApi'
import { apiFetch, ApiRequestError, getApiErrorMessage } from '../../services/apiClient'
import type { ChapterProgressSnapshot, scheduleMaterialRoute } from '../../services/learningApi'
import { ConceptDotsMini, useSinceLastVisit } from '../../ui/ConceptProgress'
import { useAuthStore } from '../../stores/authStore'
import { StudyBar } from './StudyBar'
import { getLocale } from '../../i18n'
import { shortDate } from '../../lib/dates'
import { DOC_ROLE_OPTIONS, KIND_META, displayTitle, docRoleLabel, formatCount, headingId, kindOf, normalizeDocRole, outlineOf, readinessOf, readingMinutes, stripLeadingTitle, textLength, type OutlineEntry } from './materialModel'
import { buildMaterialTitle, parseMaterialPath } from './folderDrop'
import { useMaterialDetail } from './useMaterials'
import s from './materials.module.css'

const MarkdownLiveEditor = lazy(() =>
  import('../../ui/MarkdownLiveEditor').then(m => ({ default: m.MarkdownLiveEditor })),
)

/** Longest text rendered at once; beyond this the reader offers to show more. */
const RENDER_CHUNK = 60_000

interface LessonEntry {
  exercise?: { question: string; line: number }
  chapter_id: number | null
  chapter_title: string | null
  excerpt: string
  source_position: { page_start?: number | null } | null
  action: { kind: string; prompt_preview: string } | null
}

function normalizeMatchText(value: string): string {
  return value.toLocaleLowerCase().replace(/[^\p{L}\p{N}]/gu, '')
}

function closestMaterialProseBody(node: Node | null, root: HTMLElement): HTMLElement | null {
  const el = node instanceof HTMLElement ? node : node?.parentElement ?? null
  const found = el?.closest<HTMLElement>('[data-material-prose-body="true"]') ?? null
  return found && root.contains(found) ? found : null
}

function useMaterialTextSelection(
  containerRef: RefObject<HTMLElement | null>,
  scrollRef: RefObject<HTMLElement | null>,
  enabled: boolean,
): { target: SelectionTarget | null; dismiss: () => void } {
  const [target, setTarget] = useState<SelectionTarget | null>(null)
  const dismiss = useCallback(() => setTarget(null), [])

  useEffect(() => {
    if (!enabled) {
      setTarget(null)
      return
    }
    let raf = 0
    const evaluate = () => {
      const container = containerRef.current
      if (!container) return
      const sel = window.getSelection()
      if (!sel || sel.isCollapsed || sel.rangeCount === 0) {
        setTarget(null)
        return
      }
      const rawRange = sel.getRangeAt(0)
      const startBody = closestMaterialProseBody(rawRange.startContainer, container)
      const endBody = closestMaterialProseBody(rawRange.endContainer, container)
      const body = startBody ?? endBody
      if (!body) {
        setTarget(null)
        return
      }
      const startIn = body.contains(rawRange.startContainer)
      const endIn = body.contains(rawRange.endContainer)
      let targetRange = rawRange
      if (!startIn || !endIn) {
        const clamped = rawRange.cloneRange()
        if (!startIn && body.firstChild) clamped.setStartBefore(body.firstChild)
        if (!endIn && body.lastChild) clamped.setEndAfter(body.lastChild)
        targetRange = clamped
      }
      const raw = targetRange.toString().replace(/\s+/g, ' ').trim()
      if (raw.length < 2 || raw.length > 1500) {
        setTarget(null)
        return
      }
      let rangeRect = targetRange.getBoundingClientRect()
      if (rangeRect.width === 0 && rangeRect.height === 0) {
        const rects = targetRange.getClientRects()
        if (!rects.length) return
        rangeRect = rects[0]
      }
      const scroller = scrollRef.current
      const minVisibleTop = scroller ? Math.max(8, scroller.getBoundingClientRect().top + 10) : 64
      const capsuleHeight = 44
      const gap = 10
      const canPlaceAbove = rangeRect.top - minVisibleTop >= capsuleHeight + gap
      const placement: 'top' | 'bottom' = canPlaceAbove ? 'top' : 'bottom'
      const top = canPlaceAbove ? rangeRect.top - capsuleHeight - gap : rangeRect.bottom + gap
      const left = rangeRect.left + rangeRect.width / 2
      const term = raw.length <= 36 ? raw : `${raw.slice(0, 36)}…`
      setTarget({ text: raw, term, top, left, placement })
    }

    const schedule = (event: Event) => {
      const node = event.target as HTMLElement | null
      if (node?.closest?.('[data-side-pick-popover]')) return
      if (event.type === 'keyup') {
        const key = (event as KeyboardEvent).key
        if (key === 'Escape') return
        if (node && ['INPUT', 'TEXTAREA'].includes(node.tagName)) return
      }
      window.cancelAnimationFrame(raf)
      raf = window.requestAnimationFrame(evaluate)
    }

    document.addEventListener('mouseup', schedule)
    document.addEventListener('touchend', schedule)
    document.addEventListener('keyup', schedule)
    return () => {
      window.cancelAnimationFrame(raf)
      document.removeEventListener('mouseup', schedule)
      document.removeEventListener('touchend', schedule)
      document.removeEventListener('keyup', schedule)
    }
  }, [containerRef, scrollRef, enabled])

  return { target, dismiss }
}

export interface MaterialOutlineBridge {
  materialId: number
  title: string
  items: OutlineEntry[]
  active: number
  progressPct: number
  chapters?: MaterialChapter[]
  canShow: boolean
  onJump: (entry: OutlineEntry, index: number) => void
  onStudyChapter?: (chapterId: number) => void
}

type PendingMaterialDraft = {
  kind: 'conflict' | 'error'
  title: string
  content: string
  message: string
}

type MaterialSaveChainState = {
  chain: Promise<unknown>
  fromRevision?: string
  revision?: string
  raw?: string
  fullTitle?: string
  leafTitle?: string
  conflicted?: boolean
}

const materialSaveChains = new Map<string, MaterialSaveChainState>()

function materialChainKey(owner: number | undefined, material: MaterialItem) {
  return `${owner ?? 'anon'}:${material.id}:${material.created_at ?? ''}`
}

function conflictDraftKey(owner: number | undefined, material: MaterialItem) {
  return ['material-draft-conflict', owner, material.id, material.created_at] as const
}

interface ReaderProps {
  material: MaterialItem
  projects: ChatProject[]
  /** Whether an embedding model is configured, so a semantic index can be built. */
  semanticAvailable: boolean
  initialEditing?: boolean
  /** True when hosted inside MaterialsPage whose left pane integrates the TOC face. */
  tocEmbeddedInShelf?: boolean
  /** Mirrors live outline/chapter state back to the left pane TOC face. */
  onOutlineStateChange?: (state: MaterialOutlineBridge | null) => void
  /** External files are currently being dragged over the materials workspace. */
  draggingFiles?: boolean
  onExpandShelf?: () => void
  onBack: () => void
  onRemove: (m: MaterialItem) => Promise<void>
  onRetryIndex: (m: MaterialItem) => Promise<void>
  onSetProjects: (m: MaterialItem, ids: number[]) => Promise<void>
  onStartLearning: (m: MaterialItem, chapterIds: number[]) => ReturnType<typeof scheduleMaterialRoute>
  onSave?: (m: MaterialItem, data: MaterialPatch) => Promise<MaterialItem>
  onConsumedInitialEdit?: () => void
  onSearchContent?: (query: string) => void
}

function isOutlineSkeletonOnly(text: string): boolean {
  const lines = text
    .split(/\r?\n/)
    .map(line => line.trim())
    .filter(Boolean)
  if (lines.length === 0) return true
  if (lines[0] !== '## 目录骨架') return false
  return lines.slice(1).every(line => /^[-*]\s+.+\(P\.\d+[–-]\d+\)$/.test(line))
}

function matchOutlineChapter(
  entry: OutlineEntry,
  outlineIndex: number,
  outlineItems: OutlineEntry[],
  list: MaterialChapter[] | undefined,
): MaterialChapter | null {
  if (!list || list.length === 0) return null
  const needle = entry.text.trim()
  const exact = list.filter(ch => ch.title.trim() === needle)
  if (exact.length === 1) return exact[0]
  if (exact.length > 1) {
    let rank = 0
    for (let i = 0; i < outlineIndex && i < outlineItems.length; i += 1) {
      if (outlineItems[i].text.trim() === needle) rank += 1
    }
    if (rank < exact.length) return exact[rank]
    const targetRatio = outlineItems.length > 1 ? outlineIndex / (outlineItems.length - 1) : 0
    return exact.reduce((best, ch) => {
      const chIdx = list.indexOf(ch)
      const bestIdx = list.indexOf(best)
      const chRatio = list.length > 1 ? chIdx / (list.length - 1) : 0
      const bestRatio = list.length > 1 ? bestIdx / (list.length - 1) : 0
      return Math.abs(chRatio - targetRatio) < Math.abs(bestRatio - targetRatio) ? ch : best
    })
  }
  return null
}

export const MaterialReader = memo(function MaterialReader({
  material,
  projects,
  semanticAvailable,
  initialEditing = false,
  tocEmbeddedInShelf = false,
  onOutlineStateChange,
  draggingFiles = false,
  onExpandShelf,
  onBack,
  onRemove,
  onRetryIndex,
  onSetProjects,
  onStartLearning,
  onSave,
  onConsumedInitialEdit,
  onSearchContent,
}: ReaderProps) {
  const navigate = useNavigate()
  const [routeParams] = useSearchParams()
  const linkedTaskId = Number(routeParams.get('task'))
  const linkedChapterId = Number(routeParams.get('chapter') ?? routeParams.get('chapter_id'))
  const validLinkedTask = Number.isSafeInteger(linkedTaskId) && linkedTaskId > 0
  const validLinkedChapter = Number.isSafeInteger(linkedChapterId) && linkedChapterId > 0
  const { detail, chapters } = useMaterialDetail(material.id)
  const [removing, setRemoving] = useState(false)
  const [quizChapterId, setQuizChapterId] = useState<number | null>(null)
  const [readingChapterId, setReadingChapterId] = useState<number | null>(null)
  const currentStudy = useQuery({queryKey: qk.currentStudySession, queryFn: getCurrentStudySession})
  const [projectsOpen, setProjectsOpen] = useState(false)
  const [retrying, setRetrying] = useState(false)
  const [imageLightboxOpen, setImageLightboxOpen] = useState(false)
  const [currentPdfPage, setCurrentPdfPage] = useState(1)
  const [docRoleChoice, setDocRoleChoice] = useState<{ materialId: number; role: MaterialDocRole } | null>(null)
  const [updatingRole, setUpdatingRole] = useState(false)
  const [startingLesson, setStartingLesson] = useState(false)
  const urlView = routeParams.get('view')
  const [readerViewChoice, setReaderViewChoice] = useState<{ materialId: number; view: 'read' | 'overview' } | null>(null)
  const defaultReaderView = kindOf(material) !== 'image' && (
    urlView === 'mindmap' || urlView === 'roadmap' || urlView === 'overview'
    || (material.content_status === 'partial' && material.outline_status === 'ready')
  )
    ? 'overview' : 'read'
  const readerView =
    readerViewChoice && readerViewChoice.materialId === material.id ? readerViewChoice.view : defaultReaderView
  const setReaderView = useCallback((nextView: 'read' | 'overview') => {
    setReaderViewChoice({ materialId: material.id, view: nextView })
  }, [material.id])
  const [pdfChoice, setPdfChoice] = useState<{ materialId: number; mode: 'text' | 'pdf' } | null>(null)
  const [clickedOutline, setClickedOutline] = useState<{ materialId: number; entry: OutlineEntry; index: number } | null>(null)
  const [limit, setLimit] = useState(RENDER_CHUNK)
  const [pendingJump, setPendingJump] = useState<OutlineEntry | null>(null)
  const manualChapter = useRef<number | null>(null)
  const scrollRef = useRef<HTMLDivElement | null>(null)
  const articleRef = useRef<HTMLElement | null>(null)

  const quiz = () => {
    const available = chapters.data ?? []
    const active = currentStudy.data?.task?.material_id === material.id ? currentStudy.data.session?.chapter_id : null
    const selected = available.find(ch => ch.id === active)
      ?? available.find(ch => ch.id === readingChapterId)
      ?? available.find(ch => validLinkedChapter && ch.id === linkedChapterId)
      ?? available.find(ch => (ch.mastery_level == null || ch.mastery_level < 80))
      ?? available[0]
    if (selected) { setQuizChapterId(selected.id); return }
    const en = getLocale() === 'en-US'
    toast.info(en ? 'No chapter is available. Continue in coach chat; this will not change review dates.' : '暂无可测章节，将在教练聊天中练习，不会改变复习排期。')
    ask(en ? `Quiz me on "${title}".` : `根据《${title}》出几道题考考我`)
  }

  const kind = kindOf(material)
  const owner = useAuthStore(state => state.user?.id)
  const requestedChapter = validLinkedChapter ? linkedChapterId : null
  const lesson = useQuery({
    queryKey: ['material-first-lesson', owner, material.id, requestedChapter, material.updated_at],
    queryFn: () => apiFetch<LessonEntry>(`/api/materials/${material.id}/first-lesson${requestedChapter ? `?chapter_id=${requestedChapter}` : ''}`),
    enabled: kind !== 'image',
    retry: false,
  })
  const parsedPath = useMemo(() => parseMaterialPath(material.title), [material.title])
  const leafTitle = displayTitle(parsedPath.name)
  const title = displayTitle(material.title)
  const full = detail.data?.id === material.id ? detail.data : undefined
  const raw = full ? full.content ?? '' : material.content ?? ''
  const isEditableDoc = (kind === 'md' || kind === 'txt') && Boolean(onSave && full?.content_revision)
    && !detail.isError && !detail.isLoading && !['pending', 'partial', 'failed'].includes(full?.content_status ?? '')
  const baseRevision = useRef(full?.content_revision)
  const [editing, setEditing] = useState(() => Boolean(initialEditing && isEditableDoc))
  const [draftTitle, setDraftTitle] = useState(leafTitle)
  const [draftContent, setDraftContent] = useState(raw)
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState<string | null>(null)
  const conflictKey = conflictDraftKey(owner, material)
  const pendingDraft = queryClient.getQueryData<PendingMaterialDraft>(conflictKey)
  const [, setSyncRev] = useState(0)
  const lastSyncedRawRef = useRef(raw)
  const lastSyncedTitleRef = useRef(leafTitle)
  const lastSyncedFullTitleRef = useRef(material.title)
  const mountedRef = useRef(true)
  const onSaveRef = useRef(onSave)
  onSaveRef.current = onSave
  const activeMaterialIdRef = useRef(material.id)
  activeMaterialIdRef.current = material.id
  const saveTimerRef = useRef<number | null>(null)
  const saveFlightRef = useRef<Promise<boolean> | null>(null)
  const failedSaveSigRef = useRef<string | null>(null)
  const latestEditRef = useRef({
    material,
    parsedFolder: parsedPath.folder,
    parsedName: parsedPath.name,
    raw,
    draftTitle,
    draftContent,
    editing,
    isEditableDoc,
  })
  // Only refresh latestEditRef while rendering the SAME material so material.id switch
  // cleanup always sees the previous material's exact snapshot and never cross-overwrites.
  if (latestEditRef.current.material.id === material.id) {
    latestEditRef.current = {
      material,
      parsedFolder: parsedPath.folder,
      parsedName: parsedPath.name,
      raw,
      draftTitle,
      draftContent,
      editing,
      isEditableDoc,
    }
  }
  const dirty =
    isEditableDoc
    && latestEditRef.current.material.id === material.id
    && (draftTitle.trim() !== lastSyncedTitleRef.current || draftContent !== lastSyncedRawRef.current)
  // The page title already names the material; skip a first heading that repeats it.
  const isMarkdown = kind === 'md' || kind === 'html' || kind === 'docx' || kind === 'pptx' || kind === 'epub'
  const previewHeading = isMarkdown && lesson.data?.excerpt?.match(/^ {0,3}#{1,6}[ \t]+([^\r\n]+)/)?.[1].trim()
  const content = useMemo(() => (isMarkdown ? stripLeadingTitle(raw, material.title) : raw), [isMarkdown, raw, material.title])
  // Prefer the continuously polled retrieval_projection from the shelf list so
  // indexing progress and completion reflect immediately instead of waiting on
  // the 5-minute detail cache.
  const latestProjection = material.retrieval_projection ?? detail.data?.retrieval_projection
  const ready = readinessOf(
    {
      title: material.title,
      file_type: detail.data?.file_type ?? material.file_type,
      content_status: detail.data?.content_status ?? material.content_status,
      retrieval_projection: latestProjection,
    },
    semanticAvailable,
  )
  const outline = useMemo(() => (isMarkdown ? outlineOf(content) : []), [content, isMarkdown])
  const [outlineRailOpen, setOutlineRailOpen] = useState<boolean>(() => {
    try {
      const stored = window.localStorage.getItem('maieutor:reader-outline-open')
      if (stored === '0') return false
      if (stored === '1') return true
      if (tocEmbeddedInShelf) {
        return typeof window !== 'undefined' && window.innerWidth >= 1520
      }
      return true
    } catch {
      return !tocEmbeddedInShelf
    }
  })
  const toggleOutlineRail = useCallback(() => {
    setOutlineRailOpen(prev => {
      const next = !prev
      try {
        window.localStorage.setItem('maieutor:reader-outline-open', next ? '1' : '0')
      } catch {
        /* ignore storage errors */
      }
      return next
    })
  }, [])
  const showReadinessStrip =
    ready.key === 'indexing'
    || ready.canRetry
    || ready.tone === 'danger'
    || ready.tone === 'warning'
  const readinessStripRef = useRef<HTMLDivElement | null>(null)
  useLayoutEffect(() => {
    if (ready.key !== 'indexing') return
    const bar = readinessStripRef.current?.querySelector('[role="progressbar"]')
    if (bar && !bar.getAttribute('aria-label')) {
      bar.setAttribute('aria-label', '语义索引进度')
    }
  }, [ready.key, ready.progress?.percent])
  const shown = useMemo(
    () => (isMarkdown ? sliceMarkdownSafely(content, limit) : content.length > limit ? content.slice(0, limit) : content),
    [content, isMarkdown, limit],
  )
  const { prefs: readingPrefs, update: updateReadingPrefs, styleVars: readingStyleVars } = useReadingPrefs()
  const [barScrolled, setBarScrolled] = useState(false)
  const [barTitleVisible, setBarTitleVisible] = useState(false)
  const hasOutlineRail = !editing && readerView === 'read' && outline.length >= 2
  const canShowOutlineRail = !editing && readerView === 'read' && (outline.length >= 2 || (chapters.data?.length ?? 0) > 0)
  const showOutlineRail = canShowOutlineRail && outlineRailOpen
  useRightRailObstruction(showOutlineRail)
  const { active: activeOutlineIdx, jumpTo: jumpToOutline, progressPct } = useOutlineScrollSpy({
    items: hasOutlineRail ? outline : [],
    scrollRoot: scrollRef,
    offsetPx: validLinkedTask ? 128 : 96,
  })
  const outlineJumpHandlerRef = useRef<(entry: OutlineEntry, idx: number) => void>(() => {})
  const studyChapterHandlerRef = useRef<(chapterId: number) => void>(() => {})
  const stableOutlineJump = useCallback((entry: OutlineEntry, idx: number) => {
    outlineJumpHandlerRef.current(entry, idx)
  }, [])
  const stableStudyChapter = useCallback((chapterId: number) => {
    studyChapterHandlerRef.current(chapterId)
  }, [])

  useEffect(() => {
    const root = scrollRef.current
    if (!root) return
    let raf = 0
    const syncBar = () => {
      raf = 0
      const top = root.scrollTop
      setBarScrolled(prev => {
        const next = top > 12
        return prev === next ? prev : next
      })
      setBarTitleVisible(prev => {
        const next = top > 130
        return prev === next ? prev : next
      })
    }
    const onScroll = () => {
      if (raf) return
      raf = window.requestAnimationFrame(syncBar)
    }
    root.addEventListener('scroll', onScroll, { passive: true })
    syncBar()
    return () => {
      root.removeEventListener('scroll', onScroll)
      if (raf) window.cancelAnimationFrame(raf)
    }
  }, [material.id, readerView, editing])

  const handleSaveMindmapToDoc = useMemo(() => {
    if (!isEditableDoc || !onSave) return undefined
    return async (nextSource: string, prevSource?: string) => {
      const updated = replaceMindmapBlockInMarkdown(raw, nextSource, prevSource)
      if (updated === null) {
        throw new Error('未在文档中找到对应的思维导图代码块')
      }
      const saved = await onSave(material, { content: updated, expected_content_revision: full?.content_revision ?? undefined })
      baseRevision.current = saved.content_revision
      lastSyncedRawRef.current = updated
      setDraftContent(updated)
    }
  }, [isEditableDoc, material, onSave, raw, full?.content_revision])
  // No extraction is not a failure to read the original (e.g. scanned PDFs).
  // Pure bookmarkless scanned PDFs only carry a placeholder "## 目录骨架" until OCR runs,
  // so default them directly to the original PDF view where single-page OCR & visual capture work immediately.
  const isPureScannedWithoutText =
    kind === 'pdf' &&
    (detail.data?.outline_status ?? material.outline_status) === 'scanned' &&
    isOutlineSkeletonOnly(content)
  const pdfViewMode = pdfChoice?.materialId === material.id
    ? pdfChoice.mode
    : isPureScannedWithoutText
      ? 'pdf'
      : detail.isLoading && material.content_status !== 'failed'
        ? 'text'
        : content.trim()
          ? 'text'
          : 'pdf'
  const setPdfViewMode = (mode: 'text' | 'pdf') => setPdfChoice({ materialId: material.id, mode })
  const canAdjustReading = !editing && readerView === 'read' && kind !== 'image' && !(kind === 'pdf' && pdfViewMode === 'pdf')
  const projectById = useMemo(() => new Map(projects.map(p => [p.id, p])), [projects])
  const myProjects = (material.project_ids ?? []).map(id => projectById.get(id)).filter((p): p is ChatProject => Boolean(p))

  const flushDocSave = useCallback(
    async (opts?: {
      explicit?: boolean
      snapshot?: {
        material: MaterialItem
        parsedFolder: string
        parsedName: string
        raw: string
        draftTitle: string
        draftContent: string
        syncedTitle: string
        syncedFullTitle: string
        syncedRaw: string
        revision: string | null | undefined
      }
    }): Promise<boolean> => {
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current)
        saveTimerRef.current = null
      }
      if (!onSaveRef.current) return true
      const explicit = Boolean(opts?.explicit)
      if (explicit) failedSaveSigRef.current = null

      if (saveFlightRef.current && !opts?.snapshot) {
        return saveFlightRef.current
      }

      const target = opts?.snapshot?.material ?? latestEditRef.current.material
      const account = useAuthStore.getState().user?.id
      const chainKey = materialChainKey(account, target)
      const prevEntry = materialSaveChains.get(chainKey)

      const run = async (): Promise<boolean> => {
        if (prevEntry) {
          await prevEntry.chain.catch(() => undefined)
        }
        let pendingSnap = opts?.snapshot ?? null
        const targetMaterialId = target.id
        let attemptedContent = pendingSnap?.draftContent ?? latestEditRef.current.draftContent
        let attemptedTitle = pendingSnap?.draftTitle ?? latestEditRef.current.draftTitle
        try {
          while (true) {
            const cur = pendingSnap ?? {
              material: latestEditRef.current.material,
              parsedFolder: latestEditRef.current.parsedFolder,
              parsedName: latestEditRef.current.parsedName,
              raw: latestEditRef.current.raw,
              draftTitle: latestEditRef.current.draftTitle,
              draftContent: latestEditRef.current.draftContent,
              syncedTitle: lastSyncedTitleRef.current,
              syncedFullTitle: lastSyncedFullTitleRef.current,
              syncedRaw: lastSyncedRawRef.current,
              revision: latestEditRef.current.isEditableDoc ? baseRevision.current : null,
            }
            const wasSnapshot = pendingSnap !== null
            pendingSnap = null

            if (cur.material.id !== targetMaterialId) break

            // Adopt the revision produced by an immediately preceding in-flight save
            // from this same tab so rapid edit + page switch never self-conflicts with 409.
            const latestChain = materialSaveChains.get(chainKey)
            if (wasSnapshot && latestChain) {
              if (latestChain.conflicted) {
                if (account === useAuthStore.getState().user?.id) {
                  queryClient.setQueryData<PendingMaterialDraft>(conflictDraftKey(account, target), {
                    kind: 'conflict',
                    title: cur.draftTitle,
                    content: cur.draftContent,
                    message: tr('正文已在其他窗口更新。当前草稿未覆盖原文，请复制后重新打开资料。'),
                  })
                }
                return false
              }
              if (latestChain.revision && latestChain.fromRevision === cur.revision) {
                cur.revision = latestChain.revision
                if (latestChain.raw !== undefined) cur.syncedRaw = latestChain.raw
                if (latestChain.fullTitle !== undefined) cur.syncedFullTitle = latestChain.fullTitle
                if (latestChain.leafTitle !== undefined) cur.syncedTitle = latestChain.leafTitle
              }
            }

            if (!cur.revision) return false
            const trimmed = cur.draftTitle.trim()
            const titleEmpty = !trimmed

            const payload: MaterialPatch = {}
            let fullTitle = cur.syncedFullTitle
            if (!titleEmpty && trimmed !== cur.syncedTitle) {
              const nextLeaf =
                cur.parsedName.toLowerCase().endsWith('.md') && !trimmed.toLowerCase().endsWith('.md')
                  ? `${trimmed}.md`
                  : trimmed
              fullTitle = buildMaterialTitle(cur.parsedFolder, nextLeaf)
              payload.title = fullTitle
              payload.expected_title = cur.syncedFullTitle
            }
            if (cur.draftContent !== cur.syncedRaw) {
              payload.content = cur.draftContent
              payload.expected_content_revision = cur.revision
            }
            if (payload.title === undefined && payload.content === undefined) {
              if (titleEmpty) {
                if (explicit) toast.error('标题不能为空')
                return !explicit
              }
              if (mountedRef.current && activeMaterialIdRef.current === targetMaterialId) {
                setSaveError(null)
              }
              break
            }

            if (mountedRef.current && activeMaterialIdRef.current === targetMaterialId) {
              setSaving(true)
              setSaveError(null)
            }

            attemptedContent = cur.draftContent
            attemptedTitle = cur.draftTitle
            const sentRevision = cur.revision
            const saved = await onSaveRef.current!(cur.material, payload)
            if (payload.content !== undefined && saved.content !== payload.content) {
              throw new ApiRequestError('Content changed during save', { status: 409 })
            }
            const savedRaw = payload.content !== undefined ? (saved?.content ?? cur.draftContent) : cur.syncedRaw
            const savedFullTitle = payload.title !== undefined ? (saved?.title ?? fullTitle) : cur.syncedFullTitle
            const savedLeaf =
              payload.title !== undefined
                ? displayTitle(parseMaterialPath(savedFullTitle).name)
                : cur.syncedTitle
            const nextRevision = payload.content !== undefined ? saved.content_revision : cur.revision
            const entry = materialSaveChains.get(chainKey)
            if (entry) {
              entry.fromRevision = sentRevision ?? undefined
              entry.revision = nextRevision ?? undefined
              entry.raw = savedRaw
              entry.fullTitle = savedFullTitle
              entry.leafTitle = savedLeaf
              entry.conflicted = false
            }
            if (activeMaterialIdRef.current === targetMaterialId) {
              if (payload.content !== undefined) baseRevision.current = saved.content_revision
              lastSyncedRawRef.current = savedRaw
              lastSyncedTitleRef.current = savedLeaf
              lastSyncedFullTitleRef.current = savedFullTitle
              failedSaveSigRef.current = null
              if (mountedRef.current) setSyncRev(n => n + 1)
            }
            if (account === useAuthStore.getState().user?.id) {
              queryClient.removeQueries({ queryKey: conflictDraftKey(account, target), exact: true })
            }

            // If user typed newer edits for the same material while onSave was awaiting, persist immediately.
            if (
              !opts?.snapshot
              && mountedRef.current
              && activeMaterialIdRef.current === targetMaterialId
              && latestEditRef.current.material.id === targetMaterialId
              && (latestEditRef.current.draftContent !== cur.draftContent
                || latestEditRef.current.draftTitle !== cur.draftTitle)
            ) {
              continue
            }

            if (titleEmpty) {
              if (explicit) toast.error('标题不能为空')
              return !explicit
            }

            if (mountedRef.current && activeMaterialIdRef.current === targetMaterialId) {
              setSaveError(null)
            }
            break
          }
          return true
        } catch (error) {
          const conflict = error instanceof ApiRequestError && error.status === 409
          const entry = materialSaveChains.get(chainKey)
          if (entry && conflict) entry.conflicted = true
          const msg = conflict
            ? getApiErrorMessage(error, tr('正文已在其他窗口更新。当前草稿未覆盖原文，请复制后重新打开资料。'))
            : getApiErrorMessage(error, '自动保存失败，请稍后重试')
          if (account === useAuthStore.getState().user?.id) {
            const current = latestEditRef.current
            const sameActive = current.material.id === target.id && mountedRef.current
            queryClient.setQueryData<PendingMaterialDraft>(conflictDraftKey(account, target), {
              kind: conflict ? 'conflict' : 'error',
              title: sameActive ? current.draftTitle : attemptedTitle,
              content: sameActive ? current.draftContent : attemptedContent,
              message: msg,
            })
            if (conflict) {
              void queryClient.invalidateQueries({ queryKey: ['materials', 'detail', target.id] })
            }
          }
          if (mountedRef.current && activeMaterialIdRef.current === targetMaterialId) {
            const sig = JSON.stringify([targetMaterialId, latestEditRef.current.draftTitle, latestEditRef.current.draftContent])
            if (explicit || failedSaveSigRef.current !== sig) {
              failedSaveSigRef.current = sig
              toast.error(msg)
            }
            setSaveError(msg)
            setSyncRev(n => n + 1)
          } else {
            toast.error(msg)
          }
          return false
        } finally {
          if (mountedRef.current && activeMaterialIdRef.current === targetMaterialId) {
            setSaving(false)
          }
        }
      }

      const promise = run()
      const nextState: MaterialSaveChainState = {
        chain: promise,
        fromRevision: prevEntry?.fromRevision,
        revision: prevEntry?.revision,
        raw: prevEntry?.raw,
        fullTitle: prevEntry?.fullTitle,
        leafTitle: prevEntry?.leafTitle,
        conflicted: prevEntry?.conflicted,
      }
      materialSaveChains.set(chainKey, nextState)
      void promise.finally(() => {
        // Keep revision handoff state only while chained saves remain active.
        if (materialSaveChains.get(chainKey) === nextState) {
          materialSaveChains.delete(chainKey)
        }
      })
      if (!opts?.snapshot) {
        saveFlightRef.current = promise
        try {
          return await promise
        } finally {
          if (saveFlightRef.current === promise) saveFlightRef.current = null
        }
      }
      return promise
    },
    [],
  )

  useEffect(() => {
    setLimit(RENDER_CHUNK)
    setPendingJump(null)
    setReadingChapterId(null)
    setQuizChapterId(null)
    setPdfChoice(null)
    setCurrentPdfPage(1)
    const nextEditing = Boolean(initialEditing && isEditableDoc)
    setEditing(nextEditing)
    if (initialEditing && isEditableDoc) onConsumedInitialEdit?.()
    setDraftTitle(leafTitle)
    setDraftContent(raw)
    setSaveError(null)
    setSaving(false)
    failedSaveSigRef.current = null
    lastSyncedRawRef.current = raw
    baseRevision.current = full?.content_revision
    lastSyncedTitleRef.current = leafTitle
    lastSyncedFullTitleRef.current = material.title
    latestEditRef.current = {
      material,
      parsedFolder: parsedPath.folder,
      parsedName: parsedPath.name,
      raw,
      draftTitle: leafTitle,
      draftContent: raw,
      editing: nextEditing,
      isEditableDoc,
    }
    scrollRef.current?.scrollTo?.({ top: 0 })
    // Flush previous material's unsaved edit snapshot when switching materials.
    return () => {
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current)
        saveTimerRef.current = null
      }
      const prev = latestEditRef.current
      if (
        prev.isEditableDoc
        && prev.editing
        && (prev.draftTitle.trim() !== lastSyncedTitleRef.current || prev.draftContent !== lastSyncedRawRef.current)
      ) {
        void flushDocSave({
          explicit: false,
          snapshot: {
            material: prev.material,
            parsedFolder: prev.parsedFolder,
            parsedName: prev.parsedName,
            raw: prev.raw,
            draftTitle: prev.draftTitle,
            draftContent: prev.draftContent,
            syncedTitle: lastSyncedTitleRef.current,
            syncedFullTitle: lastSyncedFullTitleRef.current,
            syncedRaw: lastSyncedRawRef.current,
            revision: baseRevision.current,
          },
        })
      }
    }
    // Reset local reader/editor state only when switching materials.
  }, [material.id])

  // Never leave a live editable surface open when the backing document stops being editable.
  useEffect(() => {
    if (editing && !isEditableDoc && !detail.isLoading && !detail.isFetching) {
      if (draftContent !== lastSyncedRawRef.current) {
        queryClient.setQueryData<PendingMaterialDraft>(conflictKey, {
          kind: 'error',
          title: draftTitle,
          content: draftContent,
          message: tr('当前文档暂时无法继续保存，已暂存你的草稿，请先复制后再重新打开。'),
        })
      }
      setEditing(false)
    }
  }, [editing, isEditableDoc, detail.isLoading, detail.isFetching, draftContent, draftTitle, conflictKey])

  useEffect(() => {
    if (initialEditing && isEditableDoc && !editing) {
      baseRevision.current = full?.content_revision
      setDraftContent(raw)
      lastSyncedRawRef.current = raw
      setEditing(true)
      onConsumedInitialEdit?.()
    }
  }, [initialEditing, isEditableDoc, onConsumedInitialEdit, editing, raw, full?.content_revision])

  useEffect(() => {
    if (raw !== lastSyncedRawRef.current && draftContent === lastSyncedRawRef.current) {
      setDraftContent(raw)
      lastSyncedRawRef.current = raw
      baseRevision.current = full?.content_revision
    }
  }, [raw, draftContent, full?.content_revision])

  useEffect(() => {
    if (leafTitle !== lastSyncedTitleRef.current && draftTitle === lastSyncedTitleRef.current) {
      setDraftTitle(leafTitle)
      lastSyncedTitleRef.current = leafTitle
    }
  }, [leafTitle, draftTitle])

  const uploadForEditor = useCallback(async (file: File) => {
    const r = await uploadImage(file)
    return r ? { url: r.url, alt: file.name } : null
  }, [])

  // Silent debounced background autosave while editing Markdown/TXT documents.
  useEffect(() => {
    if (!editing || !isEditableDoc) {
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current)
        saveTimerRef.current = null
      }
      return
    }
    if (!dirty) {
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current)
        saveTimerRef.current = null
      }
      failedSaveSigRef.current = null
      setSaveError(null)
      return
    }
    if (!draftTitle.trim() && draftContent === lastSyncedRawRef.current) return
    const sig = JSON.stringify([material.id, draftTitle, draftContent])
    if (failedSaveSigRef.current === sig) return
    failedSaveSigRef.current = null
    if (saveFlightRef.current) return

    if (saveTimerRef.current !== null) window.clearTimeout(saveTimerRef.current)
    saveTimerRef.current = window.setTimeout(() => {
      saveTimerRef.current = null
      void flushDocSave({ explicit: false })
    }, 700)
    return () => {
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current)
        saveTimerRef.current = null
      }
    }
  }, [editing, isEditableDoc, dirty, draftTitle, draftContent, material.id, flushDocSave])

  // Flush on visibilitychange (hidden), beforeunload, and unmount.
  useEffect(() => {
    mountedRef.current = true
    const onHiddenOrUnload = () => {
      const cur = latestEditRef.current
      if (
        cur.isEditableDoc
        && cur.editing
        && (cur.draftTitle.trim() !== lastSyncedTitleRef.current || cur.draftContent !== lastSyncedRawRef.current)
      ) {
        void flushDocSave({ explicit: false })
      }
    }
    const onVisibilityChange = () => {
      if (document.visibilityState === 'hidden') onHiddenOrUnload()
    }
    document.addEventListener('visibilitychange', onVisibilityChange)
    window.addEventListener('beforeunload', onHiddenOrUnload)
    return () => {
      mountedRef.current = false
      document.removeEventListener('visibilitychange', onVisibilityChange)
      window.removeEventListener('beforeunload', onHiddenOrUnload)
    }
  }, [flushDocSave])

  const handleInlineTitleCommit = useCallback(
    async (next: string) => {
      if (!onSave) return
      const trimmed = next.trim()
      if (!trimmed) {
        toast.error('标题不能为空')
        return
      }
      const nextLeaf =
        parsedPath.name.toLowerCase().endsWith('.md') && !trimmed.toLowerCase().endsWith('.md')
          ? `${trimmed}.md`
          : trimmed
      const fullTitle = buildMaterialTitle(parsedPath.folder, nextLeaf)
      if (fullTitle === material.title) return
      try {
        const saved = await onSave(material, { title: fullTitle, expected_title: material.title })
        const savedFull = saved?.title ?? fullTitle
        const savedLeaf = displayTitle(parseMaterialPath(savedFull).name)
        lastSyncedTitleRef.current = savedLeaf
        lastSyncedFullTitleRef.current = savedFull
        setDraftTitle(savedLeaf)
      } catch (error) {
        toast.error(getApiErrorMessage(error, '保存失败，请稍后重试'))
      }
    },
    [material, onSave, parsedPath.folder, parsedPath.name],
  )

  useEffect(() => {
    if (!editing) return
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's') {
        e.preventDefault()
        void flushDocSave({ explicit: true })
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [editing, flushDocSave])

  const reloadLatestAndExitEdit = useCallback(async () => {
    if (saveTimerRef.current !== null) {
      window.clearTimeout(saveTimerRef.current)
      saveTimerRef.current = null
    }
    const refreshed = await detail.refetch()
    const nextDoc = refreshed.data
    if (refreshed.isError || !nextDoc || nextDoc.id !== material.id) {
      toast.error(tr('重新加载最新版失败，已保留当前草稿'))
      return
    }
    const nextRaw = nextDoc.content ?? ''
    const nextParsed = parseMaterialPath(nextDoc.title)
    const nextLeaf = displayTitle(nextParsed.name)
    baseRevision.current = nextDoc.content_revision
    lastSyncedRawRef.current = nextRaw
    lastSyncedTitleRef.current = nextLeaf
    lastSyncedFullTitleRef.current = nextDoc.title
    setDraftContent(nextRaw)
    setDraftTitle(nextLeaf)
    setSaveError(null)
    failedSaveSigRef.current = null
    queryClient.removeQueries({ queryKey: conflictKey, exact: true })
    setEditing(false)
    setSyncRev(n => n + 1)
  }, [conflictKey, detail, material.id])

  const switchEditMode = async (next: 'read' | 'write') => {
    if (next === 'write') {
      if (!isEditableDoc) return
      baseRevision.current = full?.content_revision
      setDraftTitle(leafTitle)
      setDraftContent(raw)
      lastSyncedRawRef.current = raw
      lastSyncedTitleRef.current = leafTitle
      lastSyncedFullTitleRef.current = material.title
      setSaveError(null)
      setEditing(true)
      return
    }
    if (dirty || saveFlightRef.current) {
      const ok = await flushDocSave({ explicit: true })
      if (!ok) return
    }
    setEditing(false)
  }

  const handleOutlineJump = (entry: OutlineEntry) => {
    manualChapter.current = linkedChapterId
    if (content.length > limit && entry.offset >= limit - 180) {
      setLimit(Math.min(content.length, entry.offset + RENDER_CHUNK))
    }
    setPendingJump(entry)
  }
  outlineJumpHandlerRef.current = (entry: OutlineEntry, idx: number) => {
    setClickedOutline({ materialId: material.id, entry, index: idx })
    handleOutlineJump(entry)
  }
  studyChapterHandlerRef.current = (chapterId: number) => {
    navigate(`/?material_id=${material.id}&chapter_id=${chapterId}`)
  }

  useEffect(() => {
    if (!onOutlineStateChange) return
    if (!canShowOutlineRail) {
      onOutlineStateChange(null)
      return
    }
    onOutlineStateChange({
      materialId: material.id,
      title,
      items: outline,
      active: activeOutlineIdx,
      progressPct,
      chapters: chapters.data,
      canShow: canShowOutlineRail,
      onJump: stableOutlineJump,
      onStudyChapter: stableStudyChapter,
    })
  }, [
    onOutlineStateChange,
    canShowOutlineRail,
    material.id,
    title,
    outline,
    activeOutlineIdx,
    progressPct,
    chapters.data,
    stableOutlineJump,
    stableStudyChapter,
  ])

  useEffect(() => {
    if (!onOutlineStateChange) return
    return () => onOutlineStateChange(null)
  }, [onOutlineStateChange])

  // Measure after the section actions and any newly revealed text are mounted.
  useLayoutEffect(() => {
    if (!pendingJump) return
    jumpToOutline(pendingJump, content.length)
    setPendingJump(null)
  }, [pendingJump, content.length, jumpToOutline])

  useEffect(() => { manualChapter.current = null }, [material.id, linkedChapterId])

  // URL-bound chapter navigation is stable across reloads, not only on clicks
  // within the outline. Large sources reveal the relevant text chunk first.
  useEffect(() => {
    if (!validLinkedChapter || !chapters.data || !content || manualChapter.current === linkedChapterId) return
    const chapter = chapters.data.find(item => item.id === linkedChapterId)
    if (!chapter) return
    const expected = normalizeMatchText(chapter.title)
    const entry = outline.find(item => {
      const heading = normalizeMatchText(item.text)
      return expected.length >= 3 && (heading.includes(expected) || expected.includes(heading))
    })
    const sourcePosition = entry ? entry.offset : content.toLocaleLowerCase().indexOf(chapter.title.toLocaleLowerCase())
    if (sourcePosition >= limit - 180 && sourcePosition >= 0 && content.length > limit) {
      setLimit(Math.min(content.length, sourcePosition + RENDER_CHUNK))
      return
    }
    const frame = requestAnimationFrame(() => {
      const root = scrollRef.current
      if (!root || manualChapter.current === linkedChapterId) return
      if (entry) {
        scrollToOutlineEntry(root, entry, content.length, 'auto')
      } else if (sourcePosition >= 0 && content.length > 0) {
        // Plain text / extracted PDF cannot expose semantic heading DOM IDs.
        root.scrollTop = (sourcePosition / content.length) * root.scrollHeight
      }
    })
    return () => cancelAnimationFrame(frame)
  }, [linkedChapterId, validLinkedChapter, chapters.data, content, outline, limit])

  const ask = (question: string, openReader = false) => {
    const query = new URLSearchParams({ ask: question, context: title, material_id: String(material.id) })
    if (openReader) query.set('reader', '1')
    navigate(`/?${query.toString()}`)
  }

  const startLesson = async () => {
    let entry = lesson.data
    if (entry?.action && !entry.chapter_id && (kind === 'md' || kind === 'txt')) {
      setStartingLesson(true)
      try {
        entry = await apiFetch<LessonEntry>(`/api/materials/${material.id}/first-lesson/start`, { method: 'POST' })
        if (!mountedRef.current || activeMaterialIdRef.current !== material.id) return
        if (entry.chapter_id) {
          void queryClient.invalidateQueries({ queryKey: ['materials', material.id, 'chapters'] })
          void queryClient.invalidateQueries({ queryKey: ['material', 'workspace', material.id] })
          void queryClient.invalidateQueries({ queryKey: ['material-first-lesson', owner, material.id] })
        }
      } catch (error) {
        if (mountedRef.current && activeMaterialIdRef.current === material.id) {
          toast.error(getApiErrorMessage(error, tr('资料准备失败，请稍后重试')))
        }
        return
      } finally {
        if (mountedRef.current) setStartingLesson(false)
      }
    }
    if (entry?.action && !entry.chapter_id) return ask(entry.action.prompt_preview, true)
    navigate(entry?.action && entry.chapter_id
      ? `/?material_id=${material.id}&chapter_id=${entry.chapter_id}`
      : `/?material_id=${material.id}&reader=1`)
  }

  const activeDocRole: MaterialDocRole =
    docRoleChoice?.materialId === material.id
      ? docRoleChoice.role
      : normalizeDocRole(detail.data?.doc_role ?? material.doc_role)

  const handleChangeDocRole = async (nextRole: MaterialDocRole) => {
    if (updatingRole || nextRole === activeDocRole) return
    const previous = activeDocRole
    setDocRoleChoice({ materialId: material.id, role: nextRole })
    setUpdatingRole(true)
    try {
      await updateMaterialDocRole(material.id, nextRole)
      void queryClient.invalidateQueries({ queryKey: qk.materials })
      void queryClient.invalidateQueries({ queryKey: ['materials', 'detail', material.id] })
      void queryClient.invalidateQueries({ queryKey: ['materials', 'folder-mindmap'] })
      toast.success(trf('已将资料类型设为「{0}」', [docRoleLabel(nextRole)]))
    } catch (error) {
      setDocRoleChoice({ materialId: material.id, role: previous })
      toast.error(getApiErrorMessage(error, tr('更新资料类型失败，请稍后重试')))
    } finally {
      setUpdatingRole(false)
    }
  }

  const handleAskCurrentPdfPage = async ({ blob, page }: { blob: Blob; page: number; totalPages: number }) => {
    try {
      const dataUrl = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader()
        reader.onload = () => resolve(String(reader.result || ''))
        reader.onerror = () => reject(new Error(tr('读取当前页截图失败')))
        reader.readAsDataURL(blob)
      })
      stagePendingCoachImages([dataUrl], useAuthStore.getState().user?.id)
      const query = new URLSearchParams({
        ask: `帮我精讲《${title}》第 ${page} 页的核心内容`,
        context: title,
        material_id: String(material.id),
        reader: '1',
        capture_img: '1',
      })
      navigate(`/?${query.toString()}`)
    } catch (error) {
      toast.error(getApiErrorMessage(error, tr('当前页截图准备失败，请稍后重试')))
    }
  }

  const { target: selectionTarget, dismiss: dismissSelection } = useMaterialTextSelection(
    articleRef,
    scrollRef,
    kind !== 'image',
  )

  const handleSelectionSideAsk = async (term: string, excerpt: string) => {
    try {
      const created = await createSideThread({
        term: term.slice(0, 80),
        source_excerpt: excerpt.slice(0, 1200),
        material_id: material.id,
        chapter_id: readingChapterId ?? requestedChapter,
      })
      queryClient.setQueryData(['side-threads', 'all'], (old: typeof created[] | undefined) => [created, ...(old ?? [])])
      void queryClient.invalidateQueries({ queryKey: ['side-threads'] })
      useCompanion.getState().openSideThread(created.id)
    } catch (error) {
      toast.error(getApiErrorMessage(error, '打开临时追问失败，请稍后重试'))
    }
  }

  const handleSelectionAddNote = async (excerpt: string) => {
    const snippetTitle = excerpt.length <= 28 ? excerpt : `${excerpt.slice(0, 28)}…`
    try {
      const created = await createNote({
        title: `${title} · ${snippetTitle}`.slice(0, 120),
        content: `> ${excerpt}\n\n来源：《${title}》`,
        note_type: 'reading',
        material_id: material.id,
      })
      if (created) {
        await adoptServerNote(created)
      }
      toast.success('已摘录到笔记', {
        actions: [{ label: '打开笔记', onClick: () => navigate(created ? `/notes?noteId=${created.id}` : '/notes') }],
      })
    } catch (error) {
      toast.error(getApiErrorMessage(error, '保存到笔记失败，请稍后重试'))
    }
  }

  const discussPlan = () => {
    const en = getLocale() === 'en-US'
    const ask = en
      ? 'I want to study ' + title + '. Help me work out a study plan.'
      : '我想学《' + title + '》，帮我一起定一个学习方案。'
    navigate('/?' + new URLSearchParams({ ask, context: title, material_id: String(material.id) }))
  }

  const menu = [
    { key: 'projects', label: '归入项目…', icon: <FolderKanban />, onSelect: () => setProjectsOpen(true) },
    ...(ready.canRetry
      ? [
          {
            key: 'retry',
            label: '重建检索索引',
            icon: <RefreshCw />,
            disabled: retrying,
            onSelect: async () => {
              setRetrying(true)
              try {
                await onRetryIndex(material)
              } finally {
                setRetrying(false)
              }
            },
          },
        ]
      : []),
    { key: 'sep', type: 'separator' as const },
    { key: 'delete', label: '删除资料', icon: <Trash2 />, tone: 'danger' as const, onSelect: () => setRemoving(true) },
  ]

  return (
    <section className={s.reader} aria-label={`阅读：${title}`}>
      <div className={s.readerScroll} ref={scrollRef}>
        <div
          className={s.readerBar}
          data-scrolled={barScrolled || undefined}
          data-title-visible={barTitleVisible || undefined}
        >
          {onExpandShelf && (
            <IconButton label={tr('展开资料库列表')} size="sm" className={s.desktopShelfBtn} onClick={onExpandShelf}>
              <PanelLeftOpen />
            </IconButton>
          )}
          {onExpandShelf && draggingFiles && (
            <span className={s.collapsedDropBar} role="status" aria-live="polite">
              <FileUp size={13} aria-hidden />
              <span>{tr('松开，存入资料库')}</span>
            </span>
          )}
          <span className="mx-show-compact">
            <IconButton label="返回资料列表" onClick={onBack}>
              <ArrowLeft />
            </IconButton>
          </span>
          <span className={s.barTitle} title={title}>{title}</span>
          <span className={s.spacer} />
          {hasOutlineRail && (
            <CompactOutlinePopover
              items={outline}
              active={activeOutlineIdx}
              progressPct={progressPct}
              className={s.compactOutlineTrigger}
              onSelect={handleOutlineJump}
            />
          )}
          {canShowOutlineRail && (
            <IconButton
              label={outlineRailOpen ? tr('收起目录与进展') : tr('展开目录与进展')}
              size="sm"
              active={outlineRailOpen}
              className={s.outlineRailToggle}
              onClick={toggleOutlineRail}
            >
              {outlineRailOpen ? <PanelRightClose /> : <PanelRightOpen />}
            </IconButton>
          )}
          {canAdjustReading && (
            <ReadingPrefsPopover
              prefs={readingPrefs}
              onChange={updateReadingPrefs}
            />
          )}
          {isEditableDoc && (
            <Segmented
              size="sm"
              ariaLabel="阅读或编辑"
              value={editing ? 'write' : 'read'}
              onChange={v => void switchEditMode(v)}
              options={[
                { value: 'read', label: '阅读', icon: <Eye /> },
                { value: 'write', label: '编辑', icon: <Pencil /> },
              ]}
            />
          )}
          {isEditableDoc && editing && (
            !draftTitle.trim() ? (
              <span className={s.savedPill} data-state="error">{tr('标题不能为空，未保存标题')}</span>
            ) : saveError ? (
              <button
                type="button"
                className={s.savedPill}
                data-state="error"
                title={saveError}
                onClick={() => void flushDocSave({ explicit: true })}
              >
                保存失败，重试
              </button>
            ) : saving || dirty ? (
              <span className={s.savedPill} data-state="saving">正在保存…</span>
            ) : (
              <span className={s.savedPill}>已保存</span>
            )
          )}
          {kind === 'pdf' && readerView === 'read' && (
            <Segmented
              size="sm"
              ariaLabel="PDF 阅读模式"
              value={pdfViewMode}
              onChange={setPdfViewMode}
              options={[
                { value: 'pdf', label: '原件 PDF' },
                { value: 'text', label: '提取文本' },
              ]}
            />
          )}
          <Menu
            items={menu}
            trigger={
              <IconButton label="资料操作">
                <MoreHorizontal />
              </IconButton>
            }
          />
          {canAdjustReading && <ReadingRuler key={material.id} scrollRoot={scrollRef} />}
        </div>

        {validLinkedTask && <StudyBar key={linkedTaskId} taskId={linkedTaskId}
          materialId={material.id} chapterId={validLinkedChapter ? linkedChapterId : null} />}

        <div
          className={s.readerBody}
          style={readingStyleVars}
          data-no-outline={!showOutlineRail || undefined}
          data-has-studybar={validLinkedTask || undefined}
        >
          <article ref={articleRef}>
            {pendingDraft !== undefined && (
              pendingDraft.kind === 'conflict' ? (
                <Notice
                  tone="warning"
                  actions={
                    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                      <Button size="sm" variant="secondary" onClick={async () => {
                        try {
                          await navigator.clipboard.writeText(editing && saveError ? draftContent : pendingDraft.content)
                          toast.success(tr('已复制草稿'))
                        } catch {
                          toast.error(tr('复制失败，请手动选择文字复制'))
                        }
                      }}>{tr('复制冲突草稿')}</Button>
                      <Button size="sm" onClick={() => void reloadLatestAndExitEdit()}>
                        {tr('加载最新版并退出编辑')}
                      </Button>
                    </div>
                  }
                >
                  {tr('另一窗口已更新正文。本页暂存了未保存的草稿，请先复制后再加载最新版。')}
                </Notice>
              ) : (
                <Notice
                  tone="warning"
                  actions={
                    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                      {isEditableDoc && (
                        <Button size="sm" onClick={() => {
                          baseRevision.current = full?.content_revision
                          lastSyncedRawRef.current = raw
                          lastSyncedTitleRef.current = leafTitle
                          lastSyncedFullTitleRef.current = material.title
                          setDraftTitle(pendingDraft.title || leafTitle)
                          setDraftContent(pendingDraft.content)
                          setSaveError(null)
                          failedSaveSigRef.current = null
                          queryClient.removeQueries({ queryKey: conflictKey, exact: true })
                          setEditing(true)
                          setSyncRev(n => n + 1)
                        }}>{tr('恢复未保存草稿')}</Button>
                      )}
                      <Button size="sm" variant="secondary" onClick={async () => {
                        try {
                          await navigator.clipboard.writeText(pendingDraft.content)
                          toast.success(tr('已复制草稿'))
                        } catch {
                          toast.error(tr('复制失败，请手动选择文字复制'))
                        }
                      }}>{tr('复制草稿')}</Button>
                      <Button size="sm" variant="ghost" onClick={() => {
                        queryClient.removeQueries({ queryKey: conflictKey, exact: true })
                        setSyncRev(n => n + 1)
                      }}>{tr('放弃草稿')}</Button>
                    </div>
                  }
                >
                  {tr('上次自动保存失败，已暂存你的未提交草稿。')}
                </Notice>
              )
            )}
            <header className={s.head} key={`head-${material.id}`}>
              <div className={s.kicker}>
                <span className={s.kickerKind}>
                  <FileText strokeWidth={1.5} aria-hidden />
                  {KIND_META[kind].label}
                </span>
                <Menu
                  align="start"
                  trigger={
                    <button
                      type="button"
                      className={s.docRoleTrigger}
                      data-role={activeDocRole}
                      disabled={updatingRole}
                      aria-label={trf('资料类型：{0}，点击切换', [docRoleLabel(activeDocRole)])}
                    >
                      <span>{docRoleLabel(activeDocRole)}</span>
                      <ChevronDown size={11} aria-hidden />
                    </button>
                  }
                  items={DOC_ROLE_OPTIONS.map(opt => ({
                    key: opt.value,
                    label: tr(opt.label),
                    icon: activeDocRole === opt.value ? <Check /> : undefined,
                    onSelect: () => void handleChangeDocRole(opt.value),
                  }))}
                />
                {isEditableDoc && !editing && parsedPath.folder && (
                  <span className={s.kickerFolder}>{parsedPath.folder}</span>
                )}
                {myProjects.length > 0 && (
                  <span className={s.kickerFolder} title={myProjects.map(p => p.name).join(' · ')}>
                    {myProjects[0].name}{myProjects.length > 1 && ` +${myProjects.length - 1}`}
                  </span>
                )}
                <span>{shortDate(material.created_at)} 加入</span>
                {content && (
                  <span>
                    约 {formatCount(textLength(content))} 字 · 读完约 {readingMinutes(content)} 分钟
                  </span>
                )}
                {!showReadinessStrip && (
                  <Tooltip label={ready.detail ? `${ready.label} · ${ready.detail}` : ready.label}>
                    <span
                      className={s.kickerStatus}
                      data-tone={ready.tone}
                      tabIndex={0}
                      aria-label={`${ready.label}${ready.detail ? ` · ${ready.detail}` : ''}`}
                    >
                      <i className={s.kickerStatusDot} aria-hidden />
                      <span className="mx-visually-hidden">{ready.label}</span>
                    </span>
                  </Tooltip>
                )}
              </div>
              {editing ? (
                <input
                  className={s.editorTitleInput}
                  value={draftTitle}
                  onChange={e => setDraftTitle(e.target.value)}
                  placeholder="文档标题"
                  aria-label="文档标题"
                />
              ) : isEditableDoc ? (
                <div role="heading" aria-level={1} className={s.titleEditable} title={title}>
                  <InlineEditableTitle
                    value={leafTitle}
                    ariaLabel="文档标题"
                    placeholder="文档标题"
                    className={s.titleEditableControl}
                    onCommit={handleInlineTitleCommit}
                  />
                </div>
              ) : (
                <h1 className={s.title} title={title}>{title}</h1>
              )}

              {showReadinessStrip && (
                <div ref={readinessStripRef} className={s.readinessStrip}>
                  <ActionStrip
                    tone={ready.tone === 'danger' ? 'danger' : ready.key === 'indexing' ? 'evidence' : 'live'}
                    icon={<StatusIcon tone={ready.tone} />}
                    title={ready.label}
                    detail={ready.detail}
                    progress={
                      ready.key === 'indexing'
                        ? { percent: ready.progress?.percent ?? null, label: '语义索引进度' }
                        : undefined
                    }
                    action={
                      ready.canRetry ? (
                        <Button
                          size="sm"
                          variant="secondary"
                          icon={<RefreshCw />}
                          loading={retrying}
                          onClick={async () => {
                            setRetrying(true)
                            try {
                              await onRetryIndex(material)
                            } finally {
                              setRetrying(false)
                            }
                          }}
                        >
                          重试
                        </Button>
                      ) : undefined
                    }
                  />
                </div>
              )}

              {!editing && (
                <div className={s.actions}>
                  {kind === 'image' ? (
                    <Button
                      variant="hero"
                      accent="live"
                      icon={<MessageSquareText />}
                      onClick={() => ask(getLocale() === 'en-US' ? `Walk me through the image "${title}".` : `帮我精讲图片《${title}》`)}
                    >
                      让教练看图精讲
                    </Button>
                  ) : (
                    <>
                      <Button
                        variant="hero"
                        accent="live"
                        icon={<GraduationCap strokeWidth={1.6} />}
                        loading={lesson.isLoading || startingLesson}
                        onClick={() => void startLesson()}
                      >
                        {lesson.data?.action?.kind === 'resume_chapter' ? '继续学习' : lesson.data && !lesson.data.action ? '直接提问' : '开始学习'}
                      </Button>
                      <Button
                        variant="secondary"
                        className={s.quizActionBtn}
                        icon={<Sparkles strokeWidth={1.5} className={s.quizActionIcon} />}
                        disabled={chapters.isLoading}
                        onClick={quiz}
                      >
                        从资料出题
                      </Button>
                      <div className={s.viewSwitch}>
                        <Segmented size="sm" ariaLabel={tr('资料视图切换')} value={readerView} onChange={setReaderView}
                          options={[
                            { value: 'read', label: tr('原文阅读') },
                            { value: 'overview', label: tr('导图与导读') },
                          ]}
                        />
                      </div>
                    </>
                  )}
                </div>
              )}

              {!editing && readerView === 'read' && kind !== 'image' && lesson.data?.action && (
                <details className={s.lessonStart}>
                  <summary>
                    {tr('本次学习起点')}
                    {lesson.data.chapter_title && (
                      <span className={previewHeading === lesson.data.chapter_title ? s.repeatedTitle : undefined}> · {lesson.data.chapter_title}</span>
                    )}
                    {lesson.data.source_position?.page_start ? ` · 第 ${lesson.data.source_position.page_start} 页` : ''}
                  </summary>
                  {lesson.data.excerpt && (isMarkdown ? (
                    <Prose className={s.lessonExcerpt} resolveImageSrc={src => materialAssetUrl(material.id, src)}>
                      {lesson.data.excerpt}
                    </Prose>
                  ) : <p className={s.lessonExcerpt}>{lesson.data.excerpt}</p>)}
                  {lesson.data.exercise && <Button size="sm" variant="secondary" onClick={() => {
                    const probe = lesson.data!.exercise!.question
                    navigate('/?' + new URLSearchParams({ probe, probe_badge: tr('课后练习'), context: title,
                      material_id: String(material.id), reader: '1' }))
                  }}>{tr('试做课后习题')}</Button>}
                </details>
              )}
              {!editing && kind !== 'image' && (lesson.isError || (lesson.data && !lesson.data.action)) && (() => {
                const isPendingOutlinePdf =
                  kind === 'pdf' &&
                  (detail.data?.outline_status ?? material.outline_status) === 'ready' &&
                  (detail.data?.content_status ?? material.content_status) === 'partial' &&
                  (chapters.data?.length ?? 0) > 0
                if (isPendingOutlinePdf) {
                  return (
                    <Notice
                      tone="ink"
                      title={tr('已找到目录，选章后按需读取正文')}
                      actions={
                        readerView === 'read' ? (
                          <Button size="sm" variant="secondary" onClick={() => setReaderView('overview')}>
                            {tr('去导图选章')}
                          </Button>
                        ) : undefined
                      }
                    >
                      {tr('目录与页码已就绪，点击任意章节即可按需读取该章正文并开始学习，无需等待整本提取。')}
                    </Notice>
                  )
                }
                return (
                  <Notice tone="ink" title={tr('暂未定位到可读章节')} actions={
                    <Button size="sm" variant="secondary" loading={lesson.isFetching} onClick={() => void lesson.refetch()}>{tr('重试定位')}</Button>
                  }>
                    {kind === 'pdf'
                      ? tr('可在原文中选段追问、识别扫描页，或直接向教练提问。')
                      : tr('可在原文中选段追问，或直接向教练提问。')}
                    <Button size="sm" variant="ghost" onClick={() => { setReaderView('read'); if (kind === 'pdf') setPdfViewMode('pdf') }}>{tr('查看原文选段')}</Button>
                  </Notice>
                )
              })()}
            </header>

            {!editing && readerView === 'read' && clickedOutline && clickedOutline.materialId === material.id && (() => {
              const targetChapter = matchOutlineChapter(
                clickedOutline.entry,
                clickedOutline.index,
                outline,
                chapters.data,
              )
              const sectionTitle = clickedOutline.entry.text.trim()
              const shortTitle = sectionTitle.length > 18 ? `${sectionTitle.slice(0, 18)}…` : sectionTitle
              const sectionExcerpt = content.slice(clickedOutline.entry.offset, clickedOutline.entry.offset + 420).trim()
              return (
                <div className={s.outlineActionStrip} role="region" aria-label={tr('选中目录章节操作')}>
                  <span className={s.outlineActionLabel}>
                    {trf('已定位到「{0}」', [shortTitle])}
                  </span>
                  {targetChapter && (
                    <ChapterDistillationBar
                      materialId={material.id}
                      chapterId={targetChapter.id}
                      variant="pill"
                    />
                  )}
                  <div className={s.outlineActionBtns}>
                    <Button
                      size="sm"
                      variant="primary"
                      onClick={() => {
                        if (targetChapter) {
                          navigate(`/?material_id=${material.id}&chapter_id=${targetChapter.id}`)
                          return
                        }
                        ask(
                          sectionExcerpt
                            ? `请直接从《${title}》的「${sectionTitle}」开始讲起，带我先弄懂这一节的核心问题。\n\n原文节选：\n${sectionExcerpt}`
                            : `请直接从《${title}》的「${sectionTitle}」开始讲起。`,
                          true,
                        )
                      }}
                    >
                      {trf('从「{0}」讲', [shortTitle])}
                    </Button>
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => {
                        if (targetChapter) {
                          setQuizChapterId(targetChapter.id)
                          return
                        }
                        ask(`请围绕《${title}》的「${sectionTitle}」出 2 道检验题考考我。`, true)
                      }}
                    >
                      {tr('测这一章')}
                    </Button>
                    <button
                      type="button"
                      className={s.outlineActionClose}
                      aria-label={tr('收起章节快捷条')}
                      onClick={() => setClickedOutline(null)}
                    >
                      <X size={13} aria-hidden />
                    </button>
                  </div>
                </div>
              )
            })()}

            {!editing && readerView === 'read' && kind === 'pdf' && (
              <ScannedPdfOcrBar
                material={detail.data ?? material}
                chapters={chapters.data ?? []}
                currentPage={pdfViewMode === 'pdf' ? currentPdfPage : undefined}
              />
            )}

            {!editing && readerView === 'read' && kind !== 'image' && (chapters.data?.length ?? 0) === 0 && (
              <BookDistillationBar materialId={material.id} />
            )}

            {!editing && readerView !== 'read' ? (
              <MaterialWorkspacePanel key={`workspace-${material.id}`} materialId={material.id}
                analyzedChapters={chapters.data}
                view={urlView === 'roadmap' ? 'roadmap' : 'mindmap'}
                onSchedule={ids => onStartLearning(material, ids)} onDiscuss={discussPlan} />
            ) : editing && latestEditRef.current.material.id === material.id ? (
              <div className={`${s.editorHost} mx-md`}>
                <Suspense fallback={<Skeleton height={320} radius={10} />}>
                  <MarkdownLiveEditor
                    key={`editor-${material.id}`}
                    value={draftContent}
                    onChange={setDraftContent}
                    resolveImageSrc={src => materialAssetUrl(material.id, src)}
                    onUploadImage={uploadForEditor}
                    height="auto"
                    placeholder="开始记录笔记或文档内容…"
                  />
                </Suspense>
              </div>
            ) : kind === 'image' ? (
              <div className={s.imageOriginalWrap}>
                <img
                  src={materialFileUrl(material.id)}
                  alt={title}
                  className={s.imageOriginal}
                  style={{ cursor: 'zoom-in' }}
                  title="点击放大查看原图"
                  role="button"
                  tabIndex={0}
                  onKeyDown={e => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault()
                      setImageLightboxOpen(true)
                    }
                  }}
                  onClick={() => setImageLightboxOpen(true)}
                />
                <ImageLightbox
                  open={imageLightboxOpen}
                  src={materialFileUrl(material.id)}
                  alt={title}
                  caption={title}
                  onClose={() => setImageLightboxOpen(false)}
                />
              </div>
            ) : kind === 'pdf' && pdfViewMode === 'pdf' ? (
              <div className={s.pdfOriginal} data-material-prose-body="true">
                <PdfCanvasViewer
                  key={`pdf-${material.id}`}
                  materialId={material.id}
                  embedded
                  onPageChange={p => setCurrentPdfPage(p)}
                  onFallbackText={() => setPdfViewMode('text')}
                  onAskCurrentPage={handleAskCurrentPdfPage}
                />
              </div>
            ) : detail.isLoading ? (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }} aria-busy="true" aria-label="正在加载正文">
                {[92, 100, 86, 97, 64].map((w, i) => (
                  <Skeleton key={i} width={`${w}%`} height={15} />
                ))}
              </div>
            ) : detail.isError ? (
              <Notice tone="danger" title="正文没能加载" actions={<Button size="sm" onClick={() => void detail.refetch()}>重试</Button>}>
                {getApiErrorMessage(detail.error, '暂时连不上服务器，请稍后重试。')}
              </Notice>
            ) : !content.trim() ? (
              isEditableDoc ? (
                <Empty
                  align="start"
                  icon={<FileText />}
                  title="这篇文档还是空的"
                  body="点击下方按钮进入编辑模式，直接撰写 Markdown 笔记或文档。"
                  actions={
                    <Button size="sm" variant="secondary" icon={<Pencil />} onClick={() => void switchEditMode('write')}>
                      开始编辑
                    </Button>
                  }
                />
              ) : (
                <Empty
                  align="start"
                  icon={<FileText />}
                  title="这份资料没有可显示的文字"
                  body={material.content_status === 'failed' ? '上传时没能从文件里读出文字，可能是扫描件或图片。' : '文件里没有找到正文。'}
                />
              )
            ) : (
              <MaterialText
                materialId={material.id}
                content={shown}
                markdown={isMarkdown}
                outlineCount={outline.length}
                onSaveMindmap={handleSaveMindmapToDoc}
              />
            )}

            {!editing && readerView === 'read' && !(kind === 'pdf' && pdfViewMode === 'pdf') && content.length > limit && (
              <div className={s.truncated}>
                <p>
                  还有约 {formatCount(textLength(content.slice(limit)))} 字没有显示。
                </p>
                <Button size="sm" variant="secondary" onClick={() => setLimit(l => l + RENDER_CHUNK)}>
                  继续显示
                </Button>
              </div>
            )}
          </article>

          {showOutlineRail && (
            <Outline
              items={outline}
              active={activeOutlineIdx}
              progressPct={progressPct}
              chapters={chapters.data}
              onJump={(entry, idx) => {
                setClickedOutline({ materialId: material.id, entry, index: idx })
                handleOutlineJump(entry)
              }}
              onStudyChapter={chapterId => navigate(`/?material_id=${material.id}&chapter_id=${chapterId}`)}
              onReadingChapterChange={setReadingChapterId}
            />
          )}
        </div>
      </div>

      <ProjectsDialog
        open={projectsOpen}
        onOpenChange={setProjectsOpen}
        material={material}
        projects={projects}
        onSave={async ids => {
          try {
            await onSetProjects(material, ids)
            toast.success('项目已更新', { description: '项目里的对话会自动参考这份资料。' })
            setProjectsOpen(false)
          } catch (error) {
            toast.error(getApiErrorMessage(error, '更新项目失败'))
          }
        }}
      />

      {quizChapterId != null && <ChapterQuizDialog open onOpenChange={value => !value && setQuizChapterId(null)} chapterId={quizChapterId} studySessionId={currentStudy.data?.session?.chapter_id === quizChapterId ? currentStudy.data.session.id : undefined} />}

      <SelectionPopover
        target={selectionTarget}
        onAskCoach={(_term, excerpt) => ask(`帮我解释这段内容：\n\n> ${excerpt}`, true)}
        onSideAsk={(term, excerpt) => void handleSelectionSideAsk(term, excerpt)}
        onSearch={onSearchContent ? text => onSearchContent(text.slice(0, 80)) : undefined}
        onAddToNote={excerpt => void handleSelectionAddNote(excerpt)}
        onDismiss={dismissSelection}
      />

      <Confirm
        open={removing}
        onOpenChange={setRemoving}
        tone="danger"
        title={`删除「${title}」？`}
        description="资料原文、检索索引，以及由它生成的章节和学习目标（含其中的任务）都会一起删除，无法恢复。你的笔记会保留。"
        confirmLabel="删除资料"
        onConfirm={async () => {
          try {
            await onRemove(material)
            toast.success('资料已删除')
          } catch (error) {
            toast.error(getApiErrorMessage(error, '删除失败'))
            throw error
          }
        }}
      />
    </section>
  )
})

function StatusIcon({ tone }: { tone: string }) {
  if (tone === 'success') return <CircleCheck aria-hidden />
  if (tone === 'danger' || tone === 'warning') return <CircleAlert aria-hidden />
  return <Info aria-hidden />
}

/* ============================================================================
   Text — markdown gets headings with ids for the outline; everything else
   reads as plain serif text.
   ========================================================================== */
function MaterialText({
  materialId,
  content,
  markdown,
  outlineCount,
  onSaveMindmap,
}: {
  materialId: number
  content: string
  markdown: boolean
  outlineCount: number
  onSaveMindmap?: (nextSource: string, prevSource?: string) => Promise<void>
}) {
  const ref = useRef<HTMLDivElement | null>(null)

  // Give rendered headings the same ids the outline computes.
  useEffect(() => {
    if (!markdown || outlineCount < 2 || !ref.current) return
    const hs = ref.current.querySelectorAll<HTMLElement>('h1, h2, h3, h4')
    hs.forEach((h, i) => {
      h.id = headingId(h.textContent ?? '', i)
    })
  }, [content, markdown, outlineCount])

  if (!markdown) return <p className={s.plain} data-material-prose-body="true">{content}</p>
  return (
    <div ref={ref} className={s.text} data-material-prose-body="true">
      <Prose
        variant="document"
        resolveImageSrc={src => materialAssetUrl(materialId, src)}
        onSaveMindmap={onSaveMindmap}
        saveMindmapLabel={onSaveMindmap ? '保存到文档' : undefined}
      >
        {content}
      </Prose>
    </div>
  )
}

/* ============================================================================
   Outline — Glassmorphism TOC rail + optional chapter mastery progress card
   ========================================================================== */
function Outline({
  items,
  active,
  progressPct,
  chapters,
  onJump,
  onReadingChapterChange,
  onStudyChapter,
}: {
  items: ReturnType<typeof outlineOf>
  active: number
  progressPct: number
  chapters?: MaterialChapter[]
  onJump: (entry: OutlineEntry, index: number) => void
  onReadingChapterChange?: (id: number | null) => void
  onStudyChapter?: (chapterId: number) => void
}) {
  useEffect(() => {
    const title = items[active]?.text.trim()
    const matches = (chapters ?? []).filter(ch => ch.title.trim() === title)
    onReadingChapterChange?.(matches.length === 1 ? matches[0].id : null)
  }, [active, chapters, items, onReadingChapterChange])

  const withMastery = chapters ?? []
  const userId = useAuthStore(state => state.user?.id ?? null)
  const snapshots = useMemo(() => withMastery
    .filter(c => c.mastery_projection?.concepts)
    .map(c => ({ chapter_id: c.id, concepts: c.mastery_projection!.concepts })), [withMastery])
  const glow = useSinceLastVisit(userId == null ? null : String(userId), snapshots)

  const masteryCard = withMastery.length > 0 ? (
    <section className={s.masteryCard} aria-label="知识点进展">
      <p className={s.masteryCardTitle}>知识点进展</p>
      <ul className={s.chapters}>
        {withMastery.map(c => {
          const projection = c.mastery_projection
          const concepts = projection?.concepts
          const fresh = glow.get(c.id)
          return (
            <li key={c.id} className={s.chapter} data-has-dots={String(!!concepts?.length)}>
              <button
                type="button"
                className={s.chapterLink}
                data-clickable={Boolean(onStudyChapter) || undefined}
                title={c.title}
                onClick={() => onStudyChapter?.(c.id)}
              >
                {c.title}{fresh && <span className={s.chapterFresh}>{trf('新进展 {0}', [fresh.size])}</span>}
              </button>
              {concepts?.length
                ? <ConceptDotsMini after={projection as ChapterProgressSnapshot} glowIds={fresh} className={s.chapterDots} />
                : <span>{c.mastery_level != null
                  ? <MasteryPips level={Math.round((c.mastery_level / 100) * 5)} />
                  : projection?.reason === 'no_concepts' ? tr('未拆出知识点') : tr('待验证')}</span>}
            </li>
          )
        })}
      </ul>
    </section>
  ) : undefined

  return (
    <DocumentOutlineRail
      items={items}
      active={active}
      progressPct={progressPct}
      onSelect={onJump}
      footerCard={masteryCard}
      className={s.outlineRail}
    />
  )
}

/* ============================================================================
   Projects — which chat projects should always consult this material
   ========================================================================== */
function ProjectsDialog({
  open,
  onOpenChange,
  material,
  projects,
  onSave,
}: {
  open: boolean
  onOpenChange: (v: boolean) => void
  material: MaterialItem
  projects: ChatProject[]
  onSave: (ids: number[]) => Promise<void>
}) {
  const [picked, setPicked] = useState<number[]>([])
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    if (open) setPicked(material.project_ids ?? [])
  }, [open, material.project_ids])

  const visible = projects.filter(p => !p.is_archived || picked.includes(p.id))
  let body: ReactNode
  if (visible.length === 0) {
    body = <Empty align="start" icon={<FolderKanban />} title="还没有项目" body="在教练对话里新建项目后，就能把资料归进去。" />
  } else {
    body = (
      <ul className={s.projectList}>
        {visible.map(p => (
          <li key={p.id} className={s.projectRow}>
            <span className={s.projectDot} style={{ '--dot': p.color } as CSSProperties} aria-hidden />
            <Checkbox
              label={p.name}
              checked={picked.includes(p.id)}
              onCheckedChange={v => setPicked(prev => (v ? [...prev, p.id] : prev.filter(x => x !== p.id)))}
            />
            <span className={s.projectMeta}>{p.conversation_count} 个对话</span>
          </li>
        ))}
      </ul>
    )
  }
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title="归入项目"
      description="项目里的对话会自动参考其中的资料。"
      width={28}
      footer={
        <>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>
            取消
          </Button>
          <Button
            variant="primary"
            loading={busy}
            disabled={visible.length === 0}
            onClick={async () => {
              setBusy(true)
              try {
                await onSave(picked)
              } finally {
                setBusy(false)
              }
            }}
          >
            保存
          </Button>
        </>
      }
    >
      {body}
    </Dialog>
  )
}
