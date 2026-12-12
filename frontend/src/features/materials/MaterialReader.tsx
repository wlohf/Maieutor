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
import { ChapterQuizDialog } from '../learning/ChapterQuizDialog'
import { MaterialWorkspacePanel } from './MaterialWorkspacePanel'
import { ScannedPdfOcrBar } from './ScannedPdfOcrBar'
import { SelectionPopover, type SelectionTarget } from '../coach/SelectionPopover'
import { useCompanion } from '../companion/companionStore'
import { useNavigate, useSearchParams } from 'react-router-dom'
import {
  ArrowLeft,
  BookOpenText,
  CalendarDays,
  Check,
  ChevronDown,
  CircleAlert,
  CircleCheck,
  Eye,
  FileText,
  FolderKanban,
  GraduationCap,
  Info,
  MessageSquareText,
  MoreHorizontal,
  NotebookPen,
  Pencil,
  RefreshCw,
  Sparkles,
  Trash2,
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
  SplitAction,
  Tooltip,
  toast,
} from '../../ui'
import { ImageLightbox } from '../../ui/ImageLightbox'
import { Prose } from '../../ui/Prose'
import { useReadingPrefs } from '../../ui/useReadingPrefs'
import { ReadingPrefsPopover } from '../../ui/ReadingPrefsPopover'
import { CompactOutlinePopover, DocumentOutlineRail, useOutlineScrollSpy } from '../../ui/DocumentOutline'
import { replaceMindmapBlockInMarkdown, sliceMarkdownSafely } from '../../lib/markdownVisuals'
import { PdfCanvasViewer } from './PdfCanvasViewer'
import { materialAssetUrl, materialFileUrl, updateMaterialDocRole, type MaterialChapter, type MaterialDocRole, type MaterialItem } from '../../services/materialApi'
import type { ChatProject } from '../../services/conversationApi'
import { apiFetch, getApiErrorMessage } from '../../services/apiClient'
import type { ChapterProgressSnapshot, LearningAnalysisResponse } from '../../services/learningApi'
import { ConceptDotsMini, useSinceLastVisit } from '../../ui/ConceptProgress'
import { useAuthStore } from '../../stores/authStore'
import { PlanProposalSheet } from '../learning/PlanProposalSheet'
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
  chapter_id: number | null
  chapter_title: string | null
  excerpt: string
  source_position: { page_start?: number | null } | null
  action: { kind: string; prompt_preview: string } | null
}

function normalizeMatchText(value: string): string {
  return value.toLocaleLowerCase().replace(/[^\p{L}\p{N}]/gu, '')
}

