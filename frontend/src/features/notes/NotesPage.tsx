import { Suspense, lazy, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { FilePlus2, FolderPlus, FolderSync, Import, Search, X } from 'lucide-react'
import { Button, Chip, Empty, IconButton, Input, Menu, Skeleton, toast } from '../../ui'
import { useAuthStore } from '../../stores/authStore'
import { FOLDER_SEP, buildNoteTree, normalizeFolderPath, type MaterialTreeNode } from '../materials/folderDrop'
import { NoteTreeSection } from '../materials/NoteTreeSection'
import { NoteTreeDialogs } from '../materials/NoteTreeDialogs'
import type { OfflineNoteItem } from '../../hooks/useOfflineNotes'
import { getNote, renameNoteFolder } from '../../services/noteApi'
import { adoptServerNote } from '../../sync/adoptServerNote'
import { syncEngine } from '../../sync/SyncEngine'
import { useReadingPrefs } from '../../ui/useReadingPrefs'
import { ReadingPrefsPopover } from '../../ui/ReadingPrefsPopover'
import { CompactOutlinePopover, DocumentOutlineRail, useOutlineScrollSpy } from '../../ui/DocumentOutline'
import { formatCount, headingId, outlineOf, readingMinutes, textLength } from '../materials/materialModel'
import { uploadImage } from '../../services/imageApi'
import type { MarkdownLiveEditorHandle, MarkdownLiveEditorImageResult } from '../../ui/MarkdownLiveEditor'
import { usePageChrome } from '../../app/shell/shellStore'
import { useNotesEditor, type FolderKey } from './useNotesEditor'
import { ImportDialog, NoteContextPanel, VaultDialog } from './NotePanels'
import { getObsidianCapabilities } from '../../services/obsidianImportApi'
import { formatMonthDay, localDay, parseServerTime } from '../../lib/dates'
import s from './notes.module.css'

const MarkdownLiveEditor = lazy(() => import('../../ui/MarkdownLiveEditor').then(m => ({ default: m.MarkdownLiveEditor })))

function when(iso: string | null | undefined) {
  if (!iso) return ''
  const d = parseServerTime(iso)
  if (!d) return ''
  const today = new Date()
  const sameDay = d.toDateString() === today.toDateString()
  return sameDay
    ? `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
    : formatMonthDay(localDay(d))
}

export function NotesPage() {
  const ed = useNotesEditor()
  const userId = useAuthStore(st => st.user?.id ?? null)
  const [params, setParams] = useSearchParams()
  const [tagDraft, setTagDraft] = useState('')
  const [importOpen, setImportOpen] = useState(false)
  const [vaultOpen, setVaultOpen] = useState(false)
  const [vaultSupported, setVaultSupported] = useState(false)
  const [vaultSchedules, setVaultSchedules] = useState(false)
  const noteCustomFolderKey = `maieutor:note-custom-folders:${userId ?? 'guest'}`
  const [customFolders, setCustomFolders] = useState<string[]>(() => {
    try {
      const raw = window.localStorage.getItem(noteCustomFolderKey)
      const parsed = raw ? JSON.parse(raw) : []
      return Array.isArray(parsed) ? parsed.map(x => normalizeFolderPath(String(x))).filter(Boolean) : []
    } catch {
      return []
    }
  })
  const [expandedFolders, setExpandedFolders] = useState<Set<string>>(() => new Set())
  const [filterCollapsedFolders, setFilterCollapsedFolders] = useState<Set<string>>(() => new Set())
  const [newFolderOpen, setNewFolderOpen] = useState(false)
  const [newFolderParent, setNewFolderParent] = useState('')
  const [newFolderName, setNewFolderName] = useState('')
  const [renamingFolder, setRenamingFolder] = useState<string | null>(null)
  const [renameFolderName, setRenameFolderName] = useState('')
  const [movingFolder, setMovingFolder] = useState<string | null>(null)
  const [deletingFolder, setDeletingFolder] = useState<MaterialTreeNode<OfflineNoteItem> | null>(null)
  const [renamingNote, setRenamingNote] = useState<OfflineNoteItem | null>(null)
  const [renameNoteTitle, setRenameNoteTitle] = useState('')
  const [movingNote, setMovingNote] = useState<OfflineNoteItem | null>(null)
  const [deletingTreeNote, setDeletingTreeNote] = useState<OfflineNoteItem | null>(null)
  const noteTreeMeta = useMemo(() => buildNoteTree(ed.notes, customFolders), [ed.notes, customFolders])
  const isFiltering = ed.folder !== 'all' || ed.query.trim().length > 0
  const filteredTreeMeta = useMemo(
    () => (isFiltering ? buildNoteTree(ed.visible, []) : noteTreeMeta),
    [isFiltering, ed.visible, noteTreeMeta],
  )

  useEffect(() => {
    setFilterCollapsedFolders(new Set())
  }, [ed.folder, ed.query])

  const effectiveExpandedFolders = useMemo(() => {
    if (!isFiltering) return expandedFolders
    const next = new Set(filteredTreeMeta.allFolders)
    for (const p of filterCollapsedFolders) next.delete(p)
    return next
  }, [isFiltering, expandedFolders, filteredTreeMeta.allFolders, filterCollapsedFolders])

  const saveCustomFolders = (next: string[]) => {
    const unique = Array.from(new Set(next.map(normalizeFolderPath).filter(Boolean)))
    setCustomFolders(unique)
    try {
      window.localStorage.setItem(noteCustomFolderKey, JSON.stringify(unique))
    } catch {
      // Ignore storage errors.
    }
  }

  const toggleFolder = (path: string) => {
    if (isFiltering) {
      setFilterCollapsedFolders(prev => {
        const next = new Set(prev)
        if (next.has(path)) next.delete(path)
        else next.add(path)
        return next
      })
      return
    }
    setExpandedFolders(prev => {
      const next = new Set(prev)
      if (next.has(path)) next.delete(path)
      else next.add(path)
      return next
    })
  }

  const expandFolderAncestors = useCallback((path: string) => {
    const segs = normalizeFolderPath(path).split(FOLDER_SEP).filter(Boolean)
    if (segs.length === 0) return
    setExpandedFolders(prev => {
      const next = new Set(prev)
      for (let i = 1; i <= segs.length; i++) next.add(segs.slice(0, i).join(FOLDER_SEP))
      return next
    })
  }, [])

  const createFolder = () => {
    const cleanInput = normalizeFolderPath(newFolderName)
    if (!cleanInput) return
    const fullPath = normalizeFolderPath(newFolderParent ? `${newFolderParent}/${cleanInput}` : cleanInput)
    if (!fullPath) return
    saveCustomFolders([...customFolders, fullPath])
    expandFolderAncestors(fullPath)
    setNewFolderParent('')
    setNewFolderName('')
    setNewFolderOpen(false)
    toast.success(`已新建笔记文件夹「${fullPath}」`)
  }

  const submitRenameFolder = async () => {
    if (!renamingFolder) return
    const nextLeaf = normalizeFolderPath(renameFolderName)
    if (!nextLeaf) return
    const parentSegs = renamingFolder.split(FOLDER_SEP).slice(0, -1)
    const nextPath = normalizeFolderPath([...parentSegs, nextLeaf].join(FOLDER_SEP))
    if (!nextPath || nextPath === renamingFolder) {
      setRenamingFolder(null)
      return
    }
    const prefix = `${renamingFolder}${FOLDER_SEP}`
    const affected = ed.notes.filter(
      n => n.folder_path === renamingFolder || (n.folder_path ?? '').startsWith(prefix),
    )
    for (const n of affected) {
      const cur = n.folder_path ?? ''
      const updatedPath = cur === renamingFolder ? nextPath : `${nextPath}${FOLDER_SEP}${cur.slice(prefix.length)}`
      await ed.updateNote(n._localId, { folder_path: updatedPath })
    }
    void renameNoteFolder(renamingFolder, nextPath)
    saveCustomFolders(
      customFolders.map(fp =>
        fp === renamingFolder ? nextPath : fp.startsWith(prefix) ? `${nextPath}${FOLDER_SEP}${fp.slice(prefix.length)}` : fp,
      ),
    )
    expandFolderAncestors(nextPath)
    setRenamingFolder(null)
    toast.success(`已重命名为「${nextPath}」`)
  }

  const submitMoveFolder = async (targetParent: string) => {
    if (!movingFolder) return
    const leaf = movingFolder.split(FOLDER_SEP).filter(Boolean).pop() ?? movingFolder
    const cleanParent = normalizeFolderPath(targetParent)
    const nextPath = normalizeFolderPath(cleanParent ? `${cleanParent}${FOLDER_SEP}${leaf}` : leaf)
    if (!nextPath || nextPath === movingFolder) {
      setMovingFolder(null)
      return
    }
    const prefix = `${movingFolder}${FOLDER_SEP}`
    const affected = ed.notes.filter(
      n => n.folder_path === movingFolder || (n.folder_path ?? '').startsWith(prefix),
    )
    for (const n of affected) {
      const cur = n.folder_path ?? ''
      const updatedPath = cur === movingFolder ? nextPath : `${nextPath}${FOLDER_SEP}${cur.slice(prefix.length)}`
      await ed.updateNote(n._localId, { folder_path: updatedPath })
    }
    void renameNoteFolder(movingFolder, nextPath)
    saveCustomFolders(
      customFolders.map(fp =>
        fp === movingFolder ? nextPath : fp.startsWith(prefix) ? `${nextPath}${FOLDER_SEP}${fp.slice(prefix.length)}` : fp,
      ),
    )
    expandFolderAncestors(nextPath)
    setMovingFolder(null)
    toast.success(cleanParent ? `已移入「${cleanParent}」` : '已移至笔记根目录')
  }

  const handleDeleteFolder = async (node: MaterialTreeNode<OfflineNoteItem>) => {
    const targetPath = node.path
    const prefix = `${targetPath}${FOLDER_SEP}`
    const affected = ed.notes.filter(
      n => n.folder_path === targetPath || (n.folder_path ?? '').startsWith(prefix),
    )
    for (const n of affected) {
      await ed.deleteNote(n._localId)
    }
    saveCustomFolders(customFolders.filter(fp => fp !== targetPath && !fp.startsWith(prefix)))
    toast.success(`已删除文件夹「${node.name}」`)
  }

  const submitRenameNote = async () => {
    if (!renamingNote) return
    const nextTitle = renameNoteTitle.trim()
    if (!nextTitle) return
    await ed.updateNote(renamingNote._localId, { title: nextTitle })
    setRenamingNote(null)
    toast.success('已重命名笔记')
  }
  useEffect(() => {
    let cancelled = false
    getObsidianCapabilities().then(caps => {
      if (!cancelled) {
        setVaultSupported(caps.vault_sync)
        setVaultSchedules(caps.vault_schedules === true)
      }
    }).catch(() => { if (!cancelled) setVaultSupported(false) })
    return () => { cancelled = true }
  }, [])
  const [listOpen, setListOpen] = useState(false)
  const editorRef = useRef<MarkdownLiveEditorHandle | null>(null)
  const scrollRef = useRef<HTMLDivElement | null>(null)
  const editorHostRef = useRef<HTMLDivElement | null>(null)
  const titleAreaRef = useRef<HTMLTextAreaElement | null>(null)
  const progressBarRef = useRef<HTMLDivElement | null>(null)
  const lastNoteIdRef = useRef<string | null>(null)
  const [barScrolled, setBarScrolled] = useState(false)
  const [barTitleVisible, setBarTitleVisible] = useState(false)
  const { prefs: readingPrefs, update: updateReadingPrefs, styleVars: readingStyleVars } = useReadingPrefs()

  const activeNoteId = ed.active?._localId ?? null
  useEffect(() => {
    if (!activeNoteId || activeNoteId === lastNoteIdRef.current) return
    lastNoteIdRef.current = activeNoteId
    scrollRef.current?.scrollTo?.({ top: 0 })
  }, [activeNoteId])

  const outline = useMemo(() => outlineOf(ed.content), [ed.content])
  const hasOutlineRail = outline.length >= 2
  const { active: activeOutlineIdx, setActive: setActiveOutlineIdx, progressPct } = useOutlineScrollSpy({
    items: hasOutlineRail ? outline : [],
    scrollRoot: scrollRef,
    offsetPx: 96,
  })

  // Assign stable IDs to rendered headings inside the live editor for smooth outline jumps
  useEffect(() => {
    if (outline.length < 2) return
    const frame = window.requestAnimationFrame(() => {
      const host = editorHostRef.current
      if (!host) return
      const hs = host.querySelectorAll<HTMLElement>('.toastui-editor-contents h1, .toastui-editor-contents h2, .toastui-editor-contents h3, .toastui-editor-contents h4')
      hs.forEach((h, i) => {
        h.id = headingId(h.textContent ?? '', i)
      })
    })
    return () => window.cancelAnimationFrame(frame)
  }, [ed.content, outline.length, activeNoteId])

  // Auto-grow multi-line title textarea
  useLayoutEffect(() => {
    const el = titleAreaRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${el.scrollHeight}px`
  }, [ed.title, activeNoteId])

  // Sticky vibrancy bar + reading progress hairline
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
        const next = top > 110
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
  }, [activeNoteId])

  const jumpToOutline = useCallback((entry: { headingIndex: number | null; offset: number }) => {
    const root = scrollRef.current
    if (!root) return
    if (entry.headingIndex !== null) {
      const hs = root.querySelectorAll<HTMLElement>('.toastui-editor-contents h1, .toastui-editor-contents h2, .toastui-editor-contents h3, .toastui-editor-contents h4')
      const target = hs[entry.headingIndex]
      if (target) {
        target.scrollIntoView?.({ block: 'start', behavior: 'smooth' })
        return
      }
    }
    if (ed.content.length > 0 && entry.offset >= 0) {
      const top = (entry.offset / ed.content.length) * root.scrollHeight
      root.scrollTo?.({ top, behavior: 'smooth' })
    }
  }, [ed.content.length])

  const dirty = ed.status === 'dirty' || ed.status === 'error'
  const lastToastedErrorRef = useRef<string | null>(null)

  useEffect(() => {
    if (ed.saveError && ed.saveError !== lastToastedErrorRef.current) {
      lastToastedErrorRef.current = ed.saveError
      toast.error(ed.saveError)
    } else if (!ed.saveError) {
      lastToastedErrorRef.current = null
    }
  }, [ed.saveError])

  // Trigger a background refresh on mount so externally created/synced notes stay up to date.
  useEffect(() => {
    void syncEngine.syncAll()
  }, [])

  // /notes?new=1 from the command palette
  useEffect(() => {
    if (params.get('new') !== '1') return
    const next = new URLSearchParams(params)
    next.delete('new')
    setParams(next, { replace: true })
    void ed.create()
  }, [])

  // /notes?noteId=<serverId|localId> from toast actions or deep links
  const requestedNoteId = params.get('noteId')?.trim() || ''
  const fetchedNoteIdRef = useRef<string | null>(null)
  const { openCreated: openCreatedNote } = ed
  useEffect(() => {
    if (!requestedNoteId) {
      fetchedNoteIdRef.current = null
      return
    }
    const target = ed.notes.find(
      n => n._localId === requestedNoteId || (n._serverId != null && String(n._serverId) === requestedNoteId),
    )
    if (target) {
      fetchedNoteIdRef.current = null
      openCreatedNote(target)
      if (target.folder_path) expandFolderAncestors(target.folder_path)
      setListOpen(false)
      const next = new URLSearchParams(params)
      next.delete('noteId')
      setParams(next, { replace: true })
      return
    }
    if (!ed.loaded || fetchedNoteIdRef.current === requestedNoteId) return
    fetchedNoteIdRef.current = requestedNoteId
    const numericId = Number(requestedNoteId)
    let cancelled = false
    void (async () => {
      if (Number.isSafeInteger(numericId) && numericId > 0) {
        const fetched = await getNote(numericId)
        if (cancelled) return
        if (fetched) {
          const adopted = await adoptServerNote(fetched)
          if (cancelled) return
          if (adopted) return
        }
      }
      await syncEngine.syncAll()
    })()
    return () => {
      cancelled = true
    }
  }, [requestedNoteId, ed.notes, ed.loaded, openCreatedNote, expandFolderAncestors, params, setParams])

  const { active: activeNote, save: saveActiveNote, setContent: setActiveContent } = ed
  const flushSaveNow = useCallback(async (): Promise<boolean> => {
    if (!activeNote) return false
    const saved = await saveActiveNote()
    return Boolean(saved)
  }, [activeNote, saveActiveNote])

  // Ctrl+S / Cmd+S immediately flushes any debounced edit without waiting
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
        e.preventDefault()
        void flushSaveNow()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [flushSaveNow])

  const aside = useMemo(
    () => (
      <NoteContextPanel
        note={activeNote}
        dirty={dirty}
        saveError={ed.saveError}
        onEnsureSaved={flushSaveNow}
        editorRef={editorRef}
        onApply={(how, text) => {
          setActiveContent(prev => (how === 'append' ? `${prev.trimEnd()}\n\n${text.trim()}\n` : text.trim()))
          toast.info(how === 'append' ? '已追加到末尾，将自动保存' : '已替换全文，将自动保存')
        }}
      />
    ),
    [activeNote, dirty, ed.saveError, flushSaveNow, setActiveContent],
  )

  const actions = useMemo(
    () => (
      <Menu
        align="end"
        trigger={
          <IconButton label="导入与同步">
            <Import />
          </IconButton>
        }
        items={[
          { key: 'import', label: '导入 Markdown / Obsidian', icon: <Import />, onSelect: () => setImportOpen(true) },
          ...(vaultSupported || vaultSchedules ? [{ key: 'vault', label: '同步 Obsidian Vault', icon: <FolderSync />, onSelect: () => setVaultOpen(true) }] : []),
        ]}
      />
    ),
    [vaultSupported, vaultSchedules],
  )

  usePageChrome({
    title: '笔记',
    bare: true,
    aside,
    asideLabel: '笔记助手',
    actions,
  })

  const folders: Array<{ key: FolderKey; label: string; count: number }> = [
    { key: 'all', label: '全部笔记', count: ed.notes.length },
    { key: 'untagged', label: '未分类', count: ed.notes.filter(n => (n.tags || []).length === 0).length },
    { key: 'pending', label: '待同步', count: ed.notes.filter(n => n._syncStatus !== 'synced').length },
    ...ed.tagStats.slice(0, 12).map(t => ({ key: `tag:${t.tag}` as FolderKey, label: t.tag, count: t.count })),
  ]

  const uploadForEditor = async (file: File): Promise<MarkdownLiveEditorImageResult | null> => {
    const r = await uploadImage(file)
    if (!r) return null
    return { url: r.url, markdown: r.markdown, alt: r.original_name || r.filename }
  }

  const addTag = () => {
    const t = tagDraft.trim().replace(/^#/, '')
    if (t && !ed.tags.includes(t)) ed.setTags([...ed.tags, t].slice(0, 12))
    setTagDraft('')
  }

  const statusText =
    ed.status === 'error'
      ? '自动保存失败，点击重试'
      : ed.saving || ed.status === 'dirty'
        ? '正在保存…'
        : ed.active && ed.active._syncStatus !== 'synced'
          ? '等待同步'
          : '已同步'
  const statusState =
    ed.status === 'error'
      ? 'error'
      : ed.saving || ed.status === 'dirty'
        ? 'saving'
        : ed.active && ed.active._syncStatus !== 'synced'
          ? 'pending'
          : 'clean'

  return (
    <div className={s.root} data-list={listOpen ? 'open' : undefined}>
      <nav className={s.list} aria-label="笔记列表">
        <div className={s.listHead}>
          <div className={s.listTools}>
            <Input size="sm" prefix={<Search />} placeholder="搜索标题或正文" value={ed.query} onChange={e => ed.setQuery(e.target.value)} aria-label="搜索笔记" wrapperClassName="" />
            <IconButton
              label="新建文件夹"
              onClick={() => {
                setNewFolderParent('')
                setNewFolderName('')
                setNewFolderOpen(true)
              }}
            >
              <FolderPlus />
            </IconButton>
            <IconButton label="新建笔记" onClick={() => void ed.create().then(() => setListOpen(false))}>
              <FilePlus2 />
            </IconButton>
          </div>
          <div className={s.folders} aria-label="分类">
            {folders.map(f => (
              <Chip key={f.key} selected={ed.folder === f.key} onClick={() => ed.setFolder(f.key)}>
                {f.label} {f.count}
              </Chip>
            ))}
          </div>
        </div>
        <div className={s.listScroll}>
          {ed.visible.length === 0 && (isFiltering || customFolders.length === 0) ? (
            <Empty
              title={ed.query.trim() ? '没有找到' : isFiltering ? '该分类下暂无笔记' : '还没有笔记'}
              body={
                ed.query.trim()
                  ? '换个关键词试试。'
                  : isFiltering
                    ? '切换其他分类，或新建一条笔记。'
                    : '记下今天讲不顺的地方，教练回答时会引用它们。'
              }
              actions={
                !ed.query.trim() && (
                  <Button size="sm" variant="secondary" icon={<FilePlus2 />} onClick={() => void ed.create()}>
                    新建笔记
                  </Button>
                )
              }
            />
          ) : (
            <NoteTreeSection
              notes={ed.visible}
              customFolders={isFiltering ? [] : customFolders}
              expandedFolders={effectiveExpandedFolders}
              selectedLocalId={ed.active?._localId ?? null}
              onToggleFolder={toggleFolder}
              onSelectNote={n => {
                ed.open(n)
                setListOpen(false)
              }}
              onCreateNoteInFolder={fp => {
                void ed.create(fp).then(() => {
                  if (fp) expandFolderAncestors(fp)
                  setListOpen(false)
                })
              }}
              onCreateSubfolder={parentPath => {
                setNewFolderParent(parentPath)
                setNewFolderName('')
                setNewFolderOpen(true)
              }}
              onRenameFolder={folderPath => {
                const leaf = folderPath.split(FOLDER_SEP).filter(Boolean).pop() ?? folderPath
                setRenamingFolder(folderPath)
                setRenameFolderName(leaf)
              }}
              onMoveFolder={folderPath => setMovingFolder(folderPath)}
              onDeleteFolder={node => setDeletingFolder(node)}
              onMoveNoteToFolder={(n, fp) => {
                void ed.updateNote(n._localId, { folder_path: fp || null }).then(() => {
                  if (fp) expandFolderAncestors(fp)
                  toast.success(fp ? `已移入「${fp}」` : '已移至笔记根目录')
                })
              }}
              onRenameNote={n => {
                setRenamingNote(n)
                setRenameNoteTitle(n.title || '')
              }}
              onRequestMoveNote={n => setMovingNote(n)}
              onDeleteNote={n => setDeletingTreeNote(n)}
            />
          )}
        </div>
      </nav>

      <section className={s.editor} aria-label="笔记编辑">
        {ed.active ? (
          <div className={s.pageScroll} ref={scrollRef}>
            <div
              className={s.editorBar}
              data-scrolled={barScrolled || undefined}
              data-title-visible={barTitleVisible || undefined}
            >
              <Button size="sm" variant="ghost" className="mx-show-compact" onClick={() => setListOpen(true)}>
                全部笔记
              </Button>
              {ed.status === 'error' ? (
                <button
                  type="button"
                  className={s.statusBtn}
                  data-state="error"
                  role="status"
                  title={ed.saveError || '自动保存失败，点击重试'}
                  onClick={() => void flushSaveNow()}
                >
                  <i aria-hidden />
                  {statusText}
                </button>
              ) : (
                <span className={s.status} data-state={statusState} role="status">
                  <i aria-hidden />
                  {statusText}
                </span>
              )}
              <span className={s.barTitle} title={ed.title || '未命名笔记'}>
                {ed.title || '未命名笔记'}
              </span>
              <span className={s.barSpacer} />
              {hasOutlineRail && (
                <CompactOutlinePopover
                  items={outline}
                  active={activeOutlineIdx}
                  progressPct={progressPct}
                  className={s.compactOutlineTrigger}
                  onSelect={(entry, idx) => {
                    setActiveOutlineIdx(idx)
                    jumpToOutline(entry)
                  }}
                />
              )}
              <ReadingPrefsPopover
                prefs={readingPrefs}
                onChange={updateReadingPrefs}
              />
              <div className={s.progressTrack} aria-hidden>
                <div ref={progressBarRef} className={s.progressFill} />
              </div>
            </div>

            <div
              className={s.noteBody}
              style={readingStyleVars}
              data-no-outline={!hasOutlineRail || undefined}
            >
              <article className={s.page}>
                <header className={s.noteHead}>
                  <div className={s.noteKicker}>
                    <span>{when(ed.active.updated_at) || '刚刚'}</span>
                    {ed.content.trim() && (
                      <span>
                        约 {formatCount(textLength(ed.content))} 字 · 读完约 {readingMinutes(ed.content)} 分钟
                      </span>
                    )}
                  </div>
                  <textarea
                    ref={titleAreaRef}
                    rows={1}
                    className={s.titleInput}
                    value={ed.title}
                    onChange={e => ed.setTitle(e.target.value)}
                    onKeyDown={e => {
                      if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
                        e.preventDefault()
                        editorRef.current?.focus()
                      }
                    }}
                    placeholder="标题"
                    aria-label="笔记标题"
                  />
                  <div className={s.tagsRow}>
                    {ed.tags.map(t => (
                      <span key={t} className={s.tag}>
                        #{t}
                        <button type="button" aria-label={`移除标签 ${t}`} onClick={() => ed.setTags(ed.tags.filter(x => x !== t))}>
                          <X />
                        </button>
                      </span>
                    ))}
                    <input
                      className={s.tagInput}
                      value={tagDraft}
                      onChange={e => setTagDraft(e.target.value)}
                      onKeyDown={e => {
                        if ((e.key === 'Enter' || e.key === ',' || e.key === '，') && !e.nativeEvent.isComposing) {
                          e.preventDefault()
                          addTag()
                        }
                        if (e.key === 'Backspace' && !tagDraft && ed.tags.length) ed.setTags(ed.tags.slice(0, -1))
                      }}
                      onBlur={addTag}
                      placeholder={ed.tags.length ? '+ 标签' : '添加标签，回车确认'}
                      aria-label="添加标签"
                    />
                  </div>
                </header>
                <div ref={editorHostRef} className={`${s.md} mx-md`}>
                  <Suspense fallback={<Skeleton height={320} radius={10} />}>
                    <MarkdownLiveEditor
                      key={ed.active._localId}
                      ref={editorRef}
                      value={ed.content}
                      onChange={ed.setContent}
                      onUploadImage={uploadForEditor}
                      height="auto"
                      placeholder="从一个问题开始写：我今天真正理解了什么？"
                    />
                  </Suspense>
                </div>
              </article>

              {hasOutlineRail && (
                <DocumentOutlineRail
                  items={outline}
                  active={activeOutlineIdx}
                  progressPct={progressPct}
                  className={s.noteOutlineRail}
                  onSelect={(entry, idx) => {
                    setActiveOutlineIdx(idx)
                    jumpToOutline(entry)
                  }}
                />
              )}
            </div>
          </div>
        ) : (
          <Empty
            title="选择或新建一篇笔记"
            body="笔记会同步到本地数据库，离线时也能写。教练回答问题时会引用你的笔记。"
            actions={
              <Button variant="primary" icon={<FilePlus2 />} onClick={() => void ed.create()}>
                新建笔记
              </Button>
            }
          />
        )}
      </section>

      <NoteTreeDialogs
        allFolders={noteTreeMeta.allFolders}
        newFolderOpen={newFolderOpen}
        newFolderParent={newFolderParent}
        newFolderName={newFolderName}
        onNewFolderNameChange={setNewFolderName}
        onCloseNewFolder={() => {
          setNewFolderOpen(false)
          setNewFolderParent('')
          setNewFolderName('')
        }}
        onSubmitNewFolder={createFolder}
        renamingNote={renamingNote}
        renameNoteTitle={renameNoteTitle}
        onRenameNoteTitleChange={setRenameNoteTitle}
        onCloseRenameNote={() => setRenamingNote(null)}
        onSubmitRenameNote={submitRenameNote}
        movingNote={movingNote}
        onCloseMoveNote={() => setMovingNote(null)}
        onMoveNoteToFolder={async (n, fp) => {
          await ed.updateNote(n._localId, { folder_path: fp || null })
          if (fp) expandFolderAncestors(fp)
          toast.success(fp ? `已移入「${fp}」` : '已移至笔记根目录')
        }}
        onAddCustomFolder={fp => saveCustomFolders([...customFolders, fp])}
        deletingNote={deletingTreeNote}
        onCloseDeleteNote={() => setDeletingTreeNote(null)}
        onConfirmDeleteNote={async n => {
          if (ed.active?._localId === n._localId) {
            await ed.remove()
          } else {
            await ed.deleteNote(n._localId)
          }
          toast.success('已删除笔记')
        }}
        renamingFolder={renamingFolder}
        renameFolderName={renameFolderName}
        onRenameFolderNameChange={setRenameFolderName}
        onCloseRenameFolder={() => setRenamingFolder(null)}
        onSubmitRenameFolder={submitRenameFolder}
        movingFolder={movingFolder}
        onCloseMoveFolder={() => setMovingFolder(null)}
        onSubmitMoveFolder={submitMoveFolder}
        deletingFolder={deletingFolder}
        onCloseDeleteFolder={() => setDeletingFolder(null)}
        onConfirmDeleteFolder={handleDeleteFolder}
      />

      <ImportDialog
        open={importOpen}
        onOpenChange={setImportOpen}
        onImported={async (items, warnings) => {
          let last = null
          for (const it of items) last = await ed.createNote({ title: it.title, content: it.content, note_type: 'general', tags: [] })
          if (last) ed.openCreated(last)
          toast.success(`已导入 ${items.length} 篇笔记`, warnings ? { description: `有 ${warnings} 个提醒，比如找不到的图片附件。` } : undefined)
        }}
      />
      {(vaultSupported || vaultSchedules) && <VaultDialog open={vaultOpen} onOpenChange={setVaultOpen}
        manualSupported={vaultSupported} schedulesSupported={vaultSchedules} />}
    </div>
  )
}
