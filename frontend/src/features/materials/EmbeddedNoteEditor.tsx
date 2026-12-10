import { Suspense, lazy, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { X } from 'lucide-react'
import type { OfflineNoteItem } from '../../hooks/useOfflineNotes'
import { uploadImage } from '../../services/imageApi'
import { Skeleton, toast } from '../../ui'
import type { MarkdownLiveEditorHandle, MarkdownLiveEditorImageResult } from '../../ui/MarkdownLiveEditor'
import {
  readNoteDraftBackup,
  removeNoteDraftBackup,
  writeNoteDraftBackup,
} from '../notes/useNotesEditor'
import s from './materials.module.css'

const MarkdownLiveEditor = lazy(() =>
  import('../../ui/MarkdownLiveEditor').then(m => ({ default: m.MarkdownLiveEditor })),
)

const AUTOSAVE_MS = 700

interface EmbeddedNoteSnapshot {
  localId: string
  title: string
  content: string
  tags: string[]
  tagsKey: string
  folderPath: string | null
}

function snapEqual(a: EmbeddedNoteSnapshot, b: EmbeddedNoteSnapshot): boolean {
  return (
    a.localId === b.localId
    && a.title === b.title
    && a.content === b.content
    && a.tagsKey === b.tagsKey
  )
}

function snapSig(s: EmbeddedNoteSnapshot): string {
  return JSON.stringify([s.localId, s.title, s.content, s.tags])
}

export interface EmbeddedNoteEditorProps {
  note: OfflineNoteItem
  onSave: (localId: string, data: { title: string; content: string; tags: string[]; folder_path: string | null }) => Promise<void>
}

export function EmbeddedNoteEditor({ note, onSave }: EmbeddedNoteEditorProps) {
  const editorRef = useRef<MarkdownLiveEditorHandle | null>(null)
  const titleRef = useRef<HTMLTextAreaElement | null>(null)

  const initialBackup = (() => {
    const b = readNoteDraftBackup(note._localId)
    if (!b) return null
    const baseTitle = note.title || ''
    const baseContent = note.content || ''
    const baseTagsKey = JSON.stringify(note.tags || [])
    if (b.title !== baseTitle || b.content !== baseContent || JSON.stringify(b.tags) !== baseTagsKey) {
      return b
    }
    removeNoteDraftBackup(note._localId)
    return null
  })()

  const [title, setTitle] = useState(() => initialBackup?.title ?? (note.title || ''))
  const [content, setContent] = useState(() => initialBackup?.content ?? (note.content || ''))
  const [tags, setTags] = useState<string[]>(() => initialBackup?.tags ?? (note.tags || []))
  const [tagDraft, setTagDraft] = useState('')

  const mountedRef = useRef(true)
  const onSaveRef = useRef(onSave)
  onSaveRef.current = onSave

  const baselineRef = useRef<EmbeddedNoteSnapshot>({
    localId: note._localId,
    title: note.title || '',
    content: note.content || '',
    tags: note.tags || [],
    tagsKey: JSON.stringify(note.tags || []),
    folderPath: note.folder_path ?? null,
  })
  const persistedTitleRef = useRef(note.title || '')
  const latestRef = useRef<EmbeddedNoteSnapshot>({
    localId: note._localId,
    title,
    content,
    tags,
    tagsKey: JSON.stringify(tags),
    folderPath: note.folder_path ?? null,
  })
  const saveTimerRef = useRef<number | null>(null)
  const flightRef = useRef<Promise<boolean> | null>(null)
  const failedSigRef = useRef<string | null>(null)

  // Keep refs synchronized with latest editor state ONLY while rendering the same note,
  // so switching note._localId without a React key still flushes the previous note cleanly.
  if (latestRef.current.localId === note._localId) {
    latestRef.current = {
      localId: note._localId,
      title,
      content,
      tags,
      tagsKey: JSON.stringify(tags),
      folderPath: note.folder_path ?? null,
    }
  }

  const isDirty = useCallback(() => {
    return !snapEqual(latestRef.current, baselineRef.current)
  }, [])

  const backupIfDirty = useCallback(() => {
    if (!isDirty()) return
    const cur = latestRef.current
    writeNoteDraftBackup(cur.localId, {
      title: cur.title,
      content: cur.content,
      tags: cur.tags,
    })
  }, [isDirty])

  const flushSave = useCallback(async (explicit = false): Promise<boolean> => {
    if (saveTimerRef.current !== null) {
      window.clearTimeout(saveTimerRef.current)
      saveTimerRef.current = null
    }
    if (explicit) failedSigRef.current = null
    if (flightRef.current) return flightRef.current
    if (!isDirty()) return true

    const initialLocalId = latestRef.current.localId
    const run = async (): Promise<boolean> => {
      try {
        while (true) {
          const snap: EmbeddedNoteSnapshot = {
            ...latestRef.current,
            tags: [...latestRef.current.tags],
          }
          if (snap.localId !== initialLocalId) break
          if (snapEqual(snap, baselineRef.current)) break

          writeNoteDraftBackup(snap.localId, {
            title: snap.title,
            content: snap.content,
            tags: snap.tags,
          })

          const cleanTitle = snap.title.trim() || '未命名笔记'
          const cleanTags = snap.tags.slice(0, 12)
          await onSaveRef.current(snap.localId, {
            title: cleanTitle,
            content: snap.content,
            tags: cleanTags,
            folder_path: snap.folderPath,
          })

          if (baselineRef.current.localId === snap.localId) {
            baselineRef.current = snap
            persistedTitleRef.current = cleanTitle
            failedSigRef.current = null
          }

          // Re-check if newer edits arrived for the same note while onSave was awaiting
          if (
            mountedRef.current
            && latestRef.current.localId === snap.localId
            && !snapEqual(latestRef.current, snap)
          ) {
            continue
          }

          removeNoteDraftBackup(snap.localId)
          break
        }
        return true
      } catch {
        const failedSnap = latestRef.current
        const sig = snapSig(failedSnap)
        if (explicit || failedSigRef.current !== sig) {
          failedSigRef.current = sig
          toast.error('自动保存失败，内容已暂存本机')
        }
        return false
      } finally {
        flightRef.current = null
      }
    }

    flightRef.current = run()
    return flightRef.current
  }, [isDirty])

  // Sync external updates (e.g., rename or folder move from left tree) when clean
  useEffect(() => {
    const switchingNote = baselineRef.current.localId !== note._localId
    if (switchingNote) {
      if (isDirty()) {
        backupIfDirty()
        void flushSave(false)
      }
      const nextBaseTitle = note.title || ''
      const nextBaseContent = note.content || ''
      const nextBaseTags = note.tags || []
      const nextBaseTagsKey = JSON.stringify(nextBaseTags)
      baselineRef.current = {
        localId: note._localId,
        title: nextBaseTitle,
        content: nextBaseContent,
        tags: nextBaseTags,
        tagsKey: nextBaseTagsKey,
        folderPath: note.folder_path ?? null,
      }
      persistedTitleRef.current = nextBaseTitle
      failedSigRef.current = null

      const b = readNoteDraftBackup(note._localId)
      const hasBackup = Boolean(
        b && (b.title !== nextBaseTitle || b.content !== nextBaseContent || JSON.stringify(b.tags) !== nextBaseTagsKey),
      )
      const nextTitle = hasBackup && b ? b.title : nextBaseTitle
      const nextContent = hasBackup && b ? b.content : nextBaseContent
      const nextTags = hasBackup && b ? b.tags : nextBaseTags
      latestRef.current = {
        localId: note._localId,
        title: nextTitle,
        content: nextContent,
        tags: nextTags,
        tagsKey: JSON.stringify(nextTags),
        folderPath: note.folder_path ?? null,
      }
      setTitle(nextTitle)
      setContent(nextContent)
      setTags(nextTags)
      setTagDraft('')
      return
    }

    const incomingTitle = note.title || ''
    if (
      incomingTitle !== persistedTitleRef.current
      && title === baselineRef.current.title
    ) {
      setTitle(incomingTitle)
      baselineRef.current.title = incomingTitle
      persistedTitleRef.current = incomingTitle
    }
    baselineRef.current.folderPath = note.folder_path ?? null
  }, [note._localId, note.title, note.content, note.tags, note.folder_path, backupIfDirty, flushSave, isDirty, title])

  useLayoutEffect(() => {
    const el = titleRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${el.scrollHeight}px`
  }, [title, note._localId])

  // Debounced silent automatic saving (700ms after edits)
  useEffect(() => {
    if (!isDirty()) return
    const sig = snapSig(latestRef.current)
    if (failedSigRef.current === sig) return
    failedSigRef.current = null
    if (flightRef.current) return
    if (saveTimerRef.current !== null) window.clearTimeout(saveTimerRef.current)
    saveTimerRef.current = window.setTimeout(() => {
      saveTimerRef.current = null
      void flushSave(false)
    }, AUTOSAVE_MS)
    return () => {
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current)
        saveTimerRef.current = null
      }
    }
  }, [title, content, tags, isDirty, flushSave])

  // Flush any pending edits on visibilitychange (hidden), beforeunload, and unmount
  useEffect(() => {
    mountedRef.current = true
    const onVisibilityChange = () => {
      if (document.visibilityState === 'hidden') {
        backupIfDirty()
        if (isDirty()) void flushSave(false)
      }
    }
    const onBeforeUnload = () => {
      backupIfDirty()
      if (isDirty()) void flushSave(false)
    }
    document.addEventListener('visibilitychange', onVisibilityChange)
    window.addEventListener('beforeunload', onBeforeUnload)
    return () => {
      mountedRef.current = false
      document.removeEventListener('visibilitychange', onVisibilityChange)
      window.removeEventListener('beforeunload', onBeforeUnload)
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current)
        saveTimerRef.current = null
      }
      backupIfDirty()
      if (isDirty()) void flushSave(false)
    }
  }, [backupIfDirty, flushSave, isDirty])

  // Ctrl+S / Cmd+S immediate flush without waiting for debounce
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's') {
        e.preventDefault()
        void flushSave(true)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [flushSave])

  const uploadForEditor = async (file: File): Promise<MarkdownLiveEditorImageResult | null> => {
    const r = await uploadImage(file)
    if (!r) return null
    return { url: r.url, markdown: r.markdown, alt: r.original_name || r.filename }
  }

  const addTag = () => {
    const t = tagDraft.trim().replace(/^#/, '')
    if (t && !tags.includes(t)) setTags([...tags, t].slice(0, 12))
    setTagDraft('')
  }

  return (
    <section className={s.embeddedNotePane} aria-label="个人笔记编辑器">
      <div className={s.embeddedNoteScroll}>
        <article className={s.embeddedNotePage}>
          <textarea
            ref={titleRef}
            rows={1}
            className={s.embeddedNoteTitle}
            value={title}
            placeholder="无标题笔记"
            aria-label="笔记标题"
            onChange={e => setTitle(e.target.value)}
            onKeyDown={e => {
              if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
                e.preventDefault()
                editorRef.current?.focus()
              }
            }}
          />

          <div className={s.embeddedNoteTags}>
            {tags.map(t => (
              <span key={t} className={s.embeddedTagPill}>
                #{t}
                <button
                  type="button"
                  aria-label={`移除标签 ${t}`}
                  onClick={() => setTags(tags.filter(x => x !== t))}
                >
                  <X />
                </button>
              </span>
            ))}
            <input
              type="text"
              className={s.embeddedTagInput}
              value={tagDraft}
              placeholder={tags.length ? '+ 标签' : '添加标签，回车确认'}
              aria-label="添加标签"
              onChange={e => setTagDraft(e.target.value)}
              onKeyDown={e => {
                if ((e.key === 'Enter' || e.key === ',' || e.key === '，') && !e.nativeEvent.isComposing) {
                  e.preventDefault()
                  addTag()
                }
                if (e.key === 'Backspace' && !tagDraft && tags.length) {
                  setTags(tags.slice(0, -1))
                }
              }}
              onBlur={addTag}
            />
          </div>

          <div className={`${s.embeddedEditorHost} mx-md`}>
            <Suspense fallback={<Skeleton height={320} radius={10} />}>
              <MarkdownLiveEditor
                ref={editorRef}
                key={note._localId}
                value={content}
                onChange={setContent}
                onUploadImage={uploadForEditor}
                showToolbar={false}
                height="auto"
                placeholder="从一个问题开始写：我今天真正理解了什么？"
              />
            </Suspense>
          </div>
        </article>
      </div>
    </section>
  )
}
