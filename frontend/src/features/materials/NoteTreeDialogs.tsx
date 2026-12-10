import { useState } from 'react'
import { Folder, Library } from 'lucide-react'
import type { OfflineNoteItem } from '../../hooks/useOfflineNotes'
import { Button, Confirm, Dialog, Input } from '../../ui'
import { FOLDER_SEP, normalizeFolderPath, type MaterialTreeNode } from './folderDrop'
import s from './materials.module.css'

export interface NoteTreeDialogsProps {
  allFolders: string[]

  newFolderOpen: boolean
  newFolderParent: string
  newFolderName: string
  onNewFolderNameChange: (v: string) => void
  onCloseNewFolder: () => void
  onSubmitNewFolder: () => void

  renamingNote: OfflineNoteItem | null
  renameNoteTitle: string
  onRenameNoteTitleChange: (v: string) => void
  onCloseRenameNote: () => void
  onSubmitRenameNote: () => Promise<void> | void

  movingNote: OfflineNoteItem | null
  onCloseMoveNote: () => void
  onMoveNoteToFolder: (note: OfflineNoteItem, targetFolder: string) => Promise<void> | void
  onAddCustomFolder: (folderPath: string) => void

  deletingNote: OfflineNoteItem | null
  onCloseDeleteNote: () => void
  onConfirmDeleteNote: (note: OfflineNoteItem) => Promise<void> | void

  renamingFolder: string | null
  renameFolderName: string
  onRenameFolderNameChange: (v: string) => void
  onCloseRenameFolder: () => void
  onSubmitRenameFolder: () => Promise<void> | void

  movingFolder: string | null
  onCloseMoveFolder: () => void
  onSubmitMoveFolder: (targetParent: string) => Promise<void> | void

  deletingFolder: MaterialTreeNode<OfflineNoteItem> | null
  onCloseDeleteFolder: () => void
  onConfirmDeleteFolder: (node: MaterialTreeNode<OfflineNoteItem>) => Promise<void> | void
}

