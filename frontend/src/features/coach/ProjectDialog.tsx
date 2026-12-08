import { useEffect, useMemo, useRef, useState, type DragEvent } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Folder, Search, Upload, X } from 'lucide-react'
import { Button, Dialog, Input, toast } from '../../ui'
import {
  batchUpdateProjectMaterials,
  createProject,
  getProject,
  listProjectFolders,
  updateProject,
  updateProjectFolders,
  type ChatProject,
  type ProjectFolderSummary,
} from '../../services/conversationApi'
import { listMaterials, type MaterialItem } from '../../services/materialApi'
import {
  extractDroppedFilesWithMeta,
  MAX_DROPPED_FILES,
  parseMaterialPath,
  type CollectedUploadFile,
} from '../materials/folderDrop'
import { uploadCollectedToLibrary } from '../materials/projectUploadHelper'
import { qk } from '../../app/queryClient'
import s from './projectWorkspace.module.css'

export const PROJECT_COLORS = ['#1890ff', '#16a34a', '#e07a3e', '#8b5cf6', '#d9467d', '#64748b']

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : '操作失败，请稍后重试'
}

export function ProjectDialog({
  open,
  project,
  onOpenChange,
  onSaved,
}: {
  open: boolean
  project: ChatProject | null
  onOpenChange: (open: boolean) => void
  onSaved?: (saved: ChatProject, isNew: boolean) => void
}) {
  const qc = useQueryClient()
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const [projectId, setProjectId] = useState<number | null>(null)
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [instructions, setInstructions] = useState('')
  const [color, setColor] = useState(PROJECT_COLORS[0])
  const [materials, setMaterials] = useState<MaterialItem[]>([])
  const [selectedIds, setSelectedIds] = useState<number[]>([])
  const [originalIds, setOriginalIds] = useState<number[]>([])
  const [folders, setFolders] = useState<ProjectFolderSummary[]>([])
  const [selectedFolders, setSelectedFolders] = useState<string[]>([])
  const [originalFolders, setOriginalFolders] = useState<string[]>([])
  const [detachRemovedFolderMaterials, setDetachRemovedFolderMaterials] = useState(false)
  const [loadingMaterials, setLoadingMaterials] = useState(false)
  const [materialsError, setMaterialsError] = useState<string | null>(null)
  const [search, setSearch] = useState('')
  const [uploading, setUploading] = useState(false)
  const [draggingFile, setDraggingFile] = useState(false)
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (!open) return
    const id = project?.id ?? null
    setProjectId(id)
    setName(project?.name ?? '')
    setDescription(project?.description ?? '')
    setInstructions(project?.default_instructions ?? '')
    setColor(project?.color ?? PROJECT_COLORS[0])
    setMaterials([])
    setSelectedIds([])
    setOriginalIds([])
    setFolders([])
    setSelectedFolders([])
    setOriginalFolders([])
    setDetachRemovedFolderMaterials(false)
    setSearch('')
    setMaterialsError(null)
    setLoadingMaterials(true)

    let live = true
    void Promise.all([
      listMaterials(500),
      id !== null ? getProject(id) : Promise.resolve(null),
      listProjectFolders().catch(() => [] as ProjectFolderSummary[]),
    ])
      .then(([docs, detail, folderList]) => {
        if (!live) return
        const ids = detail?.material_ids ?? []
        const boundFolders = detail?.folder_paths ?? project?.folder_paths ?? []
        setMaterials(docs)
        setSelectedIds([...ids])
        setOriginalIds([...ids])
        setFolders(folderList)
        setSelectedFolders([...boundFolders])
        setOriginalFolders([...boundFolders])
        setLoadingMaterials(false)
      })
      .catch(error => {
        if (!live) return
        setLoadingMaterials(false)
        setMaterialsError(errorMessage(error))
      })
    return () => {
      live = false
    }
  }, [open, project])

  const availableFolders = useMemo(() => {
    const counts = new Map<string, number>()
    for (const item of folders) {
      if (item.folder_path) counts.set(item.folder_path, item.material_count)
    }
    const liveCounts = new Map<string, number>()
    for (const m of materials) {
      const folder = parseMaterialPath(m.title).folder
      if (!folder) continue
      const parts = folder.split('/')
      for (let d = 1; d <= parts.length; d += 1) {
        const prefix = parts.slice(0, d).join('/')
        liveCounts.set(prefix, (liveCounts.get(prefix) ?? 0) + 1)
      }
    }
    for (const [prefix, cnt] of liveCounts.entries()) {
      counts.set(prefix, cnt)
    }
    for (const bound of selectedFolders) {
      if (!counts.has(bound)) counts.set(bound, 0)
    }
    return [...counts.entries()]
      .sort(([a], [b]) => a.localeCompare(b, 'zh-CN'))
      .map(([folder_path, material_count]) => ({ folder_path, material_count }))
  }, [folders, materials, selectedFolders])

  const folderMatchesTitle = (title: string, folderPath: string) => {
    const f = parseMaterialPath(title).folder
    return f === folderPath || f.startsWith(`${folderPath}/`)
  }

  const toggleFolder = (folderPath: string, checked: boolean) => {
    setSelectedFolders(prev => {
      const set = new Set(prev)
      if (checked) set.add(folderPath)
      else set.delete(folderPath)
      return [...set]
    })
    if (checked) {
      const matchedIds = materials
        .filter(m => folderMatchesTitle(m.title, folderPath))
        .map(m => m.id)
      if (matchedIds.length) {
        setSelectedIds(prev => Array.from(new Set([...prev, ...matchedIds])))
      }
    }
  }

  const hasRemovedBoundFolder = useMemo(
    () => originalFolders.some(f => !selectedFolders.includes(f)),
    [originalFolders, selectedFolders],
  )

  const filteredMaterials = useMemo(() => {
    const q = search.trim().toLowerCase()
    if (!q) return materials
    return materials.filter(m => m.title.toLowerCase().includes(q) || (m.file_type ?? '').toLowerCase().includes(q))
  }, [materials, search])

  const selectedMaterials = useMemo(() => {
    const byId = new Map(materials.map(m => [m.id, m]))
    return selectedIds.map(id => byId.get(id)).filter((m): m is MaterialItem => Boolean(m))
  }, [materials, selectedIds])

  const toggleMaterial = (id: number, checked: boolean) => {
    setSelectedIds(prev => (checked ? (prev.includes(id) ? prev : [...prev, id]) : prev.filter(item => item !== id)))
  }

  const handleUploadFiles = async (
    files: FileList | Array<File | CollectedUploadFile>,
    truncatedCount = 0,
  ) => {
    const list = Array.from(files)
    if (!list.length || uploading) return
    setUploading(true)
    try {
      const { uploaded: added, failed } = await uploadCollectedToLibrary(list, errorMessage)
      for (const item of failed.slice(0, 3)) {
        toast.error(`上传「${item.name}」失败：${item.error}`)
      }
      if (failed.length > 3) {
        toast.warning(`另有 ${failed.length - 3} 个文件上传失败`)
      }
      if (truncatedCount > 0) {
        toast.warning(`单次最多拖入 ${MAX_DROPPED_FILES} 个文件，另有 ${truncatedCount} 个未导入`)
      }
      if (added.length > 0) {
        setMaterials(prev => {
          const seen = new Set(prev.map(m => m.id))
          const fresh = added.filter(item => !seen.has(item.id))
          return [...fresh, ...prev]
        })
        setSelectedIds(prev => {
          const next = new Set(prev)
          added.forEach(item => next.add(item.id))
          return [...next]
        })
        void qc.invalidateQueries({ queryKey: qk.materials })
        toast.success(
          added.length === 1
            ? `已上传「${added[0].title}」并自动勾选关联`
            : `已上传 ${added.length} 份资料并自动勾选关联`,
        )
      } else if (failed.length === 0) {
        toast.warning('未检测到可上传的非空文件')
      }
    } finally {
      setUploading(false)
    }
  }

  const onDropFiles = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault()
    event.stopPropagation()
    setDraggingFile(false)
    void extractDroppedFilesWithMeta(event.dataTransfer).then(({ files, truncatedCount }) => {
      if (files.length > 0) void handleUploadFiles(files, truncatedCount)
    })
  }

  const save = async () => {
    if (saving || uploading || !name.trim()) return
    setSaving(true)
    try {
      const payload = {
        name: name.trim(),
        description: description.trim(),
        default_instructions: instructions.trim(),
        color,
      }
      const isNew = projectId === null
      const saved = isNew ? await createProject(payload) : await updateProject(projectId, payload)
      const foldersChanged =
        selectedFolders.length !== originalFolders.length
        || selectedFolders.some(f => !originalFolders.includes(f))
      if (foldersChanged) {
        try {
          await updateProjectFolders(saved.id, {
            folder_paths: selectedFolders,
            detach_removed_materials: detachRemovedFolderMaterials,
          })
        } catch (error) {
          setProjectId(saved.id)
          toast.error('项目基本信息已保存，但文件夹动态绑定失败：' + errorMessage(error))
          return
        }
      }
      const additions = selectedIds.filter(id => !originalIds.includes(id))
      const removals = originalIds.filter(id => {
        if (selectedIds.includes(id)) return false
        const doc = materials.find(m => m.id === id)
        if (doc && selectedFolders.some(f => folderMatchesTitle(doc.title, f))) return false
        return true
      })
      if (additions.length || removals.length) {
        try {
          await batchUpdateProjectMaterials(saved.id, additions, removals)
        } catch (error) {
          setProjectId(saved.id)
          toast.error('项目基本信息已保存，但资料关联失败：' + errorMessage(error))
          return
        }
      }
      await Promise.all([
        qc.invalidateQueries({ queryKey: qk.projects }),
        qc.invalidateQueries({ queryKey: ['project-detail', saved.id] }),
        qc.invalidateQueries({ queryKey: ['project-folders'] }),
        qc.invalidateQueries({ queryKey: ['conversations'] }),
        qc.invalidateQueries({ queryKey: qk.materials }),
      ])
      onOpenChange(false)
      onSaved?.(saved, isNew)
      toast.success(isNew ? '项目已创建' : '项目已更新')
    } catch (error) {
      toast.error(errorMessage(error))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={next => {
        if (!saving && !uploading) onOpenChange(next)
      }}
      title={projectId === null ? '新建项目' : '编辑项目'}
      footer={
        <>
          <Button variant="secondary" disabled={saving || uploading} onClick={() => onOpenChange(false)}>
            取消
          </Button>
          <Button
            disabled={!name.trim() || saving || uploading || loadingMaterials || !!materialsError}
            onClick={() => void save()}
          >
            {saving ? '保存中…' : '保存'}
          </Button>
        </>
      }
    >
      <div className={s.form}>
        <label className={s.field}>
          项目名称
          <Input
            maxLength={200}
            autoFocus
            placeholder="例如：Agent 学习"
            value={name}
            onChange={event => setName(event.target.value)}
            onKeyDown={event => {
              if (event.key === 'Enter') void save()
            }}
          />
        </label>
        <label className={s.field}>
          项目描述（可选）
          <textarea
            className={s.textarea}
            maxLength={1000}
            rows={2}
            placeholder="这个项目主要讨论什么？"
            value={description}
            onChange={event => setDescription(event.target.value)}
          />
        </label>
        <label className={s.field}>
          项目专属指令（可选）
          <textarea
            className={s.textarea}
            maxLength={2000}
            rows={3}
            placeholder="例如：回答尽量结合本项目资料"
            value={instructions}
            onChange={event => setInstructions(event.target.value)}
          />
        </label>
        <div className={s.colors} role="group" aria-label="项目颜色">
          <span>项目颜色</span>
          <div className={s.colorRow}>
            {PROJECT_COLORS.map(c => (
              <button
                key={c}
                type="button"
                className={s.colorDot}
                style={{ backgroundColor: c }}
                aria-label={'选择颜色 ' + c}
                aria-pressed={color === c}
                onClick={() => setColor(c)}
              />
            ))}
          </div>
        </div>

        <div className={s.sourceBox} aria-label="项目资料管理">
          <div className={s.sourceHeader}>
            <strong>资料来源 · 项目资料（可多选）</strong>
            <span className={s.sourceCount}>已选择 {selectedIds.length} 份</span>
          </div>

          <div
            className={s.dropzone}
            role="button"
            tabIndex={0}
            aria-label="拖拽文件到此处或点击上传资料"
            data-dragging={draggingFile || undefined}
            onClick={() => fileInputRef.current?.click()}
            onKeyDown={e => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault()
                fileInputRef.current?.click()
              }
            }}
            onDragOver={e => {
              e.preventDefault()
              e.dataTransfer.dropEffect = 'copy'
              setDraggingFile(true)
            }}
            onDragLeave={() => setDraggingFile(false)}
            onDrop={onDropFiles}
          >
            <Upload size={16} className={s.dropzoneIcon} aria-hidden="true" />
            <span className={s.dropzoneTitle}>
              {uploading ? '正在上传资料并加入资料库…' : '拖入本地资料到此处，或点击上传'}
            </span>
            <span className={s.dropzoneSub}>支持 PDF / Markdown / TXT / Word，上传后自动存入资料库并关联本项目</span>
            <input
              ref={fileInputRef}
              type="file"
              multiple
              className={s.hiddenInput}
              accept=".pdf,.md,.markdown,.txt,.docx,.pptx,.epub,.html,.htm,.csv,.json,.png,.jpg,.jpeg,.gif,.webp,.svg"
              onChange={e => {
                if (e.target.files?.length) void handleUploadFiles(e.target.files)
                e.target.value = ''
              }}
            />
          </div>

          {availableFolders.length > 0 && (
            <div className={s.folderBindSection} aria-label="动态绑定文件夹">
              <div className={s.folderBindHead}>
                <span>按文件夹动态绑定（选中后文件夹内已有及后续新增资料自动归入本项目）</span>
                {selectedFolders.length > 0 && (
                  <span className={s.sourceCount}>已绑定 {selectedFolders.length} 个文件夹</span>
                )}
              </div>
              <div className={s.folderBindList}>
                {availableFolders.map(item => {
                  const checked = selectedFolders.includes(item.folder_path)
                  return (
                    <label
                      key={item.folder_path}
                      className={s.folderBindItem}
                      data-checked={checked ? 'true' : undefined}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={e => toggleFolder(item.folder_path, e.target.checked)}
                      />
                      <Folder size={14} className={s.folderBindIcon} aria-hidden="true" />
                      <span className={s.materialTitle} title={item.folder_path}>
                        {item.folder_path}
                      </span>
                      <span className={s.materialType}>{item.material_count} 份</span>
                      {checked && <span className={s.folderSyncTag}>自动同步</span>}
                    </label>
                  )
                })}
              </div>
              {hasRemovedBoundFolder && (
                <label className={s.folderDetachCheck}>
                  <input
                    type="checkbox"
                    checked={detachRemovedFolderMaterials}
                    onChange={e => setDetachRemovedFolderMaterials(e.target.checked)}
                  />
                  <span>取消绑定时，同时移出该文件夹下当前已关联到本项目的资料</span>
                </label>
              )}
            </div>
          )}

          {selectedMaterials.length > 0 && (
            <div className={s.selectedChips} aria-label="已选资料">
              {selectedMaterials.map(m => (
                <span key={m.id} className={s.selectedChip} title={m.title}>
                  <span>{m.title}</span>
                  <button
                    type="button"
                    aria-label={'取消选择 ' + m.title}
                    onClick={() => toggleMaterial(m.id, false)}
                  >
                    <X size={12} />
                  </button>
                </span>
              ))}
            </div>
          )}

          {loadingMaterials ? (
            <p className={s.muted}>正在读取资料库…</p>
          ) : materialsError ? (
            <p role="alert" className={s.errorText}>
              读取资料失败：{materialsError}。请关闭后重试。
            </p>
          ) : materials.length > 0 ? (
            <>
              {materials.length > 5 && (
                <div className={s.materialSearch}>
                  <Input
                    size="sm"
                    prefix={<Search size={13} />}
                    placeholder="从资料库中筛选…"
                    aria-label="筛选资料库"
                    value={search}
                    onChange={e => setSearch(e.target.value)}
                  />
                </div>
              )}
              <div className={s.materialList}>
                {filteredMaterials.length > 0 ? (
                  filteredMaterials.map(m => (
                    <label key={m.id} className={s.materialRow}>
                      <input
                        type="checkbox"
                        checked={selectedIds.includes(m.id)}
                        onChange={event => toggleMaterial(m.id, event.target.checked)}
                      />
                      <span className={s.materialTitle} title={m.title}>
                        {m.title}
                      </span>
                      {m.file_type && <span className={s.materialType}>{m.file_type}</span>}
                    </label>
                  ))
                ) : (
                  <p className={s.muted} style={{ padding: '0.45rem' }}>
                    没有匹配的资料
                  </p>
                )}
              </div>
            </>
          ) : (
            <p className={s.muted}>资料库暂无已有资料，可直接拖拽文件到上方上传，或先到资料库导入。</p>
          )}
          <p className={s.muted}>资料仍保留在资料库中，可同时关联多个项目；删除项目不会删除聊天或资料。</p>
        </div>
      </div>
    </Dialog>
  )
}
