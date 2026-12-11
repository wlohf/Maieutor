import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ArrowLeft,
  BookmarkPlus,
  Check,
  ChevronDown,
  GitBranch,
  Loader2,
  Pencil,
  RefreshCw,
  Save,
  SlidersHorizontal,
  Sparkles,
  X,
} from 'lucide-react'
import { qk } from '../../app/queryClient'
import { tr, trf } from '../../i18n'
import { getApiErrorMessage } from '../../services/apiClient'
import { getNote } from '../../services/noteApi'
import { adoptServerNote } from '../../sync/adoptServerNote'
import { syncEngine } from '../../sync/SyncEngine'
import {
  exportFolderMindmapToNote,
  getFolderMindmap,
  reorganizeFolderMindmap,
  updateFolderMindmap,
  updateMaterialDocRole,
  type FolderMindmapFileItem,
  type FolderMindmapResponse,
  type MaterialDocRole,
} from '../../services/materialApi'
import { Button, Menu, Notice, Popover, Skeleton, toast } from '../../ui'
import { RichVisualBlock } from '../../ui/RichVisualBlock'
import { FOLDER_SEP } from './folderDrop'
import { DOC_ROLE_OPTIONS, docRoleLabel, normalizeDocRole } from './materialModel'
import s from './materials.module.css'

export interface FolderMindmapViewProps {
  folderPath: string
  onBack: () => void
  onOpenMaterial?: (materialId: number) => void
}

export const folderMindmapQueryKey = (folderPath: string) =>
  ['materials', 'folder-mindmap', folderPath] as const

