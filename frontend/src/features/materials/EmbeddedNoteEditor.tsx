import { Suspense, lazy, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ExternalLink, Folder, Save, Sparkles, Trash2, X } from 'lucide-react'
import type { OfflineNoteItem } from '../../hooks/useOfflineNotes'
import { uploadImage } from '../../services/imageApi'
import { Button, Chip, Confirm, IconButton, Select, toast } from '../../ui'
import type { MarkdownLiveEditorHandle, MarkdownLiveEditorImageResult } from '../../ui/MarkdownLiveEditor'
import s from './materials.module.css'

const MarkdownLiveEditor = lazy(() =>
  import('../../ui/MarkdownLiveEditor').then(m => ({ default: m.MarkdownLiveEditor })),
)

export interface EmbeddedNoteEditorProps {
  note: OfflineNoteItem
  allFolders: string[]
  onSave: (localId: string, data: { title: string; content: string; tags: string[]; folder_path: string | null }) => Promise<void>
  onDelete: (note: OfflineNoteItem) => Promise<void>
}

export function EmbeddedNoteEditor({
  note,
  allFolders,
  onSave,
  onDelete,
}: EmbeddedNoteEditorProps) {
  const navigate = useNavigate()
  const editorRef = useRef<MarkdownLiveEditorHandle | null>(null)
  const titleRef = useRef<HTMLTextAreaElement | null>(null)
  const [title, setTitle] = useState(note.title || '')
  const [content, setContent] = useState(note.content || '')
  const [tags, setTags] = useState<string[]>(note.tags || [])
  const [folderPath, setFolderPath] = useState<string>(note.folder_path ?? '')
  const [tagDraft, setTagDraft] = useState('')
  const [saving, setSaving] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)

  useEffect(() => {
    setTitle(note.title || '')
    setContent(note.content || '')
    setTags(note.tags || [])
    setFolderPath(note.folder_path ?? '')
    setTagDraft('')
  }, [note._localId, note.folder_path])

  useLayoutEffect(() => {
    const el = titleRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${el.scrollHeight}px`
  }, [title, note._localId])

  const dirty =
    title !== (note.title || '')
    || content !== (note.content || '')
    || folderPath !== (note.folder_path ?? '')
    || JSON.stringify(tags) !== JSON.stringify(note.tags || [])

  const handleSave = async () => {
    if (saving) return
    setSaving(true)
    try {
      await onSave(note._localId, {
        title: title.trim() || '未命名笔记',
        content,
        tags: tags.slice(0, 12),
        folder_path: folderPath.trim() || null,
      })
      toast.success('笔记已保存')
    } catch {
      toast.error('保存笔记失败')
    } finally {
      setSaving(false)
    }
  }

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's') {
        e.preventDefault()
        if (dirty) void handleSave()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })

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

  const folderOptions = [
    { value: '', label: '笔记根目录' },
    ...allFolders.map(fp => ({ value: fp, label: fp })),
    ...(folderPath && !allFolders.includes(folderPath) ? [{ value: folderPath, label: folderPath }] : []),
  ]

  return (
    <section className={s.embeddedNotePane} aria-label="个人笔记编辑器">
      <div className={s.embeddedNoteBar}>
        <div className={s.embeddedNoteLeft}>
          <span
            className={s.learnerNoteBadge}
            title="个人笔记代表你的理解输出，AI 不会直接将其作为学习路线与知识真值依据；教练对话与夜间复盘会自动结合权威资料帮你查漏补缺。"
          >
            <Sparkles aria-hidden />
            个人笔记 · 供教练查漏参考
          </span>
          <span className={s.embeddedFolderPick}>
            <Folder aria-hidden />
            <Select
              size="sm"
              ariaLabel="笔记所在文件夹"
              value={folderPath}
              onValueChange={setFolderPath}
              options={folderOptions}
            />
          </span>
        </div>
        <div className={s.embeddedNoteActions}>
          {note._serverId && (
            <IconButton
              label="在独立笔记页打开（支持 Obsidian 同步与 AI 助手）"
              size="sm"
              onClick={() => navigate(`/notes?noteId=${note._serverId}`)}
            >
              <ExternalLink />
            </IconButton>
          )}
          <IconButton label="删除笔记" size="sm" onClick={() => setConfirmDelete(true)}>
            <Trash2 />
          </IconButton>
          <Button
            size="sm"
            variant="primary"
            icon={<Save />}
            loading={saving}
            disabled={!dirty}
            onClick={() => void handleSave()}
          >
            保存
          </Button>
        </div>
      </div>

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
          />

          <div className={s.embeddedNoteTags}>
            {tags.map(t => (
              <Chip key={t} onClick={() => setTags(tags.filter(x => x !== t))}>
                #{t} <X size={11} aria-hidden />
              </Chip>
            ))}
            <input
              type="text"
              className={s.embeddedTagInput}
              value={tagDraft}
              placeholder="添加标签，回车确认"
              aria-label="添加标签"
              onChange={e => setTagDraft(e.target.value)}
              onKeyDown={e => {
                if (e.key === 'Enter' || e.key === ',') {
                  e.preventDefault()
                  addTag()
                }
              }}
              onBlur={addTag}
            />
          </div>

          <div className={s.embeddedEditorHost}>
            <Suspense fallback={<div className={s.embeddedLoading}>正在加载编辑器…</div>}>
              <MarkdownLiveEditor
                ref={editorRef}
                key={note._localId}
                value={content}
                onChange={setContent}
                onUploadImage={uploadForEditor}
                showToolbar={false}
                height="auto"
                placeholder="记下你的理解、疑问或费曼复盘；支持直接书写 Markdown 与 Mermaid 思维导图（实时渲染）…"
              />
            </Suspense>
          </div>
        </article>
      </div>

      <Confirm
        open={confirmDelete}
        onOpenChange={setConfirmDelete}
        tone="danger"
        title="删除这条笔记？"
        description={`「${note.title || '未命名笔记'}」将被移出笔记库，无法恢复。`}
        confirmLabel="删除"
        onConfirm={async () => {
          await onDelete(note)
          setConfirmDelete(false)
        }}
      />
    </section>
  )
}
