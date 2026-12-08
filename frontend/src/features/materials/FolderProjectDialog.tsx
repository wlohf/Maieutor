import { useEffect, useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { FolderKanban, RefreshCw } from 'lucide-react'
import { tr, trf } from '../../i18n'
import {
  assignFolderOnceToProject,
  updateProjectFolders,
  type ChatProject,
} from '../../services/conversationApi'
import { getApiErrorMessage } from '../../services/apiClient'
import { qk } from '../../app/queryClient'
import { Button, Dialog, Segmented, toast } from '../../ui'
import s from './materials.module.css'

export function FolderProjectDialog({
  folderPath,
  fileCount,
  projects,
  onClose,
}: {
  folderPath: string | null
  fileCount: number
  projects: ChatProject[]
  onClose: () => void
}) {
  const qc = useQueryClient()
  const [mode, setMode] = useState<'dynamic' | 'once'>('dynamic')
  const [selectedProjectIds, setSelectedProjectIds] = useState<number[]>([])
  const [detachRemoved, setDetachRemoved] = useState(false)
  const [saving, setSaving] = useState(false)

  const initialBoundIds = useMemo(() => {
    if (!folderPath) return []
    return projects
      .filter(p => (p.folder_paths ?? []).includes(folderPath))
      .map(p => p.id)
  }, [folderPath, projects])

  useEffect(() => {
    if (!folderPath) return
    setMode('dynamic')
    setSelectedProjectIds(initialBoundIds)
    setDetachRemoved(false)
  }, [folderPath, initialBoundIds])

  const hasRemovedDynamic = useMemo(
    () => mode === 'dynamic' && initialBoundIds.some(id => !selectedProjectIds.includes(id)),
    [initialBoundIds, mode, selectedProjectIds],
  )

  const toggleProject = (pid: number, checked: boolean) => {
    setSelectedProjectIds(prev => {
      const set = new Set(prev)
      if (checked) set.add(pid)
      else set.delete(pid)
      return [...set]
    })
  }

  const handleSave = async () => {
    if (!folderPath || saving) return
    setSaving(true)
    try {
      let totalAdded = 0
      let totalRemoved = 0
      if (mode === 'dynamic') {
        const toBind = selectedProjectIds.filter(id => !initialBoundIds.includes(id))
        const toUnbind = initialBoundIds.filter(id => !selectedProjectIds.includes(id))
        // Also refresh already-bound projects in case new files need syncing.
        const toKeep = selectedProjectIds.filter(id => initialBoundIds.includes(id))

        for (const pid of [...toBind, ...toKeep]) {
          const res = await updateProjectFolders(pid, { add_folders: [folderPath] })
          totalAdded += res.added_materials
        }
        for (const pid of toUnbind) {
          const res = await updateProjectFolders(pid, {
            remove_folders: [folderPath],
            detach_removed_materials: detachRemoved,
          })
          totalRemoved += res.removed_materials
        }
        await Promise.all([
          qc.invalidateQueries({ queryKey: qk.projects }),
          qc.invalidateQueries({ queryKey: ['project-folders'] }),
          qc.invalidateQueries({ queryKey: qk.materials }),
        ])
        toast.success(
          totalRemoved > 0
            ? trf('已更新文件夹动态绑定（新关联 {0} 份，移出 {1} 份）', [totalAdded, totalRemoved])
            : trf('已启用文件夹动态绑定（同步 {0} 份新关联，后续新增文件将自动归入）', [totalAdded]),
        )
      } else {
        if (selectedProjectIds.length === 0) {
          toast.info(tr('请至少选择一个目标项目'))
          setSaving(false)
          return
        }
        for (const pid of selectedProjectIds) {
          const res = await assignFolderOnceToProject(pid, folderPath, true)
          totalAdded += res.added_materials
        }
        await Promise.all([
          qc.invalidateQueries({ queryKey: qk.projects }),
          qc.invalidateQueries({ queryKey: qk.materials }),
        ])
        toast.success(trf('已一次性将文件夹内资料加入所选项目（新关联 {0} 份）', [totalAdded]))
      }
      onClose()
    } catch (error) {
      toast.error(getApiErrorMessage(error, tr('保存文件夹项目关联失败')))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Dialog
      open={Boolean(folderPath)}
      onOpenChange={open => {
        if (!open && !saving) onClose()
      }}
      width={36}
      title={folderPath ? trf('将文件夹「{0}」关联到项目', [folderPath]) : tr('文件夹关联项目')}
      description={trf('当前文件夹含 {0} 份资料（包含子文件夹）。可选择动态自动同步或仅一次性批量加入。', [fileCount])}
      footer={
        <>
          <Button variant="ghost" disabled={saving} onClick={onClose}>
            {tr('取消')}
          </Button>
          <Button
            variant="primary"
            loading={saving}
            disabled={projects.length === 0 || (mode === 'once' && selectedProjectIds.length === 0)}
            onClick={() => void handleSave()}
          >
            {mode === 'dynamic' ? tr('保存动态绑定') : tr('一次性加入所选项目')}
          </Button>
        </>
      }
    >
      <div className={s.folderProjectBody}>
        <Segmented
          size="sm"
          ariaLabel={tr('文件夹关联模式')}
          value={mode}
          onChange={next => {
            setMode(next)
            setSelectedProjectIds(next === 'dynamic' ? initialBoundIds : [])
          }}
          options={[
            { value: 'dynamic', label: tr('动态绑定（推荐 · 含后续新增）') },
            { value: 'once', label: tr('仅一次性加入当前文件') },
          ]}
        />

        <p className={s.folderProjectHint}>
          {mode === 'dynamic'
            ? tr('开启后，该文件夹（含子文件夹）中当前全部资料都会立刻加入所选项目；今后你再往此文件夹上传、新建或移入文件，也会自动默认归入这些项目。')
            : tr('仅把该文件夹下当前已有的资料一次性批量加入所选项目；今后新增到该文件夹的文件不会自动归入。')}
        </p>

        {projects.length === 0 ? (
          <p className={s.folderProjectEmpty}>
            {tr('你还没有创建项目。请先在教练页左侧新建一个项目，再回来关联文件夹。')}
          </p>
        ) : (
          <div className={s.folderProjectList} role="group" aria-label={tr('选择关联项目')}>
            {projects.map(p => {
              const checked = selectedProjectIds.includes(p.id)
              const alreadyBound = initialBoundIds.includes(p.id)
              return (
                <label
                  key={p.id}
                  className={s.folderProjectRow}
                  data-checked={checked ? 'true' : undefined}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={e => toggleProject(p.id, e.target.checked)}
                  />
                  <span className={s.folderProjectDot} style={{ backgroundColor: p.color }} aria-hidden />
                  <span className={s.folderProjectName}>{p.name}</span>
                  {alreadyBound && (
                    <span className={s.folderProjectSyncPill}>
                      <RefreshCw size={10} aria-hidden />
                      <span>{tr('已动态绑定')}</span>
                    </span>
                  )}
                </label>
              )
            })}
          </div>
        )}

        {hasRemovedDynamic && (
          <label className={s.folderProjectDetach}>
            <input
              type="checkbox"
              checked={detachRemoved}
              onChange={e => setDetachRemoved(e.target.checked)}
            />
            <span>{tr('取消动态绑定时，同时把该文件夹下现有资料移出已取消的项目')}</span>
          </label>
        )}

        <div className={s.folderProjectFootNote}>
          <FolderKanban size={13} aria-hidden />
          <span>{tr('单个文件夹可同时关联多个项目；资料仍保留在资料库中。')}</span>
        </div>
      </div>
    </Dialog>
  )
}
