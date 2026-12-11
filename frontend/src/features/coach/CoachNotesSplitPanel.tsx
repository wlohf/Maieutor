import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent } from 'react'
import {
  ArrowLeftRight,
  Check,
  ChevronDown,
  ExternalLink,
  FileText,
  NotebookPen,
  Plus,
  Search,
  Sparkles,
  X,
} from 'lucide-react'
import { useNotesEditor } from '../notes/useNotesEditor'
import { uploadImage } from '../../services/imageApi'
import { tr, trf } from '../../i18n'
import {
  blockDisplayLabel,
  clearChatBlockDragState,
  hasChatBlockDragData,
  readChatBlockDragData,
  type ChatDraggableBlock,
} from '../../lib/chatBlockDrag'
import {
  Button,
  IconButton,
  Popover,
  toast,
} from '../../ui'
import {
  MarkdownLiveEditor,
  type MarkdownLiveEditorHandle,
  type MarkdownLiveEditorImageResult,
} from '../../ui/MarkdownLiveEditor'
import s from './coachNotesSplit.module.css'

export interface CoachNotesSplitPanelProps {
  side: 'left' | 'right'
  defaultNoteTitle?: string | null
  pendingBlock?: { block: ChatDraggableBlock; nonce: number } | null
  onPendingBlockConsumed?: () => void
  onToggleSide: () => void
  onOpenFullNotes: (noteId?: string | number | null) => void
  onClose: () => void
  onResizeStart: (clientX: number) => void
}

