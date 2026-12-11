import { useCallback, useEffect, useMemo, useRef, useState, type SetStateAction } from 'react'
import { useOfflineNotes, type OfflineNoteItem } from '../../hooks/useOfflineNotes'

/*
 * Notes editor state: selection, silent debounced background autosave directly
 * to the Dexie offline sync queue (with per-note serialized flight + localStorage
 * emergency backup so edits survive crashes, switches, unmounts and failures).
 */

export type FolderKey = 'all' | 'untagged' | 'pending' | `tag:${string}`
export type DraftStatus = 'clean' | 'dirty' | 'saving' | 'error'

const AUTOSAVE_MS = 700
const DRAFT_PREFIX = 'mnemox_note_draft:'
const draftKey = (id: string) => `${DRAFT_PREFIX}${id}`

export interface NoteDraftBackup {
  title: string
  content: string
  tags: string[]
  savedAt?: string
}

interface NoteSnapshot {
  localId: string
  title: string
  content: string
  tags: string[]
  tagsKey: string
}

interface PersistedSnapshot {
  localId: string
  title: string
  content: string
  tagsKey: string
}

export function readNoteDraftBackup(id: string): NoteDraftBackup | null {
  try {
    const raw = localStorage.getItem(draftKey(id))
    if (!raw) return null
    const d = JSON.parse(raw) as Partial<NoteDraftBackup> & { tagsText?: string }
    return {
      title: d.title ?? '',
      content: d.content ?? '',
      tags: Array.isArray(d.tags)
        ? d.tags
        : (d.tagsText ?? '')
            .split(',')
            .map(t => t.trim())
            .filter(Boolean),
      savedAt: d.savedAt,
    }
  } catch {
    try {
      localStorage.removeItem(draftKey(id))
    } catch {
      // Ignore storage errors.
    }
    return null
  }
}

export function writeNoteDraftBackup(id: string, data: Omit<NoteDraftBackup, 'savedAt'>): void {
  try {
    localStorage.setItem(
      draftKey(id),
      JSON.stringify({
        title: data.title,
        content: data.content,
        tags: data.tags,
        savedAt: new Date().toISOString(),
      }),
    )
  } catch {
    // Ignore storage quota or private browsing errors.
  }
}

export function removeNoteDraftBackup(id: string): void {
  try {
    localStorage.removeItem(draftKey(id))
  } catch {
    // Ignore storage errors.
  }
}

function makeSnapshot(localId: string, title: string, content: string, tags: string[]): NoteSnapshot {
  return {
    localId,
    title,
    content,
    tags,
    tagsKey: JSON.stringify(tags),
  }
}

function snapshotsEqual(a: NoteSnapshot | null, b: NoteSnapshot | null): boolean {
  if (!a || !b) return false
  return (
    a.localId === b.localId
    && a.title === b.title
    && a.content === b.content
    && a.tagsKey === b.tagsKey
  )
}

function snapshotSignature(s: NoteSnapshot): string {
  return JSON.stringify([s.localId, s.title, s.content, s.tags])
}

export function excerpt(content: string): string {
  const line = content
    .split('\n')
    .map(l => l.trim())
    .find(l => l && !l.startsWith('#'))
  return line?.replace(/^[-*]\s+/, '').replace(/\[( |x)\]\s*/i, '') || '空白笔记'
}

