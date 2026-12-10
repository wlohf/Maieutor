import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useOfflineNotes, type OfflineNoteItem } from '../../hooks/useOfflineNotes'

/*
 * Notes editor state: selection, local draft autosave (per note, in
 * localStorage) and the explicit save that writes through the offline sync
 * queue. Mirrors the legacy behaviour contract.
 */

export type FolderKey = 'all' | 'untagged' | 'pending' | `tag:${string}`
export type DraftStatus = 'clean' | 'dirty' | 'saved' | 'restored'

const DRAFT_PREFIX = 'mnemox_note_draft:'
const draftKey = (id: string) => `${DRAFT_PREFIX}${id}`

interface Draft {
  title: string
  content: string
  tags: string[]
  savedAt?: string
}

function readDraft(id: string): Draft | null {
  try {
    const raw = localStorage.getItem(draftKey(id))
    if (!raw) return null
    const d = JSON.parse(raw) as Partial<Draft> & { tagsText?: string }
    return {
      title: d.title ?? '',
      content: d.content ?? '',
      tags: Array.isArray(d.tags) ? d.tags : (d.tagsText ?? '').split(',').map(t => t.trim()).filter(Boolean),
      savedAt: d.savedAt,
    }
  } catch {
    localStorage.removeItem(draftKey(id))
    return null
  }
}

export function excerpt(content: string): string {
  const line = content
    .split('\n')
    .map(l => l.trim())
    .find(l => l && !l.startsWith('#'))
  return line?.replace(/^[-*]\s+/, '').replace(/\[( |x)\]\s*/i, '') || '空白笔记'
}