export function CoachNotesSplitPanel({
  side,
  defaultNoteTitle,
  pendingBlock,
  onPendingBlockConsumed,
  onToggleSide,
  onOpenFullNotes,
  onClose,
  onResizeStart,
}: CoachNotesSplitPanelProps) {
  const editor = useNotesEditor()
  const mdEditorRef = useRef<MarkdownLiveEditorHandle | null>(null)
  const [pickerOpen, setPickerOpen] = useState(false)
  const [pickerQuery, setPickerQuery] = useState('')
  const [dragOver, setDragOver] = useState(false)
  const [dropNotice, setDropNotice] = useState<string | null>(null)
  const dragDepthRef = useRef(0)
  const lastConsumedNonceRef = useRef<number>(0)
  const autoOpenedRef = useRef(false)
  const dropTimerRef = useRef<number | null>(null)

  // Auto-open the most recent note once loaded if none is active yet
  useEffect(() => {
    if (autoOpenedRef.current || !editor.loaded || editor.active) return
    autoOpenedRef.current = true
    if (editor.notes.length > 0) {
      editor.open(editor.notes[0])
    }
  }, [editor.loaded, editor.active, editor.notes, editor])

  useEffect(() => () => {
    if (dropTimerRef.current !== null) {
      window.clearTimeout(dropTimerRef.current)
      dropTimerRef.current = null
    }
  }, [])

  const flashNotice = useCallback((label: string) => {
    setDropNotice(label)
    if (dropTimerRef.current !== null) window.clearTimeout(dropTimerRef.current)
    dropTimerRef.current = window.setTimeout(() => {
      dropTimerRef.current = null
      setDropNotice(null)
    }, 2400)
  }, [])

  const insertBlockIntoActiveOrNewNote = useCallback(
    async (block: ChatDraggableBlock, coords?: { left: number; top: number }) => {
      const label = blockDisplayLabel(block)
      if (!editor.active) {
        const title = (block.title || defaultNoteTitle || tr('学习笔记')).slice(0, 120)
        const created = await editor.createNote({
          title,
          content: `${block.markdown}\n`,
          note_type: 'general',
          tags: [],
        })
        editor.openCreated(created)
        flashNotice(trf('已新建笔记并植入「{0}」', [label]))
        toast.success(trf('已将「{0}」移入新笔记，可直接微调', [label]))
        return
      }
      const inserted = mdEditorRef.current?.insertMarkdownBlock(block.markdown, coords)
      if (!inserted) {
        const next = editor.content.trim()
          ? `${editor.content.trimEnd()}\n\n${block.markdown}\n`
          : `${block.markdown}\n`
        editor.setContent(next)
      }
      flashNotice(trf('已植入「{0}」', [label]))
      toast.success(trf('已将「{0}」移入笔记，可直接微调', [label]))
    },
    [defaultNoteTitle, editor, flashNotice],
  )

  // Consume one-click "移入笔记" payloads forwarded from CoachPage
  useEffect(() => {
    if (!pendingBlock || !editor.loaded) return
    if (pendingBlock.nonce === lastConsumedNonceRef.current) return
    lastConsumedNonceRef.current = pendingBlock.nonce
    void insertBlockIntoActiveOrNewNote(pendingBlock.block).finally(() => {
      onPendingBlockConsumed?.()
    })
  }, [editor.loaded, insertBlockIntoActiveOrNewNote, onPendingBlockConsumed, pendingBlock])

  const uploadForEditor = useCallback(async (file: File): Promise<MarkdownLiveEditorImageResult | null> => {
    const r = await uploadImage(file)
    return r ? { url: r.url, markdown: r.markdown, alt: r.original_name || file.name } : null
  }, [])

  const handleCreateFreshNote = async () => {
    const created = await editor.createNote({
      title: (defaultNoteTitle || tr('新笔记')).slice(0, 120),
      content: '',
      note_type: 'general',
      tags: [],
    })
    editor.openCreated(created)
    setPickerOpen(false)
    window.setTimeout(() => mdEditorRef.current?.focus(), 60)
  }

  const handlePanelDragEnter = (e: DragEvent<HTMLElement>) => {
    if (!hasChatBlockDragData(e.dataTransfer)) return
    dragDepthRef.current += 1
    setDragOver(true)
  }

  const handlePanelDragOver = (e: DragEvent<HTMLElement>) => {
    if (!hasChatBlockDragData(e.dataTransfer)) return
    e.preventDefault()
    e.dataTransfer.dropEffect = 'copy'
    if (!dragOver) setDragOver(true)
  }

  const handlePanelDragLeave = () => {
    dragDepthRef.current = Math.max(0, dragDepthRef.current - 1)
    if (dragDepthRef.current === 0) setDragOver(false)
  }

  const handlePanelDrop = (e: DragEvent<HTMLElement>) => {
    dragDepthRef.current = 0
    setDragOver(false)
    if (e.defaultPrevented) return
    const block = readChatBlockDragData(e.dataTransfer)
    if (!block) return
    e.preventDefault()
    clearChatBlockDragState()
    void insertBlockIntoActiveOrNewNote(block, { left: e.clientX, top: e.clientY })
  }

  const filteredNotes = useMemo(() => {
    const q = pickerQuery.trim().toLowerCase()
    if (!q) return editor.notes.slice(0, 24)
    return editor.notes
      .filter(n => `${n.title}\n${(n.tags ?? []).join(' ')}`.toLowerCase().includes(q))
      .slice(0, 24)
  }, [editor.notes, pickerQuery])

  const statusText =
    editor.status === 'saving'
      ? tr('保存中…')
      : editor.status === 'error'
        ? tr('保存失败')
        : editor.status === 'dirty'
          ? tr('待保存')
          : tr('已自动保存')

  return (
    <aside
      className={s.panel}
      data-side={side}
      data-drop-active={dragOver ? 'true' : undefined}
      aria-label={tr('分栏笔记工作区')}
      onDragEnter={handlePanelDragEnter}
      onDragOver={handlePanelDragOver}
      onDragLeave={handlePanelDragLeave}
      onDrop={handlePanelDrop}
    >
      <div
        className={s.resizeHandle}
        data-side={side}
        role="separator"
        aria-orientation="vertical"
        aria-label={tr('拖动调整笔记栏宽度')}
        onPointerDown={e => {
          e.preventDefault()
          onResizeStart(e.clientX)
        }}
      />

      <header className={s.header}>
        <div className={s.headerLeft}>
          <Popover
            open={pickerOpen}
            onOpenChange={setPickerOpen}
            align="start"
            trigger={
              <button type="button" className={s.pickerBtn} title={tr('切换或搜索笔记')}>
                <FileText size={14} aria-hidden />
                <span className={s.pickerLabel}>
                  {editor.active ? (editor.title || tr('无标题笔记')) : tr('选择笔记')}
                </span>
                <ChevronDown size={13} aria-hidden />
              </button>
            }
          >
            <div className={s.pickerPop}>
              <div className={s.pickerSearchRow}>
                <Search size={13} aria-hidden />
                <input
                  type="text"
                  className={s.pickerSearch}
                  placeholder={tr('搜索笔记标题或标签…')}
                  value={pickerQuery}
                  onChange={e => setPickerQuery(e.target.value)}
                />
              </div>
              <div className={s.pickerList}>
                {filteredNotes.length === 0 ? (
                  <p className={s.pickerEmpty}>{tr('没有找到匹配的笔记')}</p>
                ) : (
                  filteredNotes.map(n => {
                    const active = editor.active?._localId === n._localId
                    return (
                      <button
                        key={n._localId}
                        type="button"
                        className={s.pickerItem}
                        data-active={active ? 'true' : undefined}
                        onClick={() => {
                          editor.open(n)
                          setPickerOpen(false)
                        }}
                      >
                        <span className={s.pickerItemTitle}>{n.title || tr('无标题笔记')}</span>
                        {active && <Check size={13} aria-hidden />}
                      </button>
                    )
                  })
                )}
              </div>
              <div className={s.pickerFooter}>
                <Button size="sm" variant="ghost" icon={<Plus />} onClick={() => void handleCreateFreshNote()}>
                  {tr('新建笔记')}
                </Button>
              </div>
            </div>
          </Popover>
        </div>

        <div className={s.headerActions}>
          <IconButton label={tr('新建笔记')} size="sm" onClick={() => void handleCreateFreshNote()}>
            <Plus />
          </IconButton>
          <IconButton
            label={side === 'right' ? tr('切换到左侧笔记栏') : tr('切换到右侧笔记栏')}
            size="sm"
            onClick={onToggleSide}
          >
            <ArrowLeftRight />
          </IconButton>
          <IconButton
            label={tr('在完整笔记页打开')}
            size="sm"
            onClick={() => onOpenFullNotes(editor.active?._serverId ?? editor.active?._localId ?? null)}
          >
            <ExternalLink />
          </IconButton>
          <IconButton label={tr('收起分栏笔记')} size="sm" onClick={onClose}>
            <X />
          </IconButton>
        </div>
      </header>

      {dragOver && (
        <div className={s.dropBanner} role="status">
          <Sparkles size={14} aria-hidden />
          <span>{tr('松手即可将图表、表格或卡片直接植入笔记')}</span>
        </div>
      )}

      {!dragOver && dropNotice && (
        <div className={s.dropToast} role="status">
          <Check size={13} aria-hidden />
          <span>{dropNotice}</span>
        </div>
      )}

      {editor.active ? (
        <div className={s.editorBody}>
          <div className={s.metaRow}>
            <input
              type="text"
              className={s.titleInput}
              placeholder={tr('输入笔记标题…')}
              aria-label={tr('笔记标题')}
              value={editor.title}
              onChange={e => editor.setTitle(e.target.value)}
            />
            <span className={s.statusPill} data-status={editor.status}>
              {statusText}
            </span>
          </div>

          <div className={`${s.mdHost} mx-md`}>
            <MarkdownLiveEditor
              key={editor.active._localId}
              ref={mdEditorRef}
              value={editor.content}
              onChange={editor.setContent}
              onUploadImage={uploadForEditor}
              onBlockDropped={block => {
                const label = blockDisplayLabel(block)
                flashNotice(trf('已植入「{0}」', [label]))
                toast.success(trf('已将「{0}」移入笔记，可直接微调', [label]))
              }}
              placeholder={tr('直接写作，或从聊天中拖拽思维导图、流程图、表格、图片到此处…')}
              height="100%"
            />
          </div>
        </div>
      ) : (
        <div className={s.emptyState}>
          <div className={s.emptyIcon} aria-hidden>
            <NotebookPen size={22} strokeWidth={1.5} />
          </div>
          <h3>{tr('双栏协作笔记')}</h3>
          <p>{tr('可直接拖拽聊天中的思维导图、流程图、表格、卡片或图片到这里，立即在笔记中继续微调。')}</p>
          <Button size="sm" variant="primary" icon={<Plus />} onClick={() => void handleCreateFreshNote()}>
            {tr('新建一篇笔记')}
          </Button>
        </div>
      )}
    </aside>
  )
}