export function NoteTreeDialogs({
  allFolders,
  newFolderOpen,
  newFolderParent,
  newFolderName,
  onNewFolderNameChange,
  onCloseNewFolder,
  onSubmitNewFolder,
  renamingNote,
  renameNoteTitle,
  onRenameNoteTitleChange,
  onCloseRenameNote,
  onSubmitRenameNote,
  movingNote,
  onCloseMoveNote,
  onMoveNoteToFolder,
  onAddCustomFolder,
  deletingNote,
  onCloseDeleteNote,
  onConfirmDeleteNote,
  renamingFolder,
  renameFolderName,
  onRenameFolderNameChange,
  onCloseRenameFolder,
  onSubmitRenameFolder,
  movingFolder,
  onCloseMoveFolder,
  onSubmitMoveFolder,
  deletingFolder,
  onCloseDeleteFolder,
  onConfirmDeleteFolder,
}: NoteTreeDialogsProps) {
  const [moveNoteCustom, setMoveNoteCustom] = useState('')
  const [moveFolderCustom, setMoveFolderCustom] = useState('')

  return (
    <>
      <Dialog
        open={newFolderOpen}
        onOpenChange={open => {
          if (!open) onCloseNewFolder()
        }}
        title={newFolderParent ? `在「${newFolderParent}」下新建文件夹` : '新建笔记文件夹'}
        width={28}
        footer={
          <>
            <Button variant="ghost" onClick={onCloseNewFolder}>
              取消
            </Button>
            <Button variant="primary" disabled={!normalizeFolderPath(newFolderName)} onClick={onSubmitNewFolder}>
              创建文件夹
            </Button>
          </>
        }
      >
        <Input
          autoFocus
          placeholder="例如：Agent工程 / 第3章复盘"
          aria-label="笔记文件夹名称"
          value={newFolderName}
          onChange={e => onNewFolderNameChange(e.target.value)}
          onKeyDown={e => {
            if (e.key === 'Enter') onSubmitNewFolder()
          }}
        />
      </Dialog>

      <Dialog
        open={Boolean(renamingNote)}
        onOpenChange={open => {
          if (!open) onCloseRenameNote()
        }}
        title="重命名笔记"
        width={28}
        footer={
          <>
            <Button variant="ghost" onClick={onCloseRenameNote}>
              取消
            </Button>
            <Button variant="primary" disabled={!renameNoteTitle.trim()} onClick={() => void onSubmitRenameNote()}>
              保存名称
            </Button>
          </>
        }
      >
        <Input
          autoFocus
          placeholder="输入新名称"
          aria-label="笔记名称"
          value={renameNoteTitle}
          onChange={e => onRenameNoteTitleChange(e.target.value)}
          onKeyDown={e => {
            if (e.key === 'Enter' && renameNoteTitle.trim()) void onSubmitRenameNote()
          }}
        />
      </Dialog>

      <Dialog
        open={Boolean(movingNote)}
        onOpenChange={open => {
          if (!open) {
            onCloseMoveNote()
            setMoveNoteCustom('')
          }
        }}
        title="移动到文件夹"
        description={movingNote ? (movingNote.title?.trim() || '未命名笔记') : '选择目标文件夹，或输入新文件夹名称。'}
      >
        {movingNote && (
          <div className={s.moveDialogBody}>
            <div className={s.moveFolderList}>
              <button
                type="button"
                className={s.moveFolderOption}
                disabled={!(movingNote.folder_path ?? '')}
                onClick={() => {
                  void onMoveNoteToFolder(movingNote, '')
                  onCloseMoveNote()
                  setMoveNoteCustom('')
                }}
              >
                <Library size={14} aria-hidden="true" />
                <span>笔记根目录（顶层）</span>
              </button>
              {allFolders.map(folderPath => (
                <button
                  key={folderPath}
                  type="button"
                  className={s.moveFolderOption}
                  disabled={(movingNote.folder_path ?? '') === folderPath}
                  onClick={() => {
                    void onMoveNoteToFolder(movingNote, folderPath)
                    onCloseMoveNote()
                    setMoveNoteCustom('')
                  }}
                >
                  <Folder size={14} aria-hidden="true" />
                  <span>{folderPath}</span>
                </button>
              ))}
            </div>
            <div className={s.moveNewRow}>
              <Input
                size="sm"
                placeholder="或输入新文件夹名（支持 / 分层）"
                aria-label="新笔记文件夹路径"
                value={moveNoteCustom}
                onChange={e => setMoveNoteCustom(e.target.value)}
                onKeyDown={e => {
                  if (e.key !== 'Enter') return
                  const clean = normalizeFolderPath(moveNoteCustom)
                  if (!clean) return
                  onAddCustomFolder(clean)
                  void onMoveNoteToFolder(movingNote, clean)
                  onCloseMoveNote()
                  setMoveNoteCustom('')
                }}
              />
              <Button
                size="sm"
                variant="secondary"
                disabled={!normalizeFolderPath(moveNoteCustom)}
                onClick={() => {
                  const clean = normalizeFolderPath(moveNoteCustom)
                  if (!clean) return
                  onAddCustomFolder(clean)
                  void onMoveNoteToFolder(movingNote, clean)
                  onCloseMoveNote()
                  setMoveNoteCustom('')
                }}
              >
                新建并移入
              </Button>
            </div>
          </div>
        )}
      </Dialog>

      <Dialog
        open={Boolean(renamingFolder)}
        onOpenChange={open => {
          if (!open) onCloseRenameFolder()
        }}
        title="重命名文件夹"
        width={28}
        footer={
          <>
            <Button variant="ghost" onClick={onCloseRenameFolder}>
              取消
            </Button>
            <Button variant="primary" disabled={!normalizeFolderPath(renameFolderName)} onClick={() => void onSubmitRenameFolder()}>
              保存名称
            </Button>
          </>
        }
      >
        <Input
          autoFocus
          placeholder="输入新文件夹名"
          aria-label="新笔记文件夹名称"
          value={renameFolderName}
          onChange={e => onRenameFolderNameChange(e.target.value)}
          onKeyDown={e => {
            if (e.key === 'Enter') void onSubmitRenameFolder()
          }}
        />
      </Dialog>

      <Dialog
        open={Boolean(movingFolder)}
        onOpenChange={open => {
          if (!open) {
            onCloseMoveFolder()
            setMoveFolderCustom('')
          }
        }}
        title="移动文件夹"
        description={movingFolder ? `选择「${movingFolder}」的新父文件夹` : undefined}
      >
        {movingFolder && (() => {
          const segs = movingFolder.split(FOLDER_SEP).filter(Boolean)
          const currentParent = segs.slice(0, -1).join(FOLDER_SEP)
          const validTargets = allFolders.filter(
            p => p !== movingFolder && !p.startsWith(`${movingFolder}${FOLDER_SEP}`),
          )
          return (
            <div className={s.moveDialogBody}>
              <div className={s.moveFolderList}>
                <button
                  type="button"
                  className={s.moveFolderOption}
                  disabled={currentParent === ''}
                  onClick={() => {
                    void onSubmitMoveFolder('')
                    setMoveFolderCustom('')
                  }}
                >
                  <Library size={14} aria-hidden="true" />
                  <span>笔记根目录（顶层）</span>
                </button>
                {validTargets.map(folderPath => (
                  <button
                    key={folderPath}
                    type="button"
                    className={s.moveFolderOption}
                    disabled={folderPath === currentParent}
                    onClick={() => {
                      void onSubmitMoveFolder(folderPath)
                      setMoveFolderCustom('')
                    }}
                  >
                    <Folder size={14} aria-hidden="true" />
                    <span>{folderPath}</span>
                  </button>
                ))}
              </div>
              <div className={s.moveNewRow}>
                <Input
                  size="sm"
                  placeholder="或输入新目标父文件夹名"
                  aria-label="新父文件夹路径"
                  value={moveFolderCustom}
                  onChange={e => setMoveFolderCustom(e.target.value)}
                  onKeyDown={e => {
                    if (e.key !== 'Enter') return
                    const clean = normalizeFolderPath(moveFolderCustom)
                    if (!clean) return
                    onAddCustomFolder(clean)
                    void onSubmitMoveFolder(clean)
                    setMoveFolderCustom('')
                  }}
                />
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={!normalizeFolderPath(moveFolderCustom)}
                  onClick={() => {
                    const clean = normalizeFolderPath(moveFolderCustom)
                    if (!clean) return
                    onAddCustomFolder(clean)
                    void onSubmitMoveFolder(clean)
                    setMoveFolderCustom('')
                  }}
                >
                  新建并移入
                </Button>
              </div>
            </div>
          )
        })()}
      </Dialog>

      <Confirm
        open={Boolean(deletingNote)}
        onOpenChange={open => {
          if (!open) onCloseDeleteNote()
        }}
        tone="danger"
        title="删除这条笔记？"
        description={
          deletingNote
            ? `「${deletingNote.title?.trim() || '未命名笔记'}」将被永久删除，无法恢复。`
            : ''
        }
        confirmLabel="删除"
        onConfirm={async () => {
          if (!deletingNote) return
          await onConfirmDeleteNote(deletingNote)
          onCloseDeleteNote()
        }}
      />

      <Confirm
        open={Boolean(deletingFolder)}
        onOpenChange={open => {
          if (!open) onCloseDeleteFolder()
        }}
        tone="danger"
        title="删除这个文件夹？"
        description={
          deletingFolder
            ? deletingFolder.totalCount > 0
              ? `文件夹「${deletingFolder.path}」及其中 ${deletingFolder.totalCount} 篇笔记将被一起删除，无法恢复。`
              : `将删除空文件夹「${deletingFolder.path}」。`
            : ''
        }
        confirmLabel="删除"
        onConfirm={async () => {
          if (!deletingFolder) return
          await onConfirmDeleteFolder(deletingFolder)
          onCloseDeleteFolder()
        }}
      />
    </>
  )
}