export function FolderMindmapView({
  folderPath,
  onBack,
  onOpenMaterial,
}: FolderMindmapViewProps) {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const [scopeOpen, setScopeOpen] = useState(false)
  const [editing, setEditing] = useState(false)
  const [editSubMode, setEditSubMode] = useState<'visual' | 'code'>('visual')
  const [draftSource, setDraftSource] = useState('')
  const [busy, setBusy] = useState<'scope' | 'refresh' | 'ai' | 'save' | 'export' | null>(null)
  const [roleUpdatingId, setRoleUpdatingId] = useState<number | null>(null)
  const [aiNotice, setAiNotice] = useState<string | null>(null)

  const queryKey = folderMindmapQueryKey(folderPath)
  const query = useQuery<FolderMindmapResponse>({
    queryKey,
    queryFn: () => getFolderMindmap(folderPath),
    staleTime: 15_000,
  })

  const data = query.data

  useEffect(() => {
    setEditing(false)
    setAiNotice(null)
    setScopeOpen(false)
  }, [folderPath])

  useEffect(() => {
    if (data && !editing) {
      setDraftSource(data.mindmap_source)
    }
  }, [data, editing])

  const folderLeaf = folderPath.split(FOLDER_SEP).filter(Boolean).pop() || folderPath
  const folderTitle = data?.folder_name || folderLeaf

  const handleToggleFile = async (target: FolderMindmapFileItem) => {
    if (!data || busy) return
    setBusy('scope')
    setAiNotice(null)
    try {
      const nextIncluded = !target.included
      const includedIds: number[] = []
      const excludedIds: number[] = []
      for (const f of data.files) {
        const inc = f.id === target.id ? nextIncluded : f.included
        if (inc) includedIds.push(f.id)
        else excludedIds.push(f.id)
      }
      const updated = await updateFolderMindmap({
        folder_path: folderPath,
        included_material_ids: includedIds,
        excluded_material_ids: excludedIds,
      })
      qc.setQueryData(queryKey, updated)
    } catch (err) {
      toast.error(getApiErrorMessage(err, tr('更新纳入范围失败，请稍后重试')))
    } finally {
      setBusy(null)
    }
  }

  const handleChangeFileRole = async (file: FolderMindmapFileItem, nextRole: MaterialDocRole) => {
    if (roleUpdatingId != null || normalizeDocRole(file.doc_role) === nextRole) return
    setRoleUpdatingId(file.id)
    try {
      await updateMaterialDocRole(file.id, nextRole)
      void qc.invalidateQueries({ queryKey: qk.materials })
      void qc.invalidateQueries({ queryKey: ['materials', 'detail', file.id] })
      await query.refetch()
      toast.success(trf('已将资料类型设为「{0}」', [docRoleLabel(nextRole)]))
    } catch (err) {
      toast.error(getApiErrorMessage(err, tr('更新资料类型失败，请稍后重试')))
    } finally {
      setRoleUpdatingId(null)
    }
  }

  const handleResetMerge = async () => {
    if (busy) return
    setBusy('refresh')
    setAiNotice(null)
    try {
      const updated = await updateFolderMindmap({
        folder_path: folderPath,
        reset_to_merged: true,
      })
      qc.setQueryData(queryKey, updated)
      setEditing(false)
      setDraftSource(updated.mindmap_source)
      toast.success(tr('已按当前范围重新合并导图'))
    } catch (err) {
      toast.error(getApiErrorMessage(err, tr('刷新合并失败，请稍后重试')))
    } finally {
      setBusy(null)
    }
  }

  const handleReorganizeAI = async () => {
    if (busy) return
    setBusy('ai')
    setAiNotice(null)
    try {
      const updated = await reorganizeFolderMindmap(folderPath)
      qc.setQueryData(queryKey, updated)
      setEditing(false)
      setDraftSource(updated.mindmap_source)
      if (updated.reorganized_by_ai === false) {
        const msg = tr('当前未配置可用 AI 模型，已保留按目录结构合并的思维导图。')
        setAiNotice(msg)
        toast.info(msg)
      } else {
        toast.success(tr('已按知识逻辑完成重组'))
      }
    } catch (err) {
      toast.error(getApiErrorMessage(err, tr('AI 逻辑重组失败，请稍后重试')))
    } finally {
      setBusy(null)
    }
  }

  const handleToggleEdit = () => {
    if (!data) return
    if (editing) {
      setEditing(false)
      setDraftSource(data.mindmap_source)
    } else {
      setDraftSource(data.mindmap_source)
      setEditSubMode('visual')
      setEditing(true)
    }
  }

  const handleSaveEdit = async () => {
    if (busy) return
    const trimmed = draftSource.trim()
    if (!trimmed) {
      toast.warning(tr('思维导图源码不能为空'))
      return
    }
    setBusy('save')
    try {
      const updated = await updateFolderMindmap({
        folder_path: folderPath,
        mindmap_source: trimmed,
      })
      qc.setQueryData(queryKey, updated)
      setEditing(false)
      toast.success(tr('文件夹思维导图已保存'))
    } catch (err) {
      toast.error(getApiErrorMessage(err, tr('保存文件夹导图失败，请稍后重试')))
    } finally {
      setBusy(null)
    }
  }

  const handleExportNote = async () => {
    if (busy) return
    setBusy('export')
    try {
      const res = await exportFolderMindmapToNote(folderPath)
      const fetched = res?.note_id ? await getNote(res.note_id) : null
      if (fetched) {
        await adoptServerNote(fetched)
      } else {
        void syncEngine.syncAll()
      }
      void qc.invalidateQueries({ queryKey: ['notes'] })
      const targetRoute = res?.note_id ? `/notes?noteId=${res.note_id}` : (res.route || '/notes')
      toast.success(tr('已导出到笔记'), {
        description: res.title,
        actions: [
          {
            label: tr('打开笔记'),
            onClick: () => navigate(targetRoute),
            variant: 'secondary',
          },
        ],
      })
    } catch (err) {
      toast.error(getApiErrorMessage(err, tr('导出到笔记失败，请稍后重试')))
    } finally {
      setBusy(null)
    }
  }

  const summaryLine = (() => {
    if (!data) return ''
    if (data.skipped_exam_count > 0) {
      return trf('已纳入 {0} 份教材/笔记 · 自动跳过 {1} 份试卷', [
        data.included_count,
        data.skipped_exam_count,
      ])
    }
    return trf('已纳入 {0} 份教材/笔记', [data.included_count])
  })()

  const activeSource = editing ? draftSource : (data?.mindmap_source ?? '')

  return (
    <section
      className={s.reader}
      aria-label={trf('{0} · 文件夹思维导图', [folderTitle])}
    >
      <div className={s.readerBar}>
        <Button size="sm" variant="ghost" icon={<ArrowLeft />} onClick={onBack}>
          {tr('返回')}
        </Button>
        <span className={s.folderMindmapBarPath} title={folderPath}>
          <GitBranch size={13} aria-hidden />
          <span>{folderPath}</span>
        </span>
        <span className={s.spacer} />
      </div>

      <div className={s.readerScroll}>
        <div className={s.folderMindmapWrap}>
          <header className={s.folderMindmapHead}>
            <div className={s.folderMindmapTitleRow}>
              <h1 className={s.folderMindmapTitle}>
                {trf('{0} · 文件夹思维导图', [folderTitle])}
              </h1>
              {data?.is_custom_edited && (
                <span className={s.folderMindmapTag}>{tr('已手动编辑')}</span>
              )}
              {data?.reorganized_by_ai && (
                <span className={s.folderMindmapTag} data-tone="ai">
                  {tr('AI 逻辑重组')}
                </span>
              )}
            </div>

            {data && (
              <div className={s.folderMindmapStatusRow}>
                <span className={s.folderMindmapStatusPill}>{summaryLine}</span>
                {data.skipped_other_count > 0 && (
                  <span className={s.folderMindmapSubPill}>
                    {trf('另有 {0} 份已手动排除', [data.skipped_other_count])}
                  </span>
                )}
              </div>
            )}

            {data && (
              <div className={s.folderMindmapToolbar}>
                <Popover
                  open={scopeOpen}
                  onOpenChange={setScopeOpen}
                  width={380}
                  align="start"
                  trigger={
                    <Button
                      size="sm"
                      variant="secondary"
                      icon={<SlidersHorizontal />}
                      iconRight={<ChevronDown />}
                      disabled={busy !== null && busy !== 'scope'}
                    >
                      {tr('调整纳入范围')}
                    </Button>
                  }
                >
                  <div className={s.scopePopover}>
                    <div className={s.scopePopoverHead}>
                      <span className={s.scopePopoverTitle}>{tr('纳入文件夹导图的资料')}</span>
                      <span className={s.scopePopoverCount}>
                        {trf('{0}/{1} 已纳入', [data.included_count, data.files.length])}
                      </span>
                    </div>
                    {data.files.length === 0 ? (
                      <p className={s.scopePopoverEmpty}>{tr('该文件夹下暂无资料。')}</p>
                    ) : (
                      <ul className={s.scopeFileList}>
                        {data.files.map(file => {
                          const role = normalizeDocRole(file.doc_role)
                          const label = file.display_name || file.title
                          return (
                            <li
                              key={file.id}
                              className={s.scopeFileRow}
                              data-included={file.included || undefined}
                            >
                              <label className={s.scopeFileCheck}>
                                <input
                                  type="checkbox"
                                  checked={file.included}
                                  disabled={busy === 'scope'}
                                  aria-label={trf('纳入资料：{0}', [label])}
                                  onChange={() => void handleToggleFile(file)}
                                />
                                <span className={s.scopeFileInfo}>
                                  <span className={s.scopeFileName} title={label}>
                                    {label}
                                  </span>
                                  {(file.sub_folder || file.chapter_count > 0) && (
                                    <span className={s.scopeFileMeta}>
                                      {file.sub_folder ? file.sub_folder : ''}
                                      {file.sub_folder && file.chapter_count > 0 ? ' · ' : ''}
                                      {file.chapter_count > 0
                                        ? trf('{0} 章节', [file.chapter_count])
                                        : ''}
                                    </span>
                                  )}
                                </span>
                              </label>
                              <Menu
                                align="end"
                                trigger={
                                  <button
                                    type="button"
                                    className={s.scopeRoleBtn}
                                    data-role={role}
                                    disabled={roleUpdatingId === file.id}
                                    aria-label={trf('更改「{0}」的资料类型', [label])}
                                  >
                                    <span>{docRoleLabel(role)}</span>
                                    <ChevronDown size={11} aria-hidden />
                                  </button>
                                }
                                items={DOC_ROLE_OPTIONS.map(opt => ({
                                  key: opt.value,
                                  label: tr(opt.label),
                                  icon: role === opt.value ? <Check /> : undefined,
                                  onSelect: () => void handleChangeFileRole(file, opt.value),
                                }))}
                              />
                            </li>
                          )
                        })}
                      </ul>
                    )}
                    {onOpenMaterial && data.files.length > 0 && (
                      <p className={s.scopePopoverFoot}>
                        {tr('默认自动纳入教材、笔记与参考资料，并跳过试卷；也可在此手动勾选覆盖。')}
                      </p>
                    )}
                  </div>
                </Popover>

                <Button
                  size="sm"
                  variant="secondary"
                  icon={<RefreshCw />}
                  loading={busy === 'refresh'}
                  disabled={busy !== null}
                  onClick={() => void handleResetMerge()}
                >
                  {tr('刷新合并')}
                </Button>

                <Button
                  size="sm"
                  variant="secondary"
                  icon={<Sparkles />}
                  loading={busy === 'ai'}
                  disabled={busy !== null || data.included_count === 0}
                  onClick={() => void handleReorganizeAI()}
                >
                  {tr('AI 按知识逻辑重组')}
                </Button>

                <Button
                  size="sm"
                  variant={editing ? 'primary' : 'secondary'}
                  icon={editing ? <X /> : <Pencil />}
                  disabled={busy !== null}
                  onClick={handleToggleEdit}
                >
                  {editing ? tr('取消编辑') : tr('编辑导图')}
                </Button>

                <Button
                  size="sm"
                  variant="secondary"
                  icon={busy === 'export' ? <Loader2 className={s.ocrSpin} /> : <BookmarkPlus />}
                  disabled={busy !== null || !data.mindmap_source.trim()}
                  onClick={() => void handleExportNote()}
                >
                  {tr('导出到笔记')}
                </Button>
              </div>
            )}
          </header>

          {query.isLoading ? (
            <div className={s.folderMindmapBody}>
              <Skeleton height={22} width="38%" />
              <Skeleton height={280} radius={12} />
            </div>
          ) : query.isError || !data ? (
            <Notice
              tone="danger"
              title={tr('无法加载文件夹思维导图')}
              actions={
                <Button size="sm" onClick={() => void query.refetch()}>
                  {tr('重试')}
                </Button>
              }
            >
              {getApiErrorMessage(query.error, tr('暂时连不上服务器，请稍后重试。'))}
            </Notice>
          ) : (
            <div className={s.folderMindmapBody}>
              {aiNotice && <Notice tone="ink">{aiNotice}</Notice>}

              {data.included_count === 0 && (
                <Notice tone="warning" title={tr('当前未纳入任何资料')}>
                  {tr('该文件夹中的资料可能全部为试卷或已被手动排除。点击「调整纳入范围」即可勾选纳入或修改资料类型。')}
                </Notice>
              )}

              {editing && (
                <div className={s.folderMindmapEditor}>
                  <div className={s.folderMindmapEditorHead}>
                    <div style={{ display: 'inline-flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                      <div role="tablist" aria-label={tr('文件夹导图编辑模式')} style={{ display: 'inline-flex', gap: 2, padding: 2, borderRadius: 8, background: 'var(--mx-sunken)', border: '0.5px solid var(--mx-hairline)' }}>
                        <button
                          type="button"
                          role="tab"
                          aria-selected={editSubMode === 'visual'}
                          onClick={() => setEditSubMode('visual')}
                          style={{
                            border: 'none',
                            borderRadius: 6,
                            padding: '3px 10px',
                            fontSize: 12,
                            fontWeight: 500,
                            cursor: 'pointer',
                            background: editSubMode === 'visual' ? 'var(--mx-surface)' : 'transparent',
                            color: editSubMode === 'visual' ? 'var(--mx-text)' : 'var(--mx-text-2)',
                            boxShadow: editSubMode === 'visual' ? '0 1px 2px rgba(0,0,0,0.1)' : 'none',
                          }}
                        >
                          {tr('图形编辑')}
                        </button>
                        <button
                          type="button"
                          role="tab"
                          aria-selected={editSubMode === 'code'}
                          onClick={() => setEditSubMode('code')}
                          style={{
                            border: 'none',
                            borderRadius: 6,
                            padding: '3px 10px',
                            fontSize: 12,
                            fontWeight: 500,
                            cursor: 'pointer',
                            background: editSubMode === 'code' ? 'var(--mx-surface)' : 'transparent',
                            color: editSubMode === 'code' ? 'var(--mx-text)' : 'var(--mx-text-2)',
                            boxShadow: editSubMode === 'code' ? '0 1px 2px rgba(0,0,0,0.1)' : 'none',
                          }}
                        >
                          {tr('源码编辑')}
                        </button>
                      </div>
                      {editSubMode === 'code' && (
                        <span className={s.folderMindmapEditorLabel}>
                          {tr('Mermaid 思维导图源码')}
                        </span>
                      )}
                    </div>
                    <div className={s.folderMindmapEditorActions}>
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={busy !== null}
                        onClick={handleToggleEdit}
                      >
                        {tr('取消')}
                      </Button>
                      <Button
                        size="sm"
                        variant="primary"
                        icon={<Save />}
                        loading={busy === 'save'}
                        disabled={busy !== null}
                        onClick={() => void handleSaveEdit()}
                      >
                        {tr('保存导图')}
                      </Button>
                    </div>
                  </div>
                  {editSubMode === 'code' && (
                    <textarea
                      className={s.folderMindmapTextarea}
                      aria-label={tr('编辑文件夹思维导图源码')}
                      value={draftSource}
                      onChange={e => setDraftSource(e.target.value)}
                      rows={10}
                      spellCheck={false}
                    />
                  )}
                </div>
              )}

              {activeSource.trim() && (
                <RichVisualBlock
                  lang="mindmap"
                  kind="mermaid"
                  autoPreview
                  code={activeSource}
                  externalEditing={editing && editSubMode === 'visual'}
                  onRequestExternalEdit={() => {
                    if (!data) return
                    setDraftSource(data.mindmap_source)
                    setEditSubMode('visual')
                    setEditing(true)
                  }}
                  onDraftCodeChange={next => setDraftSource(next)}
                >
                  <pre>{activeSource}</pre>
                </RichVisualBlock>
              )}
            </div>
          )}
        </div>
      </div>
    </section>
  )
}
