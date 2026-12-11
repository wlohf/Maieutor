import { useState, type DragEvent } from 'react'
import {
  ChevronRight,
  Copy,
  FolderInput,
  FolderPlus,
  MoreHorizontal,
  Pencil,
  Plus,
  Trash2,
} from 'lucide-react'
import { tr } from '../../i18n'
import type { OfflineNoteItem } from '../../hooks/useOfflineNotes'
import { getDesktopBridge } from '../../services/desktopBridge'
import { Menu, toast, type MenuEntry } from '../../ui'
import { buildNoteTree, type MaterialTreeNode } from './folderDrop'
import s from './materials.module.css'

export interface NoteTreeSectionProps {
  notes: OfflineNoteItem[]
  customFolders: string[]
  expandedFolders: Set<string>
  selectedLocalId: string | null
  onToggleFolder: (path: string) => void
  onSelectNote: (note: OfflineNoteItem) => void
  onCreateNoteInFolder: (folderPath: string) => void
  onCreateSubfolder: (parentPath: string) => void
  onRenameFolder: (folderPath: string) => void
  onMoveFolder: (folderPath: string) => void
  onDeleteFolder: (node: MaterialTreeNode<OfflineNoteItem>) => void
  onMoveNoteToFolder: (note: OfflineNoteItem, targetFolderPath: string) => void
  onRenameNote: (note: OfflineNoteItem) => void
  onRequestMoveNote: (note: OfflineNoteItem) => void
  onDeleteNote: (note: OfflineNoteItem) => void
  ariaLabel?: string
}

export function NoteTreeSection({
  notes,
  customFolders,
  expandedFolders,
  selectedLocalId,
  onToggleFolder,
  onSelectNote,
  onCreateNoteInFolder,
  onCreateSubfolder,
  onRenameFolder,
  onMoveFolder,
  onDeleteFolder,
  onMoveNoteToFolder,
  onRenameNote,
  onRequestMoveNote,
  onDeleteNote,
  ariaLabel = '个人笔记目录树',
}: NoteTreeSectionProps) {
  const [draggingNoteId, setDraggingNoteId] = useState<string | null>(null)
  const [dropFolderPath, setDropFolderPath] = useState<string | null>(null)

  const tree = buildNoteTree(notes, customFolders)
  const noteById = new Map(notes.map(n => [n._localId, n]))

  const handleDropToFolder = (targetFolder: string) => {
    const id = draggingNoteId
    setDraggingNoteId(null)
    setDropFolderPath(null)
    if (!id) return
    const target = noteById.get(id)
    if (!target) return
    if ((target.folder_path ?? '') === targetFolder) return
    onMoveNoteToFolder(target, targetFolder)
  }

  return (
    <div className={s.treeWrap}>
      {draggingNoteId !== null && (
        <div
          className={s.treeRootDrop}
          data-drop={dropFolderPath === '' || undefined}
          onDragOver={e => {
            e.preventDefault()
            setDropFolderPath('')
          }}
          onDragLeave={() => setDropFolderPath(null)}
          onDrop={e => {
            e.preventDefault()
            e.stopPropagation()
            handleDropToFolder('')
          }}
        >
          拖到这里移出文件夹（放到根目录）
        </div>
      )}

      <ul className={s.treeRoot} aria-label={ariaLabel}>
        {tree.folders.map(node => (
          <NoteTreeBranch
            key={node.path}
            node={node}
            expandedFolders={expandedFolders}
            selectedLocalId={selectedLocalId}
            draggingNoteId={draggingNoteId}
            dropFolderPath={dropFolderPath}
            onToggleFolder={onToggleFolder}
            onSelectNote={onSelectNote}
            onCreateNoteInFolder={onCreateNoteInFolder}
            onCreateSubfolder={onCreateSubfolder}
            onRenameFolder={onRenameFolder}
            onMoveFolder={onMoveFolder}
            onDeleteFolder={onDeleteFolder}
            onRenameNote={onRenameNote}
            onRequestMoveNote={onRequestMoveNote}
            onDeleteNote={onDeleteNote}
            onDragStartNote={(noteId, e) => {
              setDraggingNoteId(noteId)
              e.dataTransfer.effectAllowed = 'move'
              e.dataTransfer.setData('text/plain', `note:${noteId}`)
            }}
            onDragEndNote={() => {
              setDraggingNoteId(null)
              setDropFolderPath(null)
            }}
            onDragOverFolder={path => {
              if (draggingNoteId !== null) setDropFolderPath(path)
            }}
            onDragLeaveFolder={path => {
              if (dropFolderPath === path) setDropFolderPath(null)
            }}
            onDropOnFolder={handleDropToFolder}
          />
        ))}

        {tree.files.map(note => (
          <NoteTreeFileRow
            key={note._localId}
            note={note}
            current={selectedLocalId === note._localId}
            dragging={draggingNoteId === note._localId}
            onOpen={() => onSelectNote(note)}
            onRename={() => onRenameNote(note)}
            onMove={() => onRequestMoveNote(note)}
            onDelete={() => onDeleteNote(note)}
            onDragStart={e => {
              setDraggingNoteId(note._localId)
              e.dataTransfer.effectAllowed = 'move'
              e.dataTransfer.setData('text/plain', `note:${note._localId}`)
            }}
            onDragEnd={() => {
              setDraggingNoteId(null)
              setDropFolderPath(null)
            }}
          />
        ))}
      </ul>
    </div>
  )
}

