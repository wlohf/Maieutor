import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type DragEvent,
  type WheelEvent,
} from 'react'
import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ChevronDown,
  Folder,
  FolderPlus,
  MessageSquarePlus,
  Plus,
  Search,
  X,
} from 'lucide-react'
import { Button, Confirm, Dialog, Input, Skeleton, toast } from '../../ui'
import {
  deleteConversation,
  deleteProject,
  listConversations,
  listProjects,
  updateConversation,
  type ChatProject,
  type Conversation,
} from '../../services/conversationApi'
import { deleteSideThread, listSideThreads, type SideThreadItem } from '../../services/sideThreadsApi'
import { useCompanion } from '../../features/companion/companionStore'
import { getConversationPath } from '../../services/conversationRoute'
import { qk } from '../queryClient'
import { ProjectDialog } from '../../features/coach/ProjectDialog'
import { ConversationRow, ProjectFolderItem, SideThreadRow } from './ChatSidebarItems'
import s from './shell.module.css'
import { tr, trf, useLocaleStore } from '../../i18n'

const RECENT_BATCH_SIZE = 8
const API_PAGE_SIZE = 24
const SEARCH_PAGE_SIZE = 50
const SIDE_THREAD_PREVIEW_LIMIT = 6
const EXPANDED_PROJECTS_KEY = 'mx_sidebar_expanded_projects'
const PINNED_OPEN_KEY = 'mx_sidebar_pinned_open'
const PROJECTS_OPEN_KEY = 'mx_sidebar_projects_open'
const SIDE_THREADS_OPEN_KEY = 'mx_sidebar_side_threads_open'
const RECENT_OPEN_KEY = 'mx_sidebar_recent_open'

type DropTarget = 'recent' | number

function message(error: unknown): string {
  return error instanceof Error ? error.message : tr('操作失败，请稍后重试')
}

function readBool(key: string, fallback = true): boolean {
  try {
    const raw = localStorage.getItem(key)
    if (raw === null) return fallback
    return raw === 'true'
  } catch {
    return fallback
  }
}

function writeBool(key: string, value: boolean) {
  try {
    localStorage.setItem(key, String(value))
  } catch {
    /* storage may be unavailable */
  }
}

function readExpandedProjects(): number[] {
  try {
    const raw = localStorage.getItem(EXPANDED_PROJECTS_KEY)
    if (!raw) return []
    const parsed = JSON.parse(raw)
    return Array.isArray(parsed)
      ? parsed.filter((id): id is number => typeof id === 'number' && Number.isFinite(id))
      : []
  } catch {
    return []
  }
}

function writeExpandedProjects(ids: number[]) {
  try {
    localStorage.setItem(EXPANDED_PROJECTS_KEY, JSON.stringify(ids))
  } catch {
    /* storage may be unavailable */
  }
}

