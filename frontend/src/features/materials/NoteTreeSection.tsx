import { useState, type DragEvent } from 'react'
import {
  ChevronRight,
  FileText,
  Folder,
  FolderInput,
  FolderPlus,
  MoreHorizontal,
  Pencil,
  Plus,
  Trash2,
} from 'lucide-react'
import type { OfflineNoteItem } from '../../hooks/useOfflineNotes'
import { IconButton, Menu } from '../../ui'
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
  onRenameFolder?: (folderPath: string) => void
  onMoveNoteToFolder: (note: OfflineNoteItem, targetFolderPath: string) => void
  onRequestMoveNote?: (note: OfflineNoteItem) => void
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
  onMoveNoteToFolder,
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
          拖到这里移出文件夹（放到笔记根目录）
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
            onMove={onRequestMoveNote ? () => onRequestMoveNote(note) : undefined}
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
  onRenameFolder?: (folderPath: string) => void
  onRequestMoveNote?: (note: OfflineNoteItem) => void
  onDeleteNote: (note: OfflineNoteItem) => void
  onDragStartNote: (noteId: string, e: DragEvent<HTMLLIElement>) => void
  onDragEndNote: () => void
  onDragOverFolder: (path: string) => void
  onDragLeaveFolder: (path: string) => void
  onDropOnFolder: (path: string) => void
}) {
  const expanded = expandedFolders.has(node.path)
  const menuItems = [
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
    ...(onRenameFolder
      ? [
          {
            key: 'rename',
            label: '重命名文件夹',
            icon: <Pencil />,
            onSelect: () => onRenameFolder(node.path),
          },
        ]
      : []),
  ]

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
          className={s.treeFolderToggle}
          aria-expanded={expanded}
          title={node.path}
          onClick={() => onToggleFolder(node.path)}
        >
          <ChevronRight className={s.treeChevron} data-open={expanded || undefined} aria-hidden />
          <Folder className={s.treeFolderIcon} aria-hidden />
          <span className={s.treeFolderName}>{node.name}</span>
          <span className={s.treeFolderCount}>{node.totalCount}</span>
        </button>

        <span className={s.treeFolderActions}>
          <IconButton
            label={`在「${node.name}」下新建笔记`}
            size="sm"
            onClick={() => onCreateNoteInFolder(node.path)}
          >
            <Plus />
          </IconButton>
          <Menu
            trigger={
              <IconButton label={`管理笔记文件夹：${node.name}`} size="sm">
                <MoreHorizontal />
              </IconButton>
            }
            items={menuItems}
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
              onMove={onRequestMoveNote ? () => onRequestMoveNote(note) : undefined}
              onDelete={() => onDeleteNote(note)}
              onDragStart={e => onDragStartNote(note._localId, e)}
              onDragEnd={onDragEndNote}
            />
          ))}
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
  onMove,
  onDelete,
  onDragStart,
  onDragEnd,
}: {
  note: OfflineNoteItem
  current: boolean
  dragging: boolean
  onOpen: () => void
  onMove?: () => void
  onDelete: () => void
  onDragStart: (e: DragEvent<HTMLLIElement>) => void
  onDragEnd: () => void
}) {
  const title = note.title?.trim() || '未命名笔记'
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
        <FileText className={s.treeNoteGlyph} aria-hidden />
        <span className={s.treeFileTitle}>{title}</span>
        {note._syncStatus !== 'synced' && (
          <i className={s.treeStatusDot} data-tone="warning" aria-label="等待同步" />
        )}
      </button>
      <span className={s.treeFileActions}>
        <Menu
          trigger={
            <IconButton label={`管理笔记：${title}`} size="sm">
              <MoreHorizontal />
            </IconButton>
          }
          items={[
            ...(onMove
              ? [
                  {
                    key: 'move',
                    label: '移动到文件夹',
                    icon: <FolderInput />,
                    onSelect: onMove,
                  },
                ]
              : []),
            {
              key: 'delete',
              label: '删除笔记',
              icon: <Trash2 />,
              tone: 'danger' as const,
              onSelect: onDelete,
            },
          ]}
        />
      </span>
    </li>
  )
}