function NoteTreeBranch({
  node,
  expandedFolders,
  selectedLocalId,
  draggingNoteId,
  dropFolderPath,
  onToggleFolder,
  onSelectNote,
  onCreateNoteInFolder,
  onCreateSubfolder,
  onRenameFolder,
  onMoveFolder,
  onDeleteFolder,
  onRenameNote,
  onRequestMoveNote,
  onDeleteNote,
  onDragStartNote,
  onDragEndNote,
  onDragOverFolder,
  onDragLeaveFolder,
  onDropOnFolder,
}: {
  node: MaterialTreeNode<OfflineNoteItem>
  expandedFolders: Set<string>
  selectedLocalId: string | null
  draggingNoteId: string | null
  dropFolderPath: string | null
  onToggleFolder: (path: string) => void
  onSelectNote: (note: OfflineNoteItem) => void
  onCreateNoteInFolder: (folderPath: string) => void
  onCreateSubfolder: (parentPath: string) => void
  onRenameFolder: (folderPath: string) => void
  onMoveFolder: (folderPath: string) => void
  onDeleteFolder: (node: MaterialTreeNode<OfflineNoteItem>) => void
  onRenameNote: (note: OfflineNoteItem) => void
  onRequestMoveNote: (note: OfflineNoteItem) => void
  onDeleteNote: (note: OfflineNoteItem) => void
  onDragStartNote: (noteId: string, e: DragEvent<HTMLLIElement>) => void
  onDragEndNote: () => void
  onDragOverFolder: (path: string) => void
  onDragLeaveFolder: (path: string) => void
  onDropOnFolder: (path: string) => void
}) {
  const expanded = expandedFolders.has(node.path)
  return (
    <li className={s.treeBranch}>
      <div
        className={s.treeFolderRow}
        data-drop={dropFolderPath === node.path || undefined}
        onDragOver={e => {
          if (draggingNoteId === null) return
          e.preventDefault()
          e.stopPropagation()
          onDragOverFolder(node.path)
        }}
        onDragLeave={() => onDragLeaveFolder(node.path)}
        onDrop={e => {
          if (draggingNoteId === null) return
          e.preventDefault()
          e.stopPropagation()
          onDropOnFolder(node.path)
        }}
      >
        <button
          type="button"
          className={s.treeFolderBtn}
          aria-expanded={expanded}
          title={node.path}
          onClick={() => onToggleFolder(node.path)}
        >
          <ChevronRight
            size={14}
            className={s.treeChevron}
            data-expanded={expanded || undefined}
            aria-hidden="true"
          />
          <span className={s.treeFolderName}>{node.name}</span>
          <span className={s.treeCount}>{node.totalCount}</span>
        </button>

        <span className={s.treeRowActions}>
          <button
            type="button"
            className={s.treeRowActionBtn}
            aria-label={`在「${node.name}」下新建笔记`}
            title="新建笔记"
            onClick={e => {
              e.stopPropagation()
              onCreateNoteInFolder(node.path)
            }}
          >
            <Plus />
          </button>
          <Menu
            side="right"
            align="start"
            trigger={
              <button
                type="button"
                className={s.treeRowMore}
                aria-label={`管理笔记文件夹：${node.name}`}
              >
                <MoreHorizontal />
              </button>
            }
            items={[
              {
                key: 'new-note',
                label: '在此新建笔记',
                icon: <Plus />,
                onSelect: () => onCreateNoteInFolder(node.path),
              },
              {
                key: 'new-sub',
                label: '新建子文件夹',
                icon: <FolderPlus />,
                onSelect: () => onCreateSubfolder(node.path),
              },
              {
                key: 'rename',
                label: '重命名文件夹',
                icon: <Pencil />,
                onSelect: () => onRenameFolder(node.path),
              },
              {
                key: 'move',
                label: '移动文件夹',
                icon: <FolderInput />,
                onSelect: () => onMoveFolder(node.path),
              },
              { key: 'sep', type: 'separator' },
              {
                key: 'delete',
                label: '删除文件夹',
                icon: <Trash2 />,
                tone: 'danger',
                onSelect: () => onDeleteFolder(node),
              },
            ]}
          />
        </span>
      </div>

      {expanded && (
        <ul className={s.treeChildren}>
          {node.children.map(child => (
            <NoteTreeBranch
              key={child.path}
              node={child}
              expandedFolders={expandedFolders}
              selectedLocalId={selectedLocalId}
              draggingNoteId={draggingNoteId}
              dropFolderPath={dropFolderPath}
              onToggleFolder={onToggleFolder}
              onSelectNote={onSelectNote}
              onCreateNoteInFolder={onCreateNoteInFolder}
              onCreateSubfolder={onCreateSubfolder}
              onRenameFolder={onRenameFolder}
              onMoveFolder={onMoveFolder}
              onDeleteFolder={onDeleteFolder}
              onRenameNote={onRenameNote}
              onRequestMoveNote={onRequestMoveNote}
              onDeleteNote={onDeleteNote}
              onDragStartNote={onDragStartNote}
              onDragEndNote={onDragEndNote}
              onDragOverFolder={onDragOverFolder}
              onDragLeaveFolder={onDragLeaveFolder}
              onDropOnFolder={onDropOnFolder}
            />
          ))}
          {node.files.map(note => (
            <NoteTreeFileRow
              key={note._localId}
              note={note}
              current={selectedLocalId === note._localId}
              dragging={draggingNoteId === note._localId}
              onOpen={() => onSelectNote(note)}
              onRename={() => onRenameNote(note)}
              onMove={() => onRequestMoveNote(note)}
              onDelete={() => onDeleteNote(note)}
              onDragStart={e => onDragStartNote(note._localId, e)}
              onDragEnd={onDragEndNote}
            />
          ))}
          {node.children.length === 0 && node.files.length === 0 && (
            <li className={s.treeEmptyHint}>空文件夹，可拖入笔记或点右侧 + 新建</li>
          )}
        </ul>
      )}
    </li>
  )
}