function scrollToOutlineEntry(
  root: HTMLElement | null,
  entry: OutlineEntry,
  totalLength: number,
  behavior: ScrollBehavior = 'smooth',
): boolean {
  if (!root) return false
  if (entry.headingIndex !== null) {
    const headings = root.querySelectorAll<HTMLElement>('h1[id], h2[id], h3[id], h4[id]')
    const target = headings[entry.headingIndex]
    if (target) {
      target.scrollIntoView?.({ block: 'start', behavior })
      return true
    }
  } else {
    const expected = normalizeMatchText(entry.text)
    if (expected) {
      const blocks = root.querySelectorAll<HTMLElement>('article p, article li, article h1, article h2, article h3, article h4')
      for (const el of blocks) {
        const candidate = normalizeMatchText(el.textContent ?? '')
        if (candidate === expected || candidate.startsWith(expected)) {
          el.scrollIntoView?.({ block: 'start', behavior })
          return true
        }
      }
    }
  }
  if (totalLength > 0 && entry.offset >= 0) {
    const top = (entry.offset / totalLength) * root.scrollHeight
    if (typeof root.scrollTo === 'function') {
      root.scrollTo({ top, behavior })
    } else {
      root.scrollTop = top
    }
    return true
  }
  return false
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

interface ReaderProps {
  material: MaterialItem
  projects: ChatProject[]
  /** Whether an embedding model is configured, so a semantic index can be built. */
  semanticAvailable: boolean
  initialEditing?: boolean
  onBack: () => void
  onRemove: (m: MaterialItem) => Promise<void>
  onRetryIndex: (m: MaterialItem) => Promise<void>
  onSetProjects: (m: MaterialItem, ids: number[]) => Promise<void>
  onStartLearning: (m: MaterialItem) => Promise<LearningAnalysisResponse>
  onSave?: (m: MaterialItem, data: { title?: string; content?: string }) => Promise<MaterialItem>
  onConsumedInitialEdit?: () => void
  onSearchContent?: (query: string) => void
}

export const MaterialReader = memo(function MaterialReader({
  material,
  projects,
  semanticAvailable,
  initialEditing = false,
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
  const [learning, setLearning] = useState(false)
  const [proposalId, setProposalId] = useState<number | null>(null)
  const [savedProposalId, setSavedProposalId] = useState<number | null>(null)
  const [studyResult, setStudyResult] = useState<LearningAnalysisResponse | null>(null)
  const [alreadyPlanned, setAlreadyPlanned] = useState(false)
  const [retrying, setRetrying] = useState(false)
  const [imageLightboxOpen, setImageLightboxOpen] = useState(false)
  const [currentPdfPage, setCurrentPdfPage] = useState(1)
  const [docRoleChoice, setDocRoleChoice] = useState<{ materialId: number; role: MaterialDocRole } | null>(null)
  const [updatingRole, setUpdatingRole] = useState(false)
  const urlView = routeParams.get('view')
  const [readerViewChoice, setReaderViewChoice] = useState<{ materialId: number; view: 'read' | 'mindmap' | 'roadmap' } | null>(null)
  const defaultReaderView: 'read' | 'mindmap' | 'roadmap' =
    urlView === 'mindmap' || urlView === 'roadmap'
      ? urlView
      : (material.content_status === 'partial' && (material.outline_status === 'ready' || material.outline_status === 'scanned')
        ? 'mindmap'
        : 'read')
  const readerView: 'read' | 'mindmap' | 'roadmap' =
    readerViewChoice && readerViewChoice.materialId === material.id ? readerViewChoice.view : defaultReaderView
  const setReaderView = useCallback((nextView: 'read' | 'mindmap' | 'roadmap') => {
    setReaderViewChoice({ materialId: material.id, view: nextView })
  }, [material.id])
  const [pdfChoice, setPdfChoice] = useState<{ materialId: number; mode: 'text' | 'pdf' } | null>(null)
  const [limit, setLimit] = useState(RENDER_CHUNK)
  const [pendingJump, setPendingJump] = useState<{ entry: OutlineEntry; nonce: number } | null>(null)
  const jumpNonceRef = useRef(0)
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
  const raw = detail.data?.content ?? material.content ?? ''
  const isEditableDoc = (kind === 'md' || kind === 'txt') && Boolean(onSave)
  const [editing, setEditing] = useState(() => Boolean(initialEditing && isEditableDoc))
  const [draftTitle, setDraftTitle] = useState(leafTitle)
  const [draftContent, setDraftContent] = useState(raw)
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState<string | null>(null)
  const [, setSyncRev] = useState(0)
  const lastSyncedRawRef = useRef(raw)
  const lastSyncedTitleRef = useRef(leafTitle)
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
  useRightRailObstruction(!editing && outline.length >= 2)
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
  const progressBarRef = useRef<HTMLDivElement | null>(null)
  const hasOutlineRail = !editing && readerView === 'read' && outline.length >= 2
  const { active: activeOutlineIdx, setActive: setActiveOutlineIdx, progressPct } = useOutlineScrollSpy({
    items: hasOutlineRail ? outline : [],
    scrollRoot: scrollRef,
    offsetPx: validLinkedTask ? 128 : 96,
  })

  useEffect(() => {
    const root = scrollRef.current
    if (!root) return
    let raf = 0
    const syncBar = () => {
      raf = 0
      const top = root.scrollTop
      const maxScroll = Math.max(0, root.scrollHeight - root.clientHeight)
      const ratio = maxScroll > 0 ? Math.min(1, Math.max(0, top / maxScroll)) : 0
      progressBarRef.current?.style.setProperty('--read-progress', ratio.toFixed(4))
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
      await onSave(material, { content: updated })
      lastSyncedRawRef.current = updated
      setDraftContent(updated)
    }
  }, [isEditableDoc, material, onSave, raw])
  // No extraction is not a failure to read the original (e.g. scanned PDFs).
  // Scope explicit choices to their source so a new material never inherits them.
  const pdfViewMode = pdfChoice?.materialId === material.id
    ? pdfChoice.mode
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
        syncedRaw: string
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

      const run = async (): Promise<boolean> => {
        let pendingSnap = opts?.snapshot ?? null
        const targetMaterialId = pendingSnap ? pendingSnap.material.id : latestEditRef.current.material.id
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
              syncedRaw: lastSyncedRawRef.current,
            }
            pendingSnap = null

            if (cur.material.id !== targetMaterialId) break
            const trimmed = cur.draftTitle.trim()
            if (!trimmed) {
              if (explicit) toast.error('标题不能为空')
              return !explicit
            }
            const nextLeaf =
              cur.parsedName.toLowerCase().endsWith('.md') && !trimmed.toLowerCase().endsWith('.md')
                ? `${trimmed}.md`
                : trimmed
            const fullTitle = buildMaterialTitle(cur.parsedFolder, nextLeaf)

            const payload: { title?: string; content?: string } = {}
            if (trimmed !== cur.syncedTitle) payload.title = fullTitle
            if (cur.draftContent !== cur.syncedRaw) payload.content = cur.draftContent
            if (payload.title === undefined && payload.content === undefined) {
              if (mountedRef.current && activeMaterialIdRef.current === targetMaterialId) {
                setSaveError(null)
              }
              break
            }

            if (mountedRef.current && activeMaterialIdRef.current === targetMaterialId) {
              setSaving(true)
              setSaveError(null)
            }

            const saved = await onSaveRef.current!(cur.material, payload)
            const savedRaw = payload.content !== undefined ? (saved?.content ?? cur.draftContent) : cur.syncedRaw
            const savedLeaf =
              payload.title !== undefined
                ? displayTitle(parseMaterialPath(saved?.title ?? fullTitle).name)
                : cur.syncedTitle
            if (activeMaterialIdRef.current === targetMaterialId) {
              lastSyncedRawRef.current = savedRaw
              lastSyncedTitleRef.current = savedLeaf
              failedSaveSigRef.current = null
              if (mountedRef.current) setSyncRev(n => n + 1)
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

            if (mountedRef.current && activeMaterialIdRef.current === targetMaterialId) {
              setSaveError(null)
            }
            break
          }
          return true
        } catch (error) {
          const msg = getApiErrorMessage(error, '自动保存失败，请稍后重试')
          if (mountedRef.current && activeMaterialIdRef.current === targetMaterialId) {
            const sig = JSON.stringify([targetMaterialId, latestEditRef.current.draftTitle, latestEditRef.current.draftContent])
            if (explicit || failedSaveSigRef.current !== sig) {
              failedSaveSigRef.current = sig
              toast.error(msg)
            }
            setSaveError(msg)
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
    lastSyncedTitleRef.current = leafTitle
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
            syncedRaw: lastSyncedRawRef.current,
          },
        })
      }
    }
    // Reset local reader/editor state only when switching materials.
  }, [material.id])

  useEffect(() => {
    if (initialEditing && isEditableDoc) {
      setEditing(true)
      onConsumedInitialEdit?.()
    }
  }, [initialEditing, isEditableDoc, onConsumedInitialEdit])

  useEffect(() => {
    if (raw !== lastSyncedRawRef.current && draftContent === lastSyncedRawRef.current) {
      setDraftContent(raw)
      lastSyncedRawRef.current = raw
    }
  }, [raw, draftContent])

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
    if (!draftTitle.trim()) return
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
        const saved = await onSave(material, { title: fullTitle })
        const savedLeaf = displayTitle(parseMaterialPath(saved?.title ?? fullTitle).name)
        lastSyncedTitleRef.current = savedLeaf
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

  const switchEditMode = async (next: 'read' | 'write') => {
    if (next === 'write') {
      setDraftTitle(leafTitle)
      setDraftContent(raw)
      lastSyncedRawRef.current = raw
      lastSyncedTitleRef.current = leafTitle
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
    if (content.length > limit && entry.offset >= limit - 180) {
      setLimit(Math.min(content.length, entry.offset + RENDER_CHUNK))
      setPendingJump({ entry, nonce: ++jumpNonceRef.current })
      return
    }
    scrollToOutlineEntry(scrollRef.current, entry, content.length, 'smooth')
  }

  useEffect(() => {
    if (!pendingJump) return
    if (content.length > limit && pendingJump.entry.offset >= limit - 180) return
    const target = pendingJump.entry
    const frame = requestAnimationFrame(() => {
      scrollToOutlineEntry(scrollRef.current, target, content.length, 'smooth')
      setPendingJump(current => (current?.nonce === pendingJump.nonce ? null : current))
    })
    return () => cancelAnimationFrame(frame)
  }, [pendingJump, limit, content.length])

  // URL-bound chapter navigation is stable across reloads, not only on clicks
  // within the outline. Large sources reveal the relevant text chunk first.
  useEffect(() => {
    if (!validLinkedChapter || !chapters.data || !content) return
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
      if (!root) return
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
      sessionStorage.setItem('mx_pending_coach_images', JSON.stringify([dataUrl]))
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

  const learn = async () => {
    if (alreadyPlanned) {
      navigate('/goals')
      return
    }
    if (savedProposalId) {
      setProposalId(savedProposalId)
      return
    }
    setLearning(true)
    try {
      const r = await onStartLearning(material)
      setStudyResult(r)
      if (r.status === 'already_planned') {
        setAlreadyPlanned(true)
        toast.info('这份资料已经安排过学习任务', {
          description: '前往目标页，继续完成尚未学完的任务。',
          actions: [{ label: '查看目标', onClick: () => navigate('/goals') }],
        })
      } else if (r.status === 'no_text') {
        toast.warning('这份资料里没有能识别的文字', {
          description: '可能是扫描版 PDF。请尝试上传带有文字的文件。',
        })
      } else if (r.status === 'no_chapters') {
        toast.warning('没能识别出这份资料的章节', {
          description: '可以重试，或者手动添加章节后再开始学习。',
          actions: [{ label: '重试', onClick: () => void learn() }],
        })
      } else if (r.proposal?.id) {
        setSavedProposalId(r.proposal.id)
        setProposalId(r.proposal.id)
      } else {
        toast.warning('学习方案暂时不可用，请重新分析资料。')
      }
    } catch (error) {
      toast.error(getApiErrorMessage(error, '没能开始学习，请稍后重试'))
    } finally {
      setLearning(false)
    }
  }

  const hasInlineProjects = myProjects.length > 0 || projects.length > 0
  const menu = [
    ...(!hasInlineProjects
      ? [{ key: 'projects', label: '归入项目…', icon: <FolderKanban />, onSelect: () => setProjectsOpen(true) }]
      : []),
    { key: 'note', label: '写一篇读书笔记', icon: <NotebookPen />, onSelect: () => navigate('/notes?new=1') },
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
              onSelect={(entry, idx) => {
                setActiveOutlineIdx(idx)
                handleOutlineJump(entry)
              }}
            />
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
            saveError ? (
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
          {kind === 'pdf' && (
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
          {canAdjustReading && (
            <div className={s.progressTrack} aria-hidden>
              <div ref={progressBarRef} className={s.progressFill} />
            </div>
          )}
        </div>

        {validLinkedTask && <StudyBar key={linkedTaskId} taskId={linkedTaskId}
          materialId={material.id} chapterId={validLinkedChapter ? linkedChapterId : null} />}

        <div
          className={s.readerBody}
          style={readingStyleVars}
          data-no-outline={!hasOutlineRail || undefined}
          data-has-studybar={validLinkedTask || undefined}
        >
          <article ref={articleRef}>
            <header className={s.head} key={material.id}>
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
                      <SplitAction
                        tone="ink"
                        accent="live"
                        icon={<GraduationCap strokeWidth={1.6} />}
                        loading={learning || lesson.isLoading}
                        label={lesson.data?.action?.kind === 'resume_chapter' ? '继续学习' : lesson.data && !lesson.data.action ? '直接提问' : '开始学这份资料'}
                        onClick={() => {
                          const cid = lesson.data?.action && lesson.data.chapter_id
                          navigate(cid ? `/?material_id=${material.id}&chapter_id=${cid}` : `/?material_id=${material.id}&reader=1`)
                        }}
                        menu={{
                          ariaLabel: '更多学习方式',
                          items: [
                            { key: 'proposal', label: alreadyPlanned ? '查看学习任务' : savedProposalId ? '查看学习方案' : '分析整书并拟定方案', icon: <GraduationCap />, onSelect: () => void learn() },
                            { key: 'plan', label: '排学习计划', icon: <CalendarDays strokeWidth={1.5} />, onSelect: discussPlan },
                            { key: 'note', label: '写一篇读书笔记', icon: <NotebookPen strokeWidth={1.5} />, onSelect: () => navigate('/notes?new=1') },
                          ],
                        }}
                      />
                      <Button
                        variant="secondary"
                        className={s.quizActionBtn}
                        icon={<Sparkles strokeWidth={1.5} className={s.quizActionIcon} />}
                        disabled={chapters.isLoading}
                        onClick={quiz}
                      >
                        从资料出题
                      </Button>
                      <Button
                        variant="secondary"
                        icon={<BookOpenText strokeWidth={1.5} />}
                        onClick={() => navigate(`/?material_id=${material.id}&reader=1`)}
                      >
                        对话精读
                      </Button>
                    </>
                  )}
                </div>
              )}

              {!editing && kind !== 'image' && lesson.data?.action && (
                <section aria-label={tr('本次学习起点')}>
                  <strong>{lesson.data.chapter_title}{lesson.data.source_position?.page_start ? ` · 第 ${lesson.data.source_position.page_start} 页` : ''}</strong>
                  <p>{lesson.data.excerpt}</p>
                  <small>{lesson.data.action.prompt_preview}</small>
                </section>
              )}
              {!editing && kind !== 'image' && (lesson.isError || (lesson.data && !lesson.data.action)) && (
                <Notice tone="ink" title={tr('暂未定位到可读章节')} actions={
                  <Button size="sm" variant="secondary" loading={lesson.isFetching} onClick={() => void lesson.refetch()}>{tr('重试定位')}</Button>
                }>
                  {tr('可在原文中选段追问、识别扫描页，或直接向教练提问。')}
                  <Button size="sm" variant="ghost" onClick={() => { setReaderView('read'); if (kind === 'pdf') setPdfViewMode('pdf') }}>{tr('查看原文选段')}</Button>
                </Notice>
              )}
              {!editing && (kind !== 'image' || hasInlineProjects) && (
                <div className={s.headFoot}>
                  {kind !== 'image' && (
                    <Segmented
                      size="sm"
                      ariaLabel={tr('资料视图切换')}
                      value={readerView}
                      onChange={setReaderView}
                      options={[
                        { value: 'read', label: tr('原文阅读') },
                        { value: 'mindmap', label: tr('全书知识导图') },
                        { value: 'roadmap', label: tr('AI 推荐学习路线') },
                      ]}
                    />
                  )}
                  {hasInlineProjects && (
                    <div className={s.projects}>
                      <span>项目</span>
                      {myProjects.length === 0 ? (
                        <button type="button" className={s.projectChip} onClick={() => setProjectsOpen(true)}>
                          未归入项目
                        </button>
                      ) : (
                        myProjects.map(p => (
                          <button key={p.id} type="button" className={s.projectChip} onClick={() => setProjectsOpen(true)} style={{ '--dot': p.color } as CSSProperties}>
                            <i aria-hidden />
                            {p.name}
                          </button>
                        ))
                      )}
                    </div>
                  )}
                </div>
              )}
            </header>

            {!editing && readerView === 'read' && kind === 'pdf' && (
              <ScannedPdfOcrBar
                material={detail.data ?? material}
                chapters={chapters.data ?? []}
                currentPage={pdfViewMode === 'pdf' ? currentPdfPage : undefined}
              />
            )}

            {!editing && readerView !== 'read' ? (
              <MaterialWorkspacePanel materialId={material.id} view={readerView} />
            ) : editing ? (
              <div className={`${s.editorHost} mx-md`}>
                <Suspense fallback={<Skeleton height={320} radius={10} />}>
                  <MarkdownLiveEditor
                    key={material.id}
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
                  key={material.id}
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
                    <Button size="sm" variant="secondary" icon={<Pencil />} onClick={() => setEditing(true)}>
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

          {hasOutlineRail && (
            <Outline
              items={outline}
              active={activeOutlineIdx}
              progressPct={progressPct}
              chapters={chapters.data}
              onJump={(entry, idx) => {
                setActiveOutlineIdx(idx)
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
      <PlanProposalSheet
        key={proposalId ?? 'closed'}
        proposalId={proposalId}
        analysis={studyResult ? {
          status: studyResult.status, ai: studyResult.ai,
          chapterCount: studyResult.chapter_count,
          withoutPoints: studyResult.coverage.chapters - studyResult.coverage.chapters_with_points,
        } : null}
        onClose={() => setProposalId(null)}
        onDiscuss={discussPlan}
        onConfirmed={() => setAlreadyPlanned(true)}
      />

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