export function ChatSidebarSection({
  ready,
  pathname,
  onGo,
  onLayoutChange,
}: {
  ready: boolean
  pathname: string
  onGo: (to: string) => void
  onLayoutChange?: () => void
}) {
  useLocaleStore(st => st.locale)
  const qc = useQueryClient()
  const [pinnedOpen, setPinnedOpen] = useState(() => readBool(PINNED_OPEN_KEY, true))
  const [projectsOpen, setProjectsOpen] = useState(() => readBool(PROJECTS_OPEN_KEY, true))
  const [sideThreadsOpen, setSideThreadsOpen] = useState(() => readBool(SIDE_THREADS_OPEN_KEY, true))
  const [showAllSideThreads, setShowAllSideThreads] = useState(false)
  const [recentOpen, setRecentOpen] = useState(() => readBool(RECENT_OPEN_KEY, true))
  const [recentLimit, setRecentLimit] = useState(RECENT_BATCH_SIZE)
  const [expandedProjectIds, setExpandedProjectIds] = useState<number[]>(readExpandedProjects)
  const [showSearch, setShowSearch] = useState(false)
  const [search, setSearch] = useState('')
  const [renaming, setRenaming] = useState<{ id: number; title: string } | null>(null)
  const [moving, setMoving] = useState<Conversation | null>(null)
  const [deleting, setDeleting] = useState<Conversation | null>(null)
  const [deletingSideThread, setDeletingSideThread] = useState<SideThreadItem | null>(null)
  const [projectDialogOpen, setProjectDialogOpen] = useState(false)
  const [editingProject, setEditingProject] = useState<ChatProject | null>(null)
  const [deletingProject, setDeletingProject] = useState<ChatProject | null>(null)
  const [saving, setSaving] = useState(false)
  const [dragging, setDragging] = useState<Conversation | null>(null)
  const [dropTarget, setDropTarget] = useState<DropTarget | null>(null)
  const [historyEdge, setHistoryEdge] = useState<{ top: boolean; bottom: boolean }>({ top: false, bottom: false })
  const companionOpen = useCompanion(st => st.open)
  const companionMode = useCompanion(st => st.mode)
  const activeSideThreadId = useCompanion(st => st.sideThreadId)

  const searchInputRef = useRef<HTMLInputElement | null>(null)
  const historyRef = useRef<HTMLDivElement | null>(null)
  const lastLoadMoreAt = useRef(0)

  const trimmedSearch = search.trim()
  const isSearching = trimmedSearch.length > 0

  const projects = useQuery({
    queryKey: qk.projects,
    queryFn: listProjects,
    enabled: ready,
    staleTime: 60_000,
  })

  const sideThreadsQuery = useQuery({
    queryKey: ['side-threads', 'all'],
    queryFn: () => listSideThreads({ limit: 50 }),
    enabled: ready,
    staleTime: 20_000,
  })

  // Unified paginated feed across both project & standalone chats (SQL orders is_pinned DESC, updated_at DESC).
  // Supplies 置顶, warm previews for projects, and 最近对话 (which intentionally includes recent project chats).
  const recentQuery = useInfiniteQuery({
    queryKey: qk.sidebarRecentConversations,
    queryFn: ({ pageParam }) =>
      listConversations({
        skip: pageParam,
        limit: API_PAGE_SIZE,
        archived: false,
      }),
    initialPageParam: 0,
    getNextPageParam: (lastPage, pages) =>
      lastPage.length === API_PAGE_SIZE ? pages.length * API_PAGE_SIZE : undefined,
    enabled: ready && !isSearching,
    staleTime: 20_000,
  })

  // Cross-project search when user types in the search well.
  const searchQuery = useInfiniteQuery({
    queryKey: ['conversations', 'sidebar', 'search', trimmedSearch],
    queryFn: ({ pageParam }) =>
      listConversations({
        skip: pageParam,
        limit: SEARCH_PAGE_SIZE,
        archived: false,
        search: trimmedSearch,
      }),
    initialPageParam: 0,
    getNextPageParam: (lastPage, pages) =>
      lastPage.length === SEARCH_PAGE_SIZE ? pages.length * SEARCH_PAGE_SIZE : undefined,
    enabled: ready && isSearching,
    staleTime: 10_000,
  })

  const activeProjects = useMemo(
    () => (projects.data ?? []).filter(p => !p.is_archived),
    [projects.data],
  )
  const projectById = useMemo(
    () => new Map(activeProjects.map(p => [p.id, p])),
    [activeProjects],
  )
  const expandedSet = useMemo(() => new Set(expandedProjectIds), [expandedProjectIds])

  const loadedConversations = useMemo(() => {
    const seen = new Map<number, Conversation>()
    for (const page of recentQuery.data?.pages ?? []) {
      for (const c of page) {
        if (!c.is_archived && !seen.has(c.id)) seen.set(c.id, c)
      }
    }
    return Array.from(seen.values())
  }, [recentQuery.data])

  const pinnedRows = useMemo(
    () => loadedConversations.filter(c => c.is_pinned),
    [loadedConversations],
  )

  // Recent chats include BOTH standalone chats and project chats (newest first), excluding pinned ones shown above.
  const allRecentRows = useMemo(
    () => loadedConversations.filter(c => !c.is_pinned),
    [loadedConversations],
  )
  const visibleRecentRows = useMemo(
    () => allRecentRows.slice(0, recentLimit),
    [allRecentRows, recentLimit],
  )
  const hasMoreRecent = allRecentRows.length > recentLimit || Boolean(recentQuery.hasNextPage)

  const previewByProject = useMemo(() => {
    const map = new Map<number, Conversation[]>()
    for (const c of loadedConversations) {
      if (c.project_id !== null) {
        const list = map.get(c.project_id)
        if (list) list.push(c)
        else map.set(c.project_id, [c])
      }
    }
    return map
  }, [loadedConversations])

  const searchRows = useMemo(
    () => (searchQuery.data?.pages.flat() ?? []).filter(c => !c.is_archived),
    [searchQuery.data],
  )

  const sideThreads = useMemo(
    () => (sideThreadsQuery.data ?? []).filter(t => t.status !== 'dismissed'),
    [sideThreadsQuery.data],
  )
  const visibleSideThreads = useMemo(
    () => (showAllSideThreads ? sideThreads : sideThreads.slice(0, SIDE_THREAD_PREVIEW_LIMIT)),
    [showAllSideThreads, sideThreads],
  )
  const hiddenSideThreadCount = sideThreads.length - visibleSideThreads.length

  const matchedSideThreads = useMemo(() => {
    if (!isSearching) return []
    const needle = trimmedSearch.toLowerCase()
    return sideThreads.filter(t =>
      t.term.toLowerCase().includes(needle)
      || (t.confusion_point ?? '').toLowerCase().includes(needle)
      || (t.resolution_summary ?? '').toLowerCase().includes(needle),
    )
  }, [isSearching, sideThreads, trimmedSearch])

  // Auto-fetch next API page if pinned items took up page 0 and fewer than recentLimit non-pinned chats are buffered.
  useEffect(() => {
    if (!ready || isSearching || !recentOpen) return
    if (allRecentRows.length < recentLimit && recentQuery.hasNextPage && !recentQuery.isFetchingNextPage) {
      void recentQuery.fetchNextPage()
    }
  }, [ready, isSearching, recentOpen, allRecentRows.length, recentLimit, recentQuery])

  const togglePinnedOpen = useCallback(() => {
    setPinnedOpen(prev => {
      const next = !prev
      writeBool(PINNED_OPEN_KEY, next)
      return next
    })
  }, [])

  const toggleProjectsOpen = useCallback(() => {
    setProjectsOpen(prev => {
      const next = !prev
      writeBool(PROJECTS_OPEN_KEY, next)
      return next
    })
  }, [])

  const toggleSideThreadsOpen = useCallback(() => {
    setSideThreadsOpen(prev => {
      const next = !prev
      writeBool(SIDE_THREADS_OPEN_KEY, next)
      return next
    })
  }, [])

  const toggleRecentOpen = useCallback(() => {
    setRecentOpen(prev => {
      const next = !prev
      writeBool(RECENT_OPEN_KEY, next)
      return next
    })
  }, [])

  const toggleProject = useCallback((projectId: number) => {
    setExpandedProjectIds(prev => {
      const next = prev.includes(projectId) ? prev.filter(id => id !== projectId) : [...prev, projectId]
      writeExpandedProjects(next)
      return next
    })
  }, [])

  const expandProject = useCallback((projectId: number) => {
    setProjectsOpen(true)
    writeBool(PROJECTS_OPEN_KEY, true)
    setExpandedProjectIds(prev => {
      if (prev.includes(projectId)) return prev
      const next = [...prev, projectId]
      writeExpandedProjects(next)
      return next
    })
  }, [])

  const loadMoreRecent = useCallback(() => {
    if (!hasMoreRecent || recentQuery.isFetchingNextPage) return
    const now = Date.now()
    if (now - lastLoadMoreAt.current < 220) return
    lastLoadMoreAt.current = now
    setRecentLimit(prev => {
      const next = prev + RECENT_BATCH_SIZE
      if (allRecentRows.length < next && recentQuery.hasNextPage && !recentQuery.isFetchingNextPage) {
        void recentQuery.fetchNextPage()
      }
      return next
    })
  }, [allRecentRows.length, hasMoreRecent, recentQuery])

  const syncHistoryEdges = useCallback(() => {
    const el = historyRef.current
    if (!el) return
    const top = el.scrollTop > 4
    const bottom = el.scrollHeight - el.scrollTop - el.clientHeight > 6
    setHistoryEdge(prev => (prev.top === top && prev.bottom === bottom ? prev : { top, bottom }))
  }, [])

  const handleHistoryScroll = useCallback(() => {
    syncHistoryEdges()
    if (isSearching || !recentOpen) return
    const el = historyRef.current
    if (!el) return
    if (el.scrollHeight - el.scrollTop - el.clientHeight <= 24) {
      loadMoreRecent()
    }
  }, [isSearching, loadMoreRecent, recentOpen, syncHistoryEdges])

  const handleHistoryWheel = useCallback(
    (event: WheelEvent<HTMLDivElement>) => {
      if (isSearching || !recentOpen || event.deltaY <= 0 || !hasMoreRecent) return
      const el = historyRef.current
      if (!el) return
      if (el.scrollHeight - el.scrollTop - el.clientHeight <= 24) {
        loadMoreRecent()
      }
    },
    [hasMoreRecent, isSearching, loadMoreRecent, recentOpen],
  )

  useLayoutEffect(() => {
    syncHistoryEdges()
  }, [visibleRecentRows.length, searchRows.length, isSearching, recentOpen, syncHistoryEdges])

  useEffect(() => {
    onLayoutChange?.()
  }, [
    showSearch,
    isSearching,
    pinnedOpen,
    projectsOpen,
    sideThreadsOpen,
    showAllSideThreads,
    recentOpen,
    pinnedRows.length,
    sideThreads.length,
    visibleRecentRows.length,
    searchRows.length,
    activeProjects.length,
    expandedProjectIds,
    onLayoutChange,
  ])

  useEffect(() => {
    if (!showSearch) return
    const id = window.requestAnimationFrame(() => searchInputRef.current?.focus())
    return () => window.cancelAnimationFrame(id)
  }, [showSearch])

  const invalidate = useCallback(async () => {
    await Promise.all([
      qc.invalidateQueries({ queryKey: ['conversations'] }),
      qc.invalidateQueries({ queryKey: qk.projects }),
    ])
  }, [qc])

  const modify = useCallback(
    async (c: Pick<Conversation, 'id'>, data: Parameters<typeof updateConversation>[1], success: string) => {
      try {
        await updateConversation(c.id, data)
        await invalidate()
        if (data.is_archived === true && pathname === getConversationPath(c.id)) onGo('/')
        toast.success(success)
        return true
      } catch (error) {
        toast.error(message(error))
        return false
      }
    },
    [invalidate, onGo, pathname],
  )

  const saveTitle = async () => {
    if (!renaming || saving) return
    const title = renaming.title.trim()
    if (!title) return
    setSaving(true)
    try {
      if (await modify({ id: renaming.id }, { title }, tr('已重命名'))) {
        window.dispatchEvent(new CustomEvent('mx:conversation-renamed', { detail: { id: renaming.id, title } }))
        setRenaming(null)
      }
    } finally {
      setSaving(false)
    }
  }

  const openProjectModal = useCallback((project?: ChatProject) => {
    setEditingProject(project ?? null)
    setProjectDialogOpen(true)
  }, [])

  const openProjectWorkspace = useCallback(
    (project: ChatProject) => {
      expandProject(project.id)
      onGo('/?project_id=' + project.id)
    },
    [expandProject, onGo],
  )

  const openConversation = useCallback(
    (id: number) => {
      onGo(getConversationPath(id))
    },
    [onGo],
  )

  const openSideThreadItem = useCallback(
    (thread: SideThreadItem) => {
      if (thread.conversation_id && pathname !== getConversationPath(thread.conversation_id)) {
        onGo(getConversationPath(thread.conversation_id))
      }
      useCompanion.getState().openSideThread(thread.id)
    },
    [onGo, pathname],
  )

  const openNewSideThread = useCallback(() => {
    useCompanion.getState().openSideThread(null)
  }, [])

  const handleDragStart = useCallback((conversation: Conversation, event: DragEvent) => {
    setDragging(conversation)
    event.dataTransfer.effectAllowed = 'move'
    event.dataTransfer.setData('text/plain', String(conversation.id))
  }, [])

  const handleDragEnd = useCallback(() => {
    setDragging(null)
    setDropTarget(null)
  }, [])

  const canDropOn = useCallback(
    (target: DropTarget) => {
      if (!dragging) return false
      if (target === 'recent') return dragging.project_id !== null
      return dragging.project_id !== target
    },
    [dragging],
  )

  const dropChat = useCallback(
    (event: DragEvent, target: DropTarget) => {
      if (!dragging || !canDropOn(target)) return
      event.preventDefault()
      event.stopPropagation()
      const movingId = dragging.id
      setDragging(null)
      setDropTarget(null)
      if (typeof target === 'number') expandProject(target)
      void modify(
        { id: movingId },
        { project_id: target === 'recent' ? null : target },
        tr(target === 'recent' ? '已移出项目' : '已移入项目'),
      )
    },
    [canDropOn, dragging, expandProject, modify],
  )

  const dropProps = useCallback(
    (target: DropTarget) => ({
      onDragOver: (event: DragEvent) => {
        if (!canDropOn(target)) return
        event.preventDefault()
        event.stopPropagation()
        event.dataTransfer.dropEffect = 'move'
        setDropTarget(target)
      },
      onDragLeave: (event: DragEvent) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
          setDropTarget(prev => (prev === target ? null : prev))
        }
      },
      onDrop: (event: DragEvent) => dropChat(event, target),
    }),
    [canDropOn, dropChat],
  )

  const handleRename = useCallback((c: Conversation) => {
    setRenaming({ id: c.id, title: c.title || '' })
  }, [])

  const handleTogglePin = useCallback(
    (c: Conversation) => {
      void modify(c, { is_pinned: !c.is_pinned }, tr(c.is_pinned ? '已取消置顶' : '已置顶'))
    },
    [modify],
  )

  const newChat = () => {
    onGo('/?project_id=none')
  }

  const draggingFromProject = dragging !== null && dragging.project_id !== null

  return (
    <div
      className={s.chatSection}
      aria-label="聊天管理"
      data-dragging-any={dragging !== null || undefined}
    >
      <div className={s.chatToolbar}>
        <span className={s.chatToolbarLabel}>对话管理</span>
        <div className={s.chatToolActions}>
          <button
            type="button"
            className={s.chatToolIcon}
            title="搜索聊天记录"
            aria-label="搜索聊天记录"
            data-active={showSearch || undefined}
            onClick={() => setShowSearch(v => !v)}
          >
            <Search />
          </button>
          <button
            type="button"
            className={`${s.chatToolIcon} ${s.chatToolIconPrimary}`}
            title="新对话"
            aria-label="新对话"
            onClick={newChat}
          >
            <MessageSquarePlus />
          </button>
        </div>
      </div>

      {/* Smooth collapsible inline search well */}
      <div className={s.chatCollapse} data-open={showSearch ? 'true' : 'false'}>
        <div className={s.chatCollapseInner}>
          {showSearch && (
            <div className={s.chatSearch}>
              <div className={s.chatSearchWell}>
                <Search className={s.chatSearchIcon} aria-hidden="true" />
                <input
                  ref={searchInputRef}
                  type="search"
                  className={s.chatSearchField}
                  placeholder="搜索标题或消息…"
                  aria-label="搜索聊天记录内容"
                  value={search}
                  onChange={event => setSearch(event.target.value)}
                  onKeyDown={event => {
                    if (event.key === 'Escape') {
                      setSearch('')
                      setShowSearch(false)
                    }
                  }}
                />
                <button
                  type="button"
                  className={s.chatSearchClear}
                  aria-label="清除搜索"
                  onClick={() => {
                    setSearch('')
                    setShowSearch(false)
                  }}
                >
                  <X />
                </button>
              </div>
            </div>
          )}
        </div>
      </div>

      {isSearching ? (
        /* Search results across both projects and standalone recent chats */
        <div className={s.chatBlock}>
          <div className={s.chatGroupHead}>
            <span>搜索结果</span>
          </div>
          <div
            ref={historyRef}
            className={s.chatHistory}
            data-scroll-top={historyEdge.top || undefined}
            data-scroll-bottom={historyEdge.bottom || undefined}
            onScroll={syncHistoryEdges}
          >
            {searchQuery.isPending && ready ? (
              <div className={s.chatSkeletons} aria-busy="true" aria-label="正在搜索…">
                <Skeleton width="84%" height={22} radius={7} />
                <Skeleton width="68%" height={22} radius={7} />
              </div>
            ) : searchQuery.isError ? (
              <button type="button" className={s.chatLoadMore} onClick={() => void searchQuery.refetch()}>
                加载失败，点击重试
              </button>
            ) : searchRows.length === 0 && matchedSideThreads.length === 0 ? (
              <p className={s.chatEmpty}>没有匹配的对话</p>
            ) : (
              <>
                {searchRows.map(c => (
                  <ConversationRow
                    key={c.id}
                    conversation={c}
                    variant="search"
                    isActive={pathname === getConversationPath(c.id)}
                    isDragging={dragging?.id === c.id}
                    parentProject={c.project_id !== null ? projectById.get(c.project_id) ?? null : null}
                    onOpen={openConversation}
                    onDragStart={handleDragStart}
                    onDragEnd={handleDragEnd}
                    onRename={handleRename}
                    onTogglePin={handleTogglePin}
                    onMove={setMoving}
                    onDelete={setDeleting}
                  />
                ))}
                {matchedSideThreads.length > 0 && (
                  <>
                    <div className={s.chatGroupHead} style={{ marginTop: searchRows.length > 0 ? 8 : 0 }}>
                      <span>临时提问</span>
                    </div>
                    {matchedSideThreads.map(thread => (
                      <SideThreadRow
                        key={`st-${thread.id}`}
                        thread={thread}
                        isActive={companionOpen && companionMode === 'side' && activeSideThreadId === thread.id}
                        onOpen={openSideThreadItem}
                        onDelete={setDeletingSideThread}
                      />
                    ))}
                  </>
                )}
              </>
            )}
            {searchQuery.hasNextPage && (
              <button
                type="button"
                className={s.chatLoadMore}
                disabled={searchQuery.isFetchingNextPage}
                onClick={() => void searchQuery.fetchNextPage()}
              >
                {searchQuery.isFetchingNextPage ? '加载中…' : '加载更多对话'}
              </button>
            )}
          </div>
        </div>
      ) : (
        <>
          {/* Section 1: Pinned conversations (shown only when there are pinned chats; click row to collapse/expand) */}
          {pinnedRows.length > 0 && (
            <div className={s.chatBlock} aria-label="置顶对话">
              <div className={s.chatGroupHeadRow}>
                <button
                  type="button"
                  className={s.chatGroupToggle}
                  aria-expanded={pinnedOpen}
                  onClick={togglePinnedOpen}
                >
                  <span>置顶</span>
                  <ChevronDown
                    className={s.chatGroupChevron}
                    data-open={pinnedOpen || undefined}
                    aria-hidden="true"
                  />
                </button>
              </div>
              <div
                className={s.chatTreeCollapse}
                data-open={pinnedOpen ? 'true' : 'false'}
                aria-hidden={!pinnedOpen || undefined}
                ref={node => {
                  if (node) (node as HTMLElement & { inert: boolean }).inert = !pinnedOpen
                }}
                onTransitionEnd={() => onLayoutChange?.()}
              >
                <div className={s.chatTreeCollapseInner}>
                  <div className={s.chatPinnedList}>
                    {pinnedRows.map(c => (
                      <ConversationRow
                        key={c.id}
                        conversation={c}
                        variant="pinned"
                        isActive={pathname === getConversationPath(c.id)}
                        isDragging={dragging?.id === c.id}
                        parentProject={c.project_id !== null ? projectById.get(c.project_id) ?? null : null}
                        onOpen={openConversation}
                        onDragStart={handleDragStart}
                        onDragEnd={handleDragEnd}
                        onRename={handleRename}
                        onTogglePin={handleTogglePin}
                        onMove={setMoving}
                        onDelete={setDeleting}
                      />
                    ))}
                  </div>
                </div>
              </div>
            </div>
          )}

          {/* Section 2: Projects (click row to collapse/expand the whole section; click folder to expand project chats) */}
          <div className={`${s.chatBlock} ${pinnedRows.length > 0 ? s.chatBlockDivider : ''}`} aria-label="项目">
            <div className={s.chatGroupHeadRow}>
              <button
                type="button"
                className={s.chatGroupToggle}
                data-has-action="true"
                aria-expanded={projectsOpen}
                onClick={toggleProjectsOpen}
              >
                <span>项目</span>
                <ChevronDown
                  className={s.chatGroupChevron}
                  data-open={projectsOpen || undefined}
                  aria-hidden="true"
                />
              </button>
              <button
                type="button"
                className={s.chatGroupActionBtn}
                aria-label="新建项目"
                title="新建项目"
                onClick={() => openProjectModal()}
              >
                <FolderPlus />
              </button>
            </div>

            <div
              className={s.chatTreeCollapse}
              data-open={projectsOpen ? 'true' : 'false'}
              aria-hidden={!projectsOpen || undefined}
              ref={node => {
                if (node) (node as HTMLElement & { inert: boolean }).inert = !projectsOpen
              }}
              onTransitionEnd={() => onLayoutChange?.()}
            >
              <div className={s.chatTreeCollapseInner}>
                <div className={s.chatProjects}>
                  {activeProjects.length === 0 ? (
                    <button
                      type="button"
                      className={s.chatProjectEmptyBtn}
                      onClick={() => openProjectModal()}
                    >
                      <Plus size={13} aria-hidden="true" />
                      <span>新建项目，按主题归类对话与资料</span>
                    </button>
                  ) : (
                    activeProjects.map(project => (
                      <ProjectFolderItem
                        key={project.id}
                        project={project}
                        ready={ready}
                        isExpanded={expandedSet.has(project.id)}
                        isDropTarget={dropTarget === project.id}
                        previewRows={previewByProject.get(project.id) ?? []}
                        pathname={pathname}
                        draggingId={dragging?.id ?? null}
                        dropProps={dropProps(project.id)}
                        onToggleExpand={toggleProject}
                        onOpenWorkspace={openProjectWorkspace}
                        onEditProject={openProjectModal}
                        onDeleteProject={setDeletingProject}
                        onOpenConversation={openConversation}
                        onDragStart={handleDragStart}
                        onDragEnd={handleDragEnd}
                        onRename={handleRename}
                        onTogglePin={handleTogglePin}
                        onMove={setMoving}
                        onDelete={setDeleting}
                        onLayoutChange={onLayoutChange}
                      />
                    ))
                  )}
                </div>
              </div>
            </div>
          </div>

          {/* Section 3: Temporary side-thread clarifications (sibling to Projects & Recent) */}
          <div className={`${s.chatBlock} ${s.chatBlockDivider}`} aria-label="临时提问" data-side-thread-nav="true">
            <div className={s.chatGroupHeadRow}>
              <button
                type="button"
                className={s.chatGroupToggle}
                data-has-action="true"
                aria-expanded={sideThreadsOpen}
                onClick={toggleSideThreadsOpen}
              >
                <span>临时提问</span>
                {sideThreads.length > 0 && (
                  <small className={s.chatGroupCount}>{sideThreads.length}</small>
                )}
                <ChevronDown
                  className={s.chatGroupChevron}
                  data-open={sideThreadsOpen || undefined}
                  aria-hidden="true"
                />
              </button>
              <button
                type="button"
                className={s.chatGroupActionBtn}
                aria-label="打开临时提问小窗"
                title="打开临时提问小窗"
                onClick={openNewSideThread}
              >
                <Plus />
              </button>
            </div>

            <div
              className={s.chatTreeCollapse}
              data-open={sideThreadsOpen ? 'true' : 'false'}
              aria-hidden={!sideThreadsOpen || undefined}
              ref={node => {
                if (node) (node as HTMLElement & { inert: boolean }).inert = !sideThreadsOpen
              }}
              onTransitionEnd={() => onLayoutChange?.()}
            >
              <div className={s.chatTreeCollapseInner}>
                <div className={s.chatSideList}>
                  {sideThreadsQuery.isPending && ready ? (
                    <div className={s.chatSkeletons} aria-busy="true" aria-label="正在加载临时提问…">
                      <Skeleton width="76%" height={20} radius={6} />
                      <Skeleton width="62%" height={20} radius={6} />
                    </div>
                  ) : sideThreadsQuery.isError ? (
                    <button type="button" className={s.chatTreeMoreBtn} onClick={() => void sideThreadsQuery.refetch()}>
                      加载失败，点击重试
                    </button>
                  ) : sideThreads.length === 0 ? (
                    <p className={s.chatEmpty}>暂无临时提问</p>
                  ) : (
                    <>
                      {visibleSideThreads.map(thread => (
                        <SideThreadRow
                          key={thread.id}
                          thread={thread}
                          isActive={companionOpen && companionMode === 'side' && activeSideThreadId === thread.id}
                          onOpen={openSideThreadItem}
                          onDelete={setDeletingSideThread}
                        />
                      ))}
                      {hiddenSideThreadCount > 0 && (
                        <button
                          type="button"
                          className={s.chatTreeMoreBtn}
                          onClick={() => setShowAllSideThreads(true)}
                        >
                          {trf('展开其余 {0} 条临时提问', [hiddenSideThreadCount])}
                        </button>
                      )}
                      {showAllSideThreads && sideThreads.length > SIDE_THREAD_PREVIEW_LIMIT && (
                        <button
                          type="button"
                          className={s.chatTreeMoreBtn}
                          onClick={() => setShowAllSideThreads(false)}
                        >
                          收起部分临时提问
                        </button>
                      )}
                    </>
                  )}
                </div>
              </div>
            </div>
          </div>

          {/* Section 4: Recent conversations (includes project chats; 8 by default, +8 on wheel scroll; click row to collapse/expand) */}
          <div
            className={`${s.chatBlock} ${s.chatBlockDivider} ${s.chatRecentBlock}`}
            aria-label="最近对话"
            data-drop-ready={draggingFromProject || undefined}
            data-drop={dropTarget === 'recent' || undefined}
            {...dropProps('recent')}
          >
            <div className={s.chatGroupHeadRow}>
              <button
                type="button"
                className={s.chatGroupToggle}
                aria-expanded={recentOpen}
                title="可将对话拖动到上方项目中归类"
                onClick={toggleRecentOpen}
              >
                <span>最近对话</span>
                {draggingFromProject && (
                  <span className={s.chatDropHint}>
                    {dropTarget === 'recent' ? '松开移出项目' : '拖到此处移出项目'}
                  </span>
                )}
                <ChevronDown
                  className={s.chatGroupChevron}
                  data-open={recentOpen || undefined}
                  aria-hidden="true"
                />
              </button>
            </div>

            <div
              className={s.chatTreeCollapse}
              data-open={recentOpen ? 'true' : 'false'}
              aria-hidden={!recentOpen || undefined}
              ref={node => {
                if (node) (node as HTMLElement & { inert: boolean }).inert = !recentOpen
              }}
              onTransitionEnd={() => onLayoutChange?.()}
            >
              <div className={s.chatTreeCollapseInner}>
                <div
                  ref={historyRef}
                  className={s.chatHistory}
                  data-scroll-top={historyEdge.top || undefined}
                  data-scroll-bottom={historyEdge.bottom || undefined}
                  onScroll={handleHistoryScroll}
                  onWheel={handleHistoryWheel}
                >
                  {recentQuery.isPending && ready ? (
                    <div className={s.chatSkeletons} aria-busy="true" aria-label="正在加载…">
                      <Skeleton width="86%" height={22} radius={7} />
                      <Skeleton width="70%" height={22} radius={7} />
                      <Skeleton width="78%" height={22} radius={7} />
                    </div>
                  ) : recentQuery.isError ? (
                    <button type="button" className={s.chatLoadMore} onClick={() => void recentQuery.refetch()}>
                      加载失败，点击重试
                    </button>
                  ) : visibleRecentRows.length === 0 ? (
                    <p className={s.chatEmpty}>暂无对话</p>
                  ) : (
                    visibleRecentRows.map(c => (
                      <ConversationRow
                        key={c.id}
                        conversation={c}
                        variant="recent"
                        isActive={pathname === getConversationPath(c.id)}
                        isDragging={dragging?.id === c.id}
                        parentProject={c.project_id !== null ? projectById.get(c.project_id) ?? null : null}
                        onOpen={openConversation}
                        onDragStart={handleDragStart}
                        onDragEnd={handleDragEnd}
                        onRename={handleRename}
                        onTogglePin={handleTogglePin}
                        onMove={setMoving}
                        onDelete={setDeleting}
                      />
                    ))
                  )}
                  {hasMoreRecent && (
                    <button
                      type="button"
                      className={s.chatLoadMore}
                      disabled={recentQuery.isFetchingNextPage}
                      onClick={loadMoreRecent}
                    >
                      {recentQuery.isFetchingNextPage ? '加载中…' : '下滑加载更多'}
                    </button>
                  )}
                </div>
              </div>
            </div>
          </div>
        </>
      )}

      <Dialog
        open={!!renaming}
        onOpenChange={open => !open && setRenaming(null)}
        title={tr('重命名对话')}
        footer={
          <>
            <Button variant="secondary" onClick={() => setRenaming(null)}>
              {tr('取消')}
            </Button>
            <Button disabled={!renaming?.title.trim() || saving} onClick={() => void saveTitle()}>
              {tr('保存')}
            </Button>
          </>
        }
      >
        <Input
          autoFocus
          maxLength={200}
          aria-label="新的对话标题"
          value={renaming?.title ?? ''}
          onChange={event => setRenaming(prev => (prev ? { ...prev, title: event.target.value } : null))}
          onKeyDown={event => {
            if (event.key === 'Enter') void saveTitle()
          }}
        />
      </Dialog>

      <Dialog
        open={!!moving}
        onOpenChange={open => !open && setMoving(null)}
        title={tr('移动到项目')}
        description={moving?.title || tr('为此对话选择项目')}
      >
        <div className={s.chatMoveOptions}>
          <button
            type="button"
            disabled={moving?.project_id === null}
            onClick={async () => {
              if (moving && (await modify(moving, { project_id: null }, tr('已移出项目')))) setMoving(null)
            }}
          >
            未分类（移出项目）
          </button>
          {activeProjects.map(project => (
            <button
              key={project.id}
              type="button"
              disabled={moving?.project_id === project.id}
              onClick={async () => {
                if (moving && (await modify(moving, { project_id: project.id }, tr('已移动到项目')))) {
                  expandProject(project.id)
                  setMoving(null)
                }
              }}
            >
              <Folder style={{ color: project.color }} /> {project.name}{' '}
              {moving?.project_id === project.id ? '（当前）' : ''}
            </button>
          ))}
          {activeProjects.length === 0 && (
            <p className={s.chatEmpty}>还没有项目，请先点击侧边栏「新建项目」。</p>
          )}
        </div>
      </Dialog>

      <ProjectDialog
        open={projectDialogOpen}
        project={editingProject}
        onOpenChange={open => {
          setProjectDialogOpen(open)
          if (!open) setEditingProject(null)
        }}
        onSaved={(saved, isNew) => {
          if (isNew) {
            expandProject(saved.id)
            onGo('/?project_id=' + saved.id)
          }
        }}
      />

      <Confirm
        open={!!deleting}
        onOpenChange={v => !v && setDeleting(null)}
        tone="danger"
        title={tr('永久删除这段对话？')}
        description={trf('「{0}」的消息将永久删除，无法通过归档恢复。', [deleting?.title || tr('未命名对话')])}
        confirmLabel={tr('永久删除')}
        cancelLabel={tr('取消')}
        onConfirm={async () => {
          if (!deleting) return
          try {
            await deleteConversation(deleting.id)
            await invalidate()
            if (pathname === getConversationPath(deleting.id)) onGo('/')
            toast.success('对话已删除')
            setDeleting(null)
          } catch (error) {
            toast.error(message(error))
            throw error
          }
        }}
      />

      <Confirm
        open={!!deletingSideThread}
        onOpenChange={v => !v && setDeletingSideThread(null)}
        tone="danger"
        title={tr('删除这条临时提问记录？')}
        description={trf('「{0}」的小窗问答与摘要将被永久删除。', [deletingSideThread?.term || tr('临时提问')])}
        confirmLabel={tr('删除记录')}
        cancelLabel={tr('取消')}
        onConfirm={async () => {
          if (!deletingSideThread) return
          try {
            const removedId = deletingSideThread.id
            await deleteSideThread(removedId)
            qc.setQueryData<SideThreadItem[]>(['side-threads', 'all'], prev =>
              (prev ?? []).filter(item => item.id !== removedId),
            )
            await qc.invalidateQueries({ queryKey: ['side-threads'] })
            if (useCompanion.getState().sideThreadId === removedId) {
              useCompanion.getState().setSideThreadId(null)
            }
            toast.success('临时提问记录已删除')
            setDeletingSideThread(null)
          } catch (error) {
            toast.error(message(error))
            throw error
          }
        }}
      />

      <Confirm
        open={!!deletingProject}
        onOpenChange={v => !v && setDeletingProject(null)}
        tone="danger"
        title={tr('删除这个项目？')}
        description={trf('仅删除「{0}」这个分类。所有聊天记录会保留，自动归入最近对话。', [deletingProject?.name || tr('未命名项目')])}
        confirmLabel={tr('删除项目')}
        cancelLabel={tr('取消')}
        onConfirm={async () => {
          if (!deletingProject) return
          try {
            const removedId = deletingProject.id
            await deleteProject(removedId)
            setExpandedProjectIds(prev => {
              const next = prev.filter(id => id !== removedId)
              writeExpandedProjects(next)
              return next
            })
            await invalidate()
            toast.success('项目已删除，聊天记录已保留')
            setDeletingProject(null)
          } catch (error) {
            toast.error(message(error))
            throw error
          }
        }}
      />
    </div>
  )
}