export function useNotesEditor() {
  const { notes, createNote, updateNote, deleteNote } = useOfflineNotes()
  const [query, setQueryState] = useState('')
  const [folder, setFolderState] = useState<FolderKey>('all')
  const [activeId, setActiveId] = useState<string | null>(null)
  const [pendingNote, setPendingNote] = useState<OfflineNoteItem | null>(null)
  const [title, setTitle] = useState('')
  const [content, setContent] = useState('')
  const [tags, setTags] = useState<string[]>([])
  const [status, setStatus] = useState<DraftStatus>('clean')
  const [savedAt, setSavedAt] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const settledDraftSigRef = useRef<string | null>(null)
  const draftTimerRef = useRef<number | null>(null)
  const latestDraftRef = useRef<{
    localId: string
    title: string
    content: string
    tags: string[]
    sig: string
  } | null>(null)
  const pendingSelectIdRef = useRef<string | null>(null)
  const savingRef = useRef(false)

  const clearDraftTimer = useCallback(() => {
    if (draftTimerRef.current !== null) {
      window.clearTimeout(draftTimerRef.current)
      draftTimerRef.current = null
    }
  }, [])

  const flushDraft = useCallback(() => {
    clearDraftTimer()
    const snap = latestDraftRef.current
    if (!snap) return
    latestDraftRef.current = null
    if (settledDraftSigRef.current === snap.sig) return
    try {
      const at = new Date().toISOString()
      localStorage.setItem(
        draftKey(snap.localId),
        JSON.stringify({ title: snap.title, content: snap.content, tags: snap.tags, savedAt: at }),
      )
      settledDraftSigRef.current = snap.sig
    } catch {
      // Ignore storage quota or private browsing errors.
    }
  }, [clearDraftTimer])

  const setQuery = useCallback((next: string) => {
    pendingSelectIdRef.current = null
    setPendingNote(null)
    setQueryState(next)
  }, [])

  const setFolder = useCallback((next: FolderKey) => {
    pendingSelectIdRef.current = null
    setPendingNote(null)
    setFolderState(next)
  }, [])

  const tagStats = useMemo(() => {
    const counts = new Map<string, number>()
    for (const n of notes) for (const t of n.tags || []) counts.set(t, (counts.get(t) || 0) + 1)
    return Array.from(counts.entries())
      .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], 'zh-CN'))
      .map(([tag, count]) => ({ tag, count }))
  }, [notes])

  const visible = useMemo(() => {
    const q = query.trim().toLowerCase()
    return notes.filter(n => {
      const t = n.tags || []
      if (folder === 'untagged' && t.length > 0) return false
      if (folder === 'pending' && n._syncStatus === 'synced') return false
      if (folder.startsWith('tag:') && !t.includes(folder.slice(4))) return false
      if (!q) return true
      return n.title.toLowerCase().includes(q) || n.content.toLowerCase().includes(q)
    })
  }, [folder, notes, query])

  const active = useMemo(
    () => notes.find(n => n._localId === activeId) ?? (pendingNote && pendingNote._localId === activeId ? pendingNote : null),
    [activeId, notes, pendingNote],
  )

  const load = useCallback((note: OfflineNoteItem | null, opts?: { preservePending?: boolean }) => {
    flushDraft()
    if (!opts?.preservePending) {
      pendingSelectIdRef.current = null
      setPendingNote(null)
    }
    if (!note) {
      settledDraftSigRef.current = null
      setActiveId(null)
      setTitle('')
      setContent('')
      setTags([])
      setStatus('clean')
      setSavedAt(null)
      return
    }
    setActiveId(note._localId)
    const d = readDraft(note._localId)
    const noteTitle = note.title || ''
    const noteContent = note.content || ''
    const noteTags = note.tags || []
    const isRealDraft = Boolean(
      d && (
        d.title !== noteTitle
        || d.content !== noteContent
        || JSON.stringify(d.tags) !== JSON.stringify(noteTags)
      ),
    )
    if (d && isRealDraft) {
      settledDraftSigRef.current = JSON.stringify([note._localId, d.title, d.content, d.tags])
      setTitle(d.title)
      setContent(d.content)
      setTags(d.tags)
      setSavedAt(d.savedAt ?? null)
      setStatus('restored')
    } else {
      if (d) localStorage.removeItem(draftKey(note._localId))
      settledDraftSigRef.current = null
      setTitle(noteTitle)
      setContent(noteContent)
      setTags(noteTags)
      setSavedAt(null)
      setStatus('clean')
    }
  }, [flushDraft])

  const open = useCallback((note: OfflineNoteItem | null) => {
    load(note)
  }, [load])

  const openCreated = useCallback((created: OfflineNoteItem) => {
    if (query.trim()) setQueryState('')
    const t = created.tags || []
    if (
      folder === 'pending'
      || (folder === 'untagged' && t.length > 0)
      || (folder.startsWith('tag:') && !t.includes(folder.slice(4)))
    ) {
      setFolderState('all')
    }
    pendingSelectIdRef.current = created._localId
    setPendingNote(created)
    load(created, { preservePending: true })
  }, [folder, load, query])

  // Keep a valid selection as filters change, while protecting newly created
  // notes until useLiveQuery catches up.
  useEffect(() => {
    const pendingId = pendingSelectIdRef.current
    if (pendingId && activeId === pendingId) {
      if (visible.some(n => n._localId === pendingId)) {
        pendingSelectIdRef.current = null
        setPendingNote(null)
      }
      return
    }
    if (visible.length === 0) {
      if (activeId) load(null)
      return
    }
    if (!activeId || !visible.some(n => n._localId === activeId)) load(visible[0])
  }, [visible, activeId, folder, query, load])

  // Pull in remote changes while the editor is clean.
  const activeTagsKey = JSON.stringify(active?.tags || [])
  const tagsKey = JSON.stringify(tags)
  useEffect(() => {
    if (!active || status !== 'clean') return
    if (active.title !== title) setTitle(active.title || '')
    if (active.content !== content) setContent(active.content || '')
    if (activeTagsKey !== tagsKey) setTags(active.tags || [])
  }, [active?._localId, active?.updated_at, active?._syncStatus, active?.title, active?.content, activeTagsKey])

  // Local draft autosave: keyed on primitive values so background sync refreshes never re-dirty a saved draft.
  const activeLocalId = active?._localId ?? null
  const activeTitle = active?.title || ''
  const activeContent = active?.content || ''
  useEffect(() => {
    if (!activeLocalId) {
      clearDraftTimer()
      latestDraftRef.current = null
      return
    }
    const dirty = title !== activeTitle || content !== activeContent || tagsKey !== activeTagsKey
    if (!dirty) {
      clearDraftTimer()
      latestDraftRef.current = null
      settledDraftSigRef.current = null
      localStorage.removeItem(draftKey(activeLocalId))
      setStatus('clean')
      return
    }
    const sig = JSON.stringify([activeLocalId, title, content, tags])
    if (settledDraftSigRef.current === sig) {
      latestDraftRef.current = null
      return
    }
    latestDraftRef.current = { localId: activeLocalId, title, content, tags, sig }
    setStatus('dirty')
    clearDraftTimer()
    draftTimerRef.current = window.setTimeout(() => {
      draftTimerRef.current = null
      const at = new Date().toISOString()
      settledDraftSigRef.current = sig
      latestDraftRef.current = null
      localStorage.setItem(draftKey(activeLocalId), JSON.stringify({ title, content, tags, savedAt: at }))
      setSavedAt(at)
      setStatus('saved')
    }, 700)
    return () => {
      clearDraftTimer()
    }
  }, [activeLocalId, activeTitle, activeContent, activeTagsKey, title, content, tags, tagsKey, clearDraftTimer])

  // Flush any pending debounced draft synchronously on tab close or route unmount.
  useEffect(() => {
    const onBeforeUnload = () => {
      flushDraft()
    }
    window.addEventListener('beforeunload', onBeforeUnload)
    return () => {
      window.removeEventListener('beforeunload', onBeforeUnload)
      flushDraft()
    }
  }, [flushDraft])

  const save = useCallback(async () => {
    if (!active || savingRef.current) return null
    savingRef.current = true
    setSaving(true)
    try {
      const saved = await updateNote(active._localId, { title: title.trim() || '未命名笔记', content, tags: tags.slice(0, 12) })
      if (saved) {
        clearDraftTimer()
        latestDraftRef.current = null
        settledDraftSigRef.current = null
        localStorage.removeItem(draftKey(active._localId))
        setStatus('clean')
        setSavedAt(null)
      }
      return saved
    } finally {
      savingRef.current = false
      setSaving(false)
    }
  }, [active, clearDraftTimer, content, tags, title, updateNote])

  const create = useCallback(async (folderPath?: string | null) => {
    const tag = folder.startsWith('tag:') ? folder.slice(4) : ''
    const created = await createNote({
      title: '新笔记',
      content: '',
      note_type: 'general',
      folder_path: folderPath ? folderPath.trim() || null : null,
      tags: tag ? [tag] : [],
    })
    openCreated(created)
    return created
  }, [createNote, folder, openCreated])

  const discardDraft = useCallback(() => {
    if (!active) return
    clearDraftTimer()
    latestDraftRef.current = null
    settledDraftSigRef.current = null
    localStorage.removeItem(draftKey(active._localId))
    load(active)
  }, [active, clearDraftTimer, load])

  const remove = useCallback(async () => {
    if (!active) return false
    const ok = await deleteNote(active._localId)
    if (ok) {
      clearDraftTimer()
      latestDraftRef.current = null
      settledDraftSigRef.current = null
      localStorage.removeItem(draftKey(active._localId))
      load(null)
    }
    return ok
  }, [active, clearDraftTimer, deleteNote, load])

  return {
    notes,
    visible,
    tagStats,
    query,
    setQuery,
    folder,
    setFolder,
    active,
    open,
    openCreated,
    flushDraft,
    title,
    setTitle,
    content,
    setContent,
    tags,
    setTags,
    status,
    savedAt,
    saving,
    save,
    create,
    remove,
    discardDraft,
    createNote,
    updateNote,
    deleteNote,
  }
}
