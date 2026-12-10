import { Suspense, lazy, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { X } from 'lucide-react'
import type { OfflineNoteItem } from '../../hooks/useOfflineNotes'
import { uploadImage } from '../../services/imageApi'
import { Skeleton, toast } from '../../ui'
import type { MarkdownLiveEditorHandle, MarkdownLiveEditorImageResult } from '../../ui/MarkdownLiveEditor'
import s from './materials.module.css'

const MarkdownLiveEditor = lazy(() =>
  import('../../ui/MarkdownLiveEditor').then(m => ({ default: m.MarkdownLiveEditor })),
)

export interface EmbeddedNoteEditorProps {
  note: OfflineNoteItem
  onSave: (localId: string, data: { title: string; content: string; tags: string[]; folder_path: string | null }) => Promise<void>
}

export function EmbeddedNoteEditor({ note, onSave }: EmbeddedNoteEditorProps) {
  const editorRef = useRef<MarkdownLiveEditorHandle | null>(null)
  const titleRef = useRef<HTMLTextAreaElement | null>(null)
  const [title, setTitle] = useState(note.title || '')
  const [content, setContent] = useState(note.content || '')
  const [tags, setTags] = useState<string[]>(note.tags || [])
  const [tagDraft, setTagDraft] = useState('')

  const baselineRef = useRef({
    localId: note._localId,
    title: note.title || '',
    content: note.content || '',
    tagsKey: JSON.stringify(note.tags || []),
    folderPath: note.folder_path ?? null,
  })
  const latestRef = useRef({
    localId: note._localId,
    title: note.title || '',
    content: note.content || '',
    tags: note.tags || [],
    folderPath: note.folder_path ?? null,
  })
  const saveTimerRef = useRef<number | null>(null)
  const savingRef = useRef(false)

  // Keep refs synchronized with latest editor state
  latestRef.current = {
    localId: note._localId,
    title,
    content,
    tags,
    folderPath: note.folder_path ?? null,
  }

  // Sync external updates (e.g., rename or folder move from left tree) when clean
  useEffect(() => {
    const switchingNote = baselineRef.current.localId !== note._localId
    if (switchingNote) {
      setTitle(note.title || '')
      setContent(note.content || '')
      setTags(note.tags || [])
      setTagDraft('')
      baselineRef.current = {
        localId: note._localId,
        title: note.title || '',
        content: note.content || '',
        tagsKey: JSON.stringify(note.tags || []),
        folderPath: note.folder_path ?? null,
      }
      return
    }
    if (note.title !== baselineRef.current.title && title === baselineRef.current.title) {
      setTitle(note.title || '')
      baselineRef.current.title = note.title || ''
    }
    baselineRef.current.folderPath = note.folder_path ?? null
  }, [note._localId, note.title, note.content, note.tags, note.folder_path])

  useLayoutEffect(() => {
    const el = titleRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${el.scrollHeight}px`
  }, [title, note._localId])

  const isDirty = useCallback(() => {
    const cur = latestRef.current
    const base = baselineRef.current
    return (
      cur.title !== base.title
      || cur.content !== base.content
      || JSON.stringify(cur.tags) !== base.tagsKey
    )
  }, [])

  const flushSave = useCallback(async (showToast = false) => {
    if (saveTimerRef.current !== null) {
      window.clearTimeout(saveTimerRef.current)
      saveTimerRef.current = null
    }
    if (savingRef.current || !isDirty()) return
    const snap = { ...latestRef.current }
    savingRef.current = true
    try {
      const cleanTitle = snap.title.trim() || '未命名笔记'
      const cleanTags = snap.tags.slice(0, 12)
      await onSave(snap.localId, {
        title: cleanTitle,
        content: snap.content,
        tags: cleanTags,
        folder_path: snap.folderPath,
      })
      if (baselineRef.current.localId === snap.localId) {
        baselineRef.current = {
          localId: snap.localId,
          title: snap.title,
          content: snap.content,
          tagsKey: JSON.stringify(cleanTags),
          folderPath: snap.folderPath,
        }
      }
      if (showToast) toast.success('已保存')
    } catch {
      if (showToast) toast.error('保存失败')
    } finally {
      savingRef.current = false
    }
  }, [isDirty, onSave])

  // Debounced automatic saving (700ms after edits)
  useEffect(() => {
    if (!isDirty()) return
    if (saveTimerRef.current !== null) window.clearTimeout(saveTimerRef.current)
    saveTimerRef.current = window.setTimeout(() => {
      saveTimerRef.current = null
      void flushSave(false)
    }, 700)
    return () => {
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current)
        saveTimerRef.current = null
      }
    }
  }, [title, content, tags, isDirty, flushSave])

  // Flush any pending edits on unmount / switching notes
  useEffect(() => {
    return () => {
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current)
        saveTimerRef.current = null
      }
      if (isDirty()) void flushSave(false)
    }
  }, [flushSave, isDirty])

  // Ctrl+S / Cmd+S immediate save shortcut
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