export function useNotesEditor() {
  const {
    notes,
    loaded,
    createNote,
    updateNote: rawUpdateNote,
    deleteNote: rawDeleteNote,
  } = useOfflineNotes()

  const [query, setQueryState] = useState('')
  const [folder, setFolderState] = useState<FolderKey>('all')
  const [activeId, setActiveId] = useState<string | null>(null)
  const [pendingNote, setPendingNote] = useState<OfflineNoteItem | null>(null)
  const [title, setTitleState] = useState('')
  const [content, setContentState] = useState('')
  const [tags, setTagsState] = useState<string[]>([])
  const [status, setStatus] = useState<DraftStatus>('clean')
  const [savedAt, setSavedAt] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState<string | null>(null)

  const mountedRef = useRef(true)
  const rawUpdateNoteRef = useRef(rawUpdateNote)
  rawUpdateNoteRef.current = rawUpdateNote
  const rawDeleteNoteRef = useRef(rawDeleteNote)
  rawDeleteNoteRef.current = rawDeleteNote
  const activeIdRef = useRef<string | null>(null)
  const baselineRef = useRef<NoteSnapshot | null>(null)
  const persistedRef = useRef<PersistedSnapshot | null>(null)
  const latestRef = useRef<NoteSnapshot | null>(null)
  const saveTimerRef = useRef<number | null>(null)
  const failedSigRef = useRef<string | null>(null)
  const deletedIdsRef = useRef<Set<string>>(new Set())
  const pendingSnapByIdRef = useRef<Map<string, NoteSnapshot>>(new Map())
  const flightByIdRef = useRef<Map<string, Promise<OfflineNoteItem | null>>>(new Map())
  const pendingSelectIdRef = useRef<string | null>(null)

  // Always keep latestRef synchronized during render for the currently active note.
  const tagsKey = JSON.stringify(tags)
  if (activeId && activeIdRef.current === activeId) {
    latestRef.current = { localId: activeId, title, content, tags, tagsKey }
  } else if (!activeId && activeIdRef.current === null) {
    latestRef.current = null
  }

  const clearSaveTimer = useCallback(() => {
    if (saveTimerRef.current !== null) {
      window.clearTimeout(saveTimerRef.current)
      saveTimerRef.current = null
    }
  }, [])

  const setTitle = useCallback((next: SetStateAction<string>) => {
    const cur = latestRef.current
    if (cur && cur.localId === activeIdRef.current) {
      const val = typeof next === 'function' ? next(cur.title) : next
      latestRef.current = { ...cur, title: val }
      setTitleState(val)
      return
    }
    setTitleState(next)
  }, [])

  const setContent = useCallback((next: SetStateAction<string>) => {
    const cur = latestRef.current
    if (cur && cur.localId === activeIdRef.current) {
      const val = typeof next === 'function' ? next(cur.content) : next
      latestRef.current = { ...cur, content: val }
      setContentState(val)
      return
    }
    setContentState(next)
  }, [])

  const setTags = useCallback((next: SetStateAction<string[]>) => {
    const cur = latestRef.current
    if (cur && cur.localId === activeIdRef.current) {
      const val = typeof next === 'function' ? next(cur.tags) : next
      latestRef.current = { ...cur, tags: val, tagsKey: JSON.stringify(val) }
      setTagsState(val)
      return
    }
    setTagsState(next)
  }, [])

  const isCurrentDirty = useCallback((): boolean => {
    const cur = latestRef.current
    const base = baselineRef.current
    if (!cur || !base || cur.localId !== base.localId) return false
    return !snapshotsEqual(cur, base)
  }, [])

  const flushDraft = useCallback(() => {
    const cur = latestRef.current
    if (!cur || deletedIdsRef.current.has(cur.localId)) return
    if (!isCurrentDirty()) return
    writeNoteDraftBackup(cur.localId, {
      title: cur.title,
      content: cur.content,
      tags: cur.tags,
    })
  }, [isCurrentDirty])

  const persistSnapshot = useCallback(
    (snap: NoteSnapshot): Promise<OfflineNoteItem | null> => {
      const localId = snap.localId
      if (deletedIdsRef.current.has(localId)) {
        removeNoteDraftBackup(localId)
        return Promise.resolve(null)
      }

      // Write synchronous localStorage emergency backup before starting async persistence.
      writeNoteDraftBackup(localId, {
        title: snap.title,
        content: snap.content,
        tags: snap.tags,
      })
      pendingSnapByIdRef.current.set(localId, snap)

      const existingFlight = flightByIdRef.current.get(localId)
      if (existingFlight) return existingFlight

      const run = async (): Promise<OfflineNoteItem | null> => {
        let lastSaved: OfflineNoteItem | null = null
        try {
          while (true) {
            const next = pendingSnapByIdRef.current.get(localId)
            if (!next || deletedIdsRef.current.has(localId)) break
            pendingSnapByIdRef.current.delete(localId)

            if (mountedRef.current && activeIdRef.current === localId) {
              setSaving(true)
              setStatus('saving')
              setSaveError(null)
            }

            const cleanTitle = next.title.trim() || '未命名笔记'
            const cleanTags = next.tags.slice(0, 12)
            const saved = await rawUpdateNoteRef.current(localId, {
              title: cleanTitle,
              content: next.content,
              tags: cleanTags,
            })
            if (!saved) {
              throw new Error('自动保存失败，内容已暂存本机')
            }
            lastSaved = saved

            if (deletedIdsRef.current.has(localId)) {
              removeNoteDraftBackup(localId)
              break
            }

            if (activeIdRef.current === localId) {
              baselineRef.current = next
              persistedRef.current = {
                localId,
                title: saved.title,
                content: saved.content,
                tagsKey: JSON.stringify(saved.tags || []),
              }
              failedSigRef.current = null
            }

            // If even newer edits arrived for this same note while updateNote was awaiting,
            // immediately persist them in the next loop iteration so no keystrokes are lost.
            if (pendingSnapByIdRef.current.has(localId)) {
              continue
            }
            const cur = latestRef.current
            if (
              cur
              && cur.localId === localId
              && activeIdRef.current === localId
              && !snapshotsEqual(cur, next)
            ) {
              writeNoteDraftBackup(localId, {
                title: cur.title,
                content: cur.content,
                tags: cur.tags,
              })
              pendingSnapByIdRef.current.set(localId, cur)
              continue
            }

            removeNoteDraftBackup(localId)
            if (mountedRef.current && activeIdRef.current === localId) {
              setSavedAt(new Date().toISOString())
              setStatus('clean')
              setSaveError(null)
            }
            break
          }
          return lastSaved
        } catch (err) {
          // Emergency backup remains in localStorage so user edits are never lost.
          const msg =
            err instanceof Error && err.message
              ? err.message
              : '自动保存失败，内容已暂存本机'
          if (mountedRef.current && activeIdRef.current === localId) {
            failedSigRef.current = snapshotSignature(snap)
            setSaveError(msg)
            setStatus('error')
          }
          return null
        } finally {
          flightByIdRef.current.delete(localId)
          if (mountedRef.current && activeIdRef.current === localId) {
            setSaving(false)
          }
        }
      }

      const flight = run()
      flightByIdRef.current.set(localId, flight)
      return flight
    },
    [],
  )

  const flushCurrent = useCallback((): Promise<OfflineNoteItem | null> => {
    clearSaveTimer()
    const cur = latestRef.current
    if (!cur || deletedIdsRef.current.has(cur.localId)) {
      return Promise.resolve(null)
    }
    if (!isCurrentDirty()) {
      const existing = flightByIdRef.current.get(cur.localId)
      return existing ?? Promise.resolve(null)
    }
    failedSigRef.current = null
    return persistSnapshot({ ...cur, tags: [...cur.tags] })
  }, [clearSaveTimer, isCurrentDirty, persistSnapshot])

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
      return (
        n.title.toLowerCase().includes(q)
        || n.content.toLowerCase().includes(q)
        || (n.folder_path || '').toLowerCase().includes(q)
        || t.some(tag => tag.toLowerCase().includes(q))
      )
    })
  }, [folder, notes, query])

  const active = useMemo(
    () =>
      notes.find(n => n._localId === activeId)
      ?? (pendingNote && pendingNote._localId === activeId ? pendingNote : null),
    [activeId, notes, pendingNote],
  )

  const load = useCallback(
    (note: OfflineNoteItem | null, opts?: { preservePending?: boolean; skipFlush?: boolean }) => {
      if (!opts?.skipFlush) {
        void flushCurrent()
      } else {
        clearSaveTimer()
      }
      if (!opts?.preservePending) {
        pendingSelectIdRef.current = null
        setPendingNote(null)
      }
      failedSigRef.current = null
      if (!note) {
        activeIdRef.current = null
        baselineRef.current = null
        persistedRef.current = null
        latestRef.current = null
        setActiveId(null)
        setTitleState('')
        setContentState('')
        setTagsState([])
        setStatus('clean')
        setSavedAt(null)
        setSaving(false)
        setSaveError(null)
        return
      }

      deletedIdsRef.current.delete(note._localId)
      activeIdRef.current = note._localId
      const noteTitle = note.title || ''
      const noteContent = note.content || ''
      const noteTags = note.tags || []
      const noteSnap = makeSnapshot(note._localId, noteTitle, noteContent, noteTags)
      baselineRef.current = noteSnap
      persistedRef.current = {
        localId: note._localId,
        title: noteTitle,
        content: noteContent,
        tagsKey: noteSnap.tagsKey,
      }

      const backup = readNoteDraftBackup(note._localId)
      const hasBackupDiff = Boolean(
        backup
          && (backup.title !== noteTitle
            || backup.content !== noteContent
            || JSON.stringify(backup.tags) !== noteSnap.tagsKey),
      )

      setActiveId(note._localId)
      setSaveError(null)
      setSaving(flightByIdRef.current.has(note._localId))
      if (backup && hasBackupDiff) {
        const recoveredSnap = makeSnapshot(note._localId, backup.title, backup.content, backup.tags)
        latestRef.current = recoveredSnap
        setTitleState(backup.title)
        setContentState(backup.content)
        setTagsState(backup.tags)
        setSavedAt(backup.savedAt ?? null)
        // Keeping baselineRef at Dexie state makes autosave immediately persist the recovered backup.
        setStatus(flightByIdRef.current.has(note._localId) ? 'saving' : 'dirty')
      } else {
        if (backup && !flightByIdRef.current.has(note._localId)) {
          removeNoteDraftBackup(note._localId)
        }
        latestRef.current = noteSnap
        setTitleState(noteTitle)
        setContentState(noteContent)
        setTagsState(noteTags)
        setSavedAt(null)
        setStatus(flightByIdRef.current.has(note._localId) ? 'saving' : 'clean')
      }
    },
    [clearSaveTimer, flushCurrent],
  )

  const open = useCallback(
    (note: OfflineNoteItem | null) => {
      if (note && note._localId === activeIdRef.current) return
      load(note)
    },
    [load],
  )

  const openCreated = useCallback(
    (created: OfflineNoteItem) => {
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
    },
    [folder, load, query],
  )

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

  // Sync external / remote updates (e.g. left-tree rename or cloud sync) when editor is clean,
  // while ignoring our own save echoes so typing whitespace or clearing title never jumps.
  const activeLocalId = active?._localId ?? null
  const activeTitle = active?.title || ''
  const activeContent = active?.content || ''
  const activeTagsKey = JSON.stringify(active?.tags || [])
  useEffect(() => {
    if (!active || !activeLocalId || activeIdRef.current !== activeLocalId) return
    if (flightByIdRef.current.has(activeLocalId)) return
    const persisted = persistedRef.current
    if (
      persisted
      && persisted.localId === activeLocalId
      && persisted.title === activeTitle
      && persisted.content === activeContent
      && persisted.tagsKey === activeTagsKey
    ) {
      return
    }
    if (isCurrentDirty()) return
    const nextTags = active.tags || []
    const nextSnap = makeSnapshot(activeLocalId, activeTitle, activeContent, nextTags)
    baselineRef.current = nextSnap
    persistedRef.current = {
      localId: activeLocalId,
      title: activeTitle,
      content: activeContent,
      tagsKey: activeTagsKey,
    }
    latestRef.current = nextSnap
    if (activeTitle !== title) setTitleState(activeTitle)
    if (activeContent !== content) setContentState(activeContent)
    if (activeTagsKey !== tagsKey) setTagsState(nextTags)
  }, [active, activeLocalId, activeTitle, activeContent, activeTagsKey, content, isCurrentDirty, tagsKey, title])

  // Silent debounced background autosave directly to IndexedDB + sync queue.
  useEffect(() => {
    if (!activeLocalId || activeIdRef.current !== activeLocalId) {
      clearSaveTimer()
      return
    }
    const base = baselineRef.current
    if (!base || base.localId !== activeLocalId) {
      clearSaveTimer()
      return
    }
    const cur = makeSnapshot(activeLocalId, title, content, tags)
    if (snapshotsEqual(cur, base)) {
      clearSaveTimer()
      failedSigRef.current = null
      if (!flightByIdRef.current.has(activeLocalId)) {
        removeNoteDraftBackup(activeLocalId)
        setStatus('clean')
        setSaveError(null)
      }
      return
    }

    const sig = snapshotSignature(cur)
    // Do not retry the exact same failed snapshot in an infinite 700ms loop;
    // any subsequent edit or explicit retry/Ctrl+S clears failedSigRef.
    if (failedSigRef.current === sig) {
      clearSaveTimer()
      return
    }
    failedSigRef.current = null

    if (flightByIdRef.current.has(activeLocalId)) {
      // Queue directly into the active serialized flight without extra debounce drift.
      writeNoteDraftBackup(activeLocalId, { title: cur.title, content: cur.content, tags: cur.tags })
      pendingSnapByIdRef.current.set(activeLocalId, cur)
      return
    }

    setStatus('dirty')
    setSaveError(null)
    clearSaveTimer()
    saveTimerRef.current = window.setTimeout(() => {
      saveTimerRef.current = null
      if (activeIdRef.current !== activeLocalId) return
      const snap = latestRef.current
      if (!snap || snap.localId !== activeLocalId) return
      void persistSnapshot({ ...snap, tags: [...snap.tags] })
    }, AUTOSAVE_MS)

    return () => {
      clearSaveTimer()
    }
  }, [activeLocalId, title, content, tags, tagsKey, clearSaveTimer, persistSnapshot])

  // Reliably flush pending edits on visibilitychange (tab hidden), beforeunload, and unmount.
  useEffect(() => {
    mountedRef.current = true
    const onVisibilityChange = () => {
      if (document.visibilityState === 'hidden') {
        flushDraft()
        void flushCurrent()
      }
    }
    const onBeforeUnload = () => {
      flushDraft()
      void flushCurrent()
    }
    document.addEventListener('visibilitychange', onVisibilityChange)
    window.addEventListener('beforeunload', onBeforeUnload)
    return () => {
      mountedRef.current = false
      document.removeEventListener('visibilitychange', onVisibilityChange)
      window.removeEventListener('beforeunload', onBeforeUnload)
      flushDraft()
      void flushCurrent()
    }
  }, [flushCurrent, flushDraft])

  const save = useCallback(async (): Promise<OfflineNoteItem | null> => {
    const cur = latestRef.current
    if (!active || !cur || cur.localId !== active._localId) return null
    clearSaveTimer()
    failedSigRef.current = null
    if (!isCurrentDirty()) {
      const existing = flightByIdRef.current.get(cur.localId)
      if (existing) return existing
      return active
    }
    return persistSnapshot({ ...cur, tags: [...cur.tags] })
  }, [active, clearSaveTimer, isCurrentDirty, persistSnapshot])

  const create = useCallback(
    async (folderPath?: string | null) => {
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
    },
    [createNote, folder, openCreated],
  )

  const updateNote = useCallback(
    async (localId: string, data: Record<string, unknown>): Promise<OfflineNoteItem | null> => {
      // Flush pending active edits first so an external metadata update (e.g. tree rename)
      // never races with an older debounced autosave payload.
      if (localId === activeIdRef.current && isCurrentDirty()) {
        await flushCurrent()
      }
      const saved = await rawUpdateNoteRef.current(localId, data)
      if (saved && mountedRef.current && activeIdRef.current === localId) {
        const nextTitle = saved.title || ''
        const nextContent = saved.content || ''
        const nextTags = saved.tags || []
        const nextSnap = makeSnapshot(localId, nextTitle, nextContent, nextTags)
        baselineRef.current = nextSnap
        persistedRef.current = {
          localId,
          title: nextTitle,
          content: nextContent,
          tagsKey: nextSnap.tagsKey,
        }
        latestRef.current = nextSnap
        setTitleState(nextTitle)
        setContentState(nextContent)
        setTagsState(nextTags)
      }
      return saved
    },
    [flushCurrent, isCurrentDirty],
  )

  const deleteNote = useCallback(
    async (localId: string): Promise<boolean> => {
      deletedIdsRef.current.add(localId)
      pendingSnapByIdRef.current.delete(localId)
      removeNoteDraftBackup(localId)
      if (activeIdRef.current === localId) {
        clearSaveTimer()
      }
      const ok = await rawDeleteNoteRef.current(localId)
      if (ok && activeIdRef.current === localId) {
        load(null, { skipFlush: true })
      } else if (!ok) {
        deletedIdsRef.current.delete(localId)
      }
      return ok
    },
    [clearSaveTimer, load],
  )

  const remove = useCallback(async () => {
    if (!active) return false
    return deleteNote(active._localId)
  }, [active, deleteNote])

  return {
    notes,
    loaded,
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
    saveError,
    save,
    create,
    remove,
    createNote,
    updateNote,
    deleteNote,
  }
}