function NoteTreeFileRow({
  note,
  current,
  dragging,
  onOpen,
  onRename,
  onMove,
  onDelete,
  onDragStart,
  onDragEnd,
}: {
  note: OfflineNoteItem
  current: boolean
  dragging: boolean
  onOpen: () => void
  onRename: () => void
  onMove: () => void
  onDelete: () => void
  onDragStart: (e: DragEvent<HTMLLIElement>) => void
  onDragEnd: () => void
}) {
  const title = note.title?.trim() || '未命名笔记'
  const desktop = getDesktopBridge()
  const virtualPath = note.folder_path ? `${note.folder_path} / ${title}` : title
  const menuItems: MenuEntry[] = [
    {
      key: 'rename',
      label: '重命名',
      icon: <Pencil />,
      onSelect: onRename,
    },
    {
      key: 'move',
      label: '移动到文件夹',
      icon: <FolderInput />,
      onSelect: onMove,
    },
    ...(desktop
      ? [
          {
            key: 'copy-path',
            label: tr('复制路径'),
            icon: <Copy />,
            onSelect: () => {
              void navigator.clipboard
                ?.writeText(virtualPath)
                .then(() => toast.success(tr('已复制路径')))
                .catch(() => toast.error(tr('复制路径失败')))
            },
          } as MenuEntry,
        ]
      : []),
    { key: 'sep', type: 'separator' },
    {
      key: 'delete',
      label: '删除笔记',
      icon: <Trash2 />,
      tone: 'danger',
      onSelect: onDelete,
    },
  ]
  return (
    <li
      className={s.treeFileRow}
      draggable
      data-dragging={dragging || undefined}
      onDragStart={onDragStart}
      onDragEnd={onDragEnd}
    >
      <button
        type="button"
        className={s.treeFileBtn}
        aria-current={current || undefined}
        title={title}
        onClick={onOpen}
      >
        {note._syncStatus !== 'synced' && (
          <i className={s.treeStatusDot} data-tone="ink" aria-label="等待同步" />
        )}
        <span className={s.treeFileTitle}>{title}</span>
      </button>
      <span className={s.treeRowActions}>
        <Menu
          side="right"
          align="start"
          trigger={
            <button
              type="button"
              className={s.treeRowMore}
              aria-label={`管理笔记：${title}`}
            >
              <MoreHorizontal />
            </button>
          }
          items={menuItems}
        />
      </span>
    </li>
  )
}
