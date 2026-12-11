import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ArrowRight,
  BookmarkPlus,
  CheckCircle2,
  Compass,
  FileWarning,
  GitBranch,
  Loader2,
  RefreshCw,
  Route as RouteIcon,
  SlidersHorizontal,
  Sparkles,
} from 'lucide-react'
import { tr, trf } from '../../i18n'
import {
  exportMaterialMindmapToNote,
  getMaterialWorkspace,
  prepareMaterialWorkspace,
  type MaterialChapter,
  type MaterialWorkspace,
} from '../../services/materialApi'
import { getApiErrorMessage } from '../../services/apiClient'
import { getNote } from '../../services/noteApi'
import { adoptServerNote } from '../../sync/adoptServerNote'
import { syncEngine } from '../../sync/SyncEngine'
import { Button, Notice, Segmented, Skeleton, toast } from '../../ui'
import { RichVisualBlock } from '../../ui/RichVisualBlock'
import s from './materialWorkspace.module.css'

function priorityLabel(priority: string, skippable: boolean): string {
  if (skippable) return tr('可跳过')
  if (priority === 'core') return tr('核心主干')
  if (priority === 'optional') return tr('按需查阅')
  return tr('推荐学习')
}

function chapterMetaText(ch: MaterialChapter): string {
  const parts: string[] = []
  if (ch.page_start && ch.page_end) parts.push(`P.${ch.page_start}–${ch.page_end}`)
  else if (ch.page_start) parts.push(`P.${ch.page_start}`)
  if (ch.content_status === 'pending') parts.push(tr('点击按需提取'))
  else if (ch.content_status === 'scanned') parts.push(tr('扫描页'))
  if (ch.has_mindmap) parts.push(tr('已沉淀细粒度导图'))
  return parts.join(' · ')
}

export function MaterialWorkspacePanel({
  materialId,
  view,
}: {
  materialId: number
  view: 'mindmap' | 'roadmap'
}) {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const [mindmapMode, setMindmapMode] = useState<'merged' | 'outline'>('merged')
  const [intentOpen, setIntentOpen] = useState(false)
  const [userIntent, setUserIntent] = useState('')
  const [preparing, setPreparing] = useState(false)
  const [exporting, setExporting] = useState(false)
  const autoPreparedRef = useRef<number | null>(null)

  const workspaceQuery = useQuery<MaterialWorkspace>({
    queryKey: ['material', 'workspace', materialId],
    queryFn: () => getMaterialWorkspace(materialId),
    staleTime: 20_000,
  })

  const workspace = workspaceQuery.data

  // Zero-approval-wall auto-prepare: when opening workspace on a material whose route/outline
  // hasn't been prepared yet, prepare it automatically once without blocking forms or draft walls.
  useEffect(() => {
    if (!workspace || preparing || autoPreparedRef.current === materialId) return
    const needsPrepare =
      workspace.outline_status === 'pending'
      || !workspace.goal_id
      || workspace.dynamic_roadmap.steps.length === 0
    if (!needsPrepare) return
    autoPreparedRef.current = materialId
    setPreparing(true)
    void prepareMaterialWorkspace(materialId)
      .then(prepared => {
        qc.setQueryData(['material', 'workspace', materialId], prepared)
        void qc.invalidateQueries({ queryKey: ['material', materialId, 'chapters'] })
      })
      .catch(() => {
        // Keep the deterministic preview visible; user can retry manually.
      })
      .finally(() => setPreparing(false))
  }, [materialId, preparing, qc, workspace])

  const chapterMap = useMemo(() => {
    const map = new Map<number, MaterialChapter>()
    for (const ch of workspace?.chapters ?? []) map.set(ch.id, ch)
    return map
  }, [workspace?.chapters])

  const topChapters = useMemo(
    () => (workspace?.chapters ?? []).filter(ch => ch.parent_id == null),
    [workspace?.chapters],
  )

  const handleReprepare = async (forceRefresh: boolean) => {
    if (preparing) return
    setPreparing(true)
    try {
      const prepared = await prepareMaterialWorkspace(materialId, {
        user_intent: userIntent.trim() || undefined,
        force_refresh: forceRefresh,
      })
      qc.setQueryData(['material', 'workspace', materialId], prepared)
      void qc.invalidateQueries({ queryKey: ['material', materialId, 'chapters'] })
      setIntentOpen(false)
      toast.success(tr('学习路线已更新并直接生效'))
    } catch (err) {
      toast.error(getApiErrorMessage(err, tr('生成学习路线失败，请稍后重试')))
    } finally {
      setPreparing(false)
    }
  }

  const handleExportMergedNote = async () => {
    if (exporting) return
    setExporting(true)
    try {
      const res = await exportMaterialMindmapToNote(materialId, { scope: 'merged' })
      const fetched = res?.note_id ? await getNote(res.note_id) : null
      if (fetched) {
        await adoptServerNote(fetched)
      } else {
        void syncEngine.syncAll()
      }
      void qc.invalidateQueries({ queryKey: ['notes'] })
      toast.success(tr('已导出全书总导图到笔记'), {
        description: res.title,
        actions: [
          {
            label: tr('打开笔记'),
            onClick: () => navigate(res?.note_id ? `/notes?noteId=${res.note_id}` : '/notes'),
            variant: 'secondary',
          },
        ],
      })
    } catch (err) {
      toast.error(getApiErrorMessage(err, tr('导出导图失败，请稍后重试')))
    } finally {
      setExporting(false)
    }
  }

  const openChapterCoach = (chapterId: number) => {
    navigate(`/coach?material_id=${materialId}&chapter_id=${chapterId}`)
  }

  if (workspaceQuery.isLoading) {
    return (
      <div className={s.wrap}>
        <Skeleton height={24} width="40%" />
        <Skeleton height={220} radius={10} />
      </div>
    )
  }

  if (workspaceQuery.isError || !workspace) {
    return (
      <div className={s.wrap}>
        <Notice tone="danger" title={tr('无法加载资料学习总览')}>
          <p>{getApiErrorMessage(workspaceQuery.error, tr('请稍后重试'))}</p>
          <Button size="sm" variant="secondary" onClick={() => void workspaceQuery.refetch()}>
            <RefreshCw size={14} aria-hidden /> {tr('重试')}
          </Button>
        </Notice>
      </div>
    )
  }

  const hasStudiedMaps = workspace.chapters_with_mindmap > 0
  const activeMindmapSource =
    mindmapMode === 'merged' && hasStudiedMaps
      ? workspace.merged_mindmap_source
      : workspace.book_mindmap_source

  return (
    <div className={s.wrap}>
      {workspace.is_scanned && (
        <Notice tone="warning" title={tr('检测到纯图片扫描版 PDF')}>
          <p>
            <FileWarning size={14} className={s.inlineIcon} aria-hidden />
            {tr('当前文件未检测到可选文字层，建议优先上传带文字层 PDF 或 Markdown；也可以直接进入任意章节，把正在学的那一页截图粘贴到教练对话中逐节精讲。')}
          </p>
        </Notice>
      )}

      {workspace.ground_truth_warning && (
        <Notice tone="ink" title={tr('个人笔记与权威资料隔离提示')}>
          <p>{workspace.ground_truth_warning}</p>
        </Notice>
      )}

      {view === 'mindmap' ? (
        <section className={s.section} aria-label={tr('全书知识导图')}>
          <div className={s.sectionHead}>
            <div>
              <h2 className={s.sectionTitle}>
                <GitBranch size={16} aria-hidden />
                <span>{tr('全书知识导图')}</span>
              </h2>
              <p className={s.sectionSub}>
                {hasStudiedMaps
                  ? trf('已自动合并 {0} 个已学章节的细粒度导图，其余章节保持大纲骨架（点击任意章节直接精讲或测漏）。', [workspace.chapters_with_mindmap])
                  : tr('按资料原书结构生成的静态全书骨架，学完各章并保存细粒度导图后将自动拼接到此处。')}
              </p>
            </div>
            <div className={s.headActions}>
              {hasStudiedMaps && (
                <Segmented
                  size="sm"
                  ariaLabel={tr('导图视图切换')}
                  value={mindmapMode}
                  onChange={setMindmapMode}
                  options={[
                    { value: 'merged', label: tr('全书合并总导图') },
                    { value: 'outline', label: tr('原始大纲骨架') },
                  ]}
                />
              )}
              <Button
                size="sm"
                variant="secondary"
                disabled={exporting}
                onClick={() => void handleExportMergedNote()}
              >
                {exporting ? <Loader2 size={14} className={s.spin} aria-hidden /> : <BookmarkPlus size={14} aria-hidden />}
                <span>{tr('导出总导图到笔记')}</span>
              </Button>
            </div>
          </div>

          <RichVisualBlock
            lang="mindmap"
            kind="mermaid"
            autoPreview
            code={activeMindmapSource}
          >
            <pre>{activeMindmapSource}</pre>
          </RichVisualBlock>

          {topChapters.length > 0 && (
            <div className={s.chapterGridWrap}>
              <p className={s.gridLabel}>
                {trf('按章聚焦学习（共 {0} 章{1}）', [
                  topChapters.length,
                  workspace.page_count ? ` · ${workspace.page_count} ${tr('页')}` : '',
                ])}
              </p>
              <div className={s.chapterGrid}>
                {topChapters.map((ch, idx) => {
                  const meta = chapterMetaText(ch)
                  return (
                    <button
                      key={ch.id}
                      type="button"
                      className={s.chapterCard}
                      onClick={() => openChapterCoach(ch.id)}
                    >
                      <div className={s.chapterCardTop}>
                        <span className={s.chapterIndex}>{idx + 1}</span>
                        <span className={s.chapterTitle}>{ch.title}</span>
                        <ArrowRight size={14} className={s.chapterArrow} aria-hidden />
                      </div>
                      {meta && <span className={s.chapterMeta}>{meta}</span>}
                    </button>
                  )
                })}
              </div>
            </div>
          )}
        </section>
      ) : (
        <section className={s.section} aria-label={tr('AI 推荐学习路线')}>
          <div className={s.sectionHead}>
            <div>
              <h2 className={s.sectionTitle}>
                <RouteIcon size={16} aria-hidden />
                <span>{tr('AI 推荐学习路线')}</span>
                {workspace.dynamic_roadmap.reordered && (
                  <span className={s.reorderedBadge}>
                    <Sparkles size={11} aria-hidden />
                    {tr('已按知识依赖重排')}
                  </span>
                )}
              </h2>
              <p className={s.sectionSub}>
                {workspace.dynamic_roadmap.summary || tr('根据概念先后依赖自动编排，直接生效无需审批，点击任意节点立即开讲。')}
              </p>
            </div>
            <div className={s.headActions}>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => setIntentOpen(v => !v)}
              >
                <SlidersHorizontal size={14} aria-hidden />
                <span>{tr('调整顺序 / 补充目标')}</span>
              </Button>
            </div>
          </div>

          {intentOpen && (
            <div className={s.intentBox}>
              <input
                type="text"
                className={s.intentInput}
                value={userIntent}
                onChange={e => setUserIntent(e.target.value)}
                placeholder={tr('例如：两周后要考矩阵分解，基础概念我已经学过，重点攻破应用题')}
                onKeyDown={e => {
                  if (e.key === 'Enter') void handleReprepare(true)
                }}
              />
              <Button size="sm" variant="primary" disabled={preparing} onClick={() => void handleReprepare(true)}>
                {preparing ? <Loader2 size={14} className={s.spin} aria-hidden /> : <Compass size={14} aria-hidden />}
                <span>{tr('按目标重排')}</span>
              </Button>
            </div>
          )}

          {preparing && workspace.dynamic_roadmap.steps.length === 0 ? (
            <div className={s.preparingRow} role="status">
              <Loader2 size={15} className={s.spin} aria-hidden />
              <span>{tr('正在分析目录结构与概念依赖，生成动态学习路线…')}</span>
            </div>
          ) : (
            <ol className={s.routeList}>
              {workspace.dynamic_roadmap.steps.map(step => {
                const ch = chapterMap.get(step.chapter_id)
                const prereqNames = step.prerequisites
                  .map(pid => chapterMap.get(pid)?.title)
                  .filter(Boolean) as string[]
                return (
                  <li
                    key={step.chapter_id}
                    className={s.routeStep}
                    data-skippable={step.skippable ? 'true' : undefined}
                    data-priority={step.priority}
                  >
                    <div className={s.stepOrder}>{step.order}</div>
                    <div className={s.stepBody}>
                      <div className={s.stepTitleRow}>
                        <span className={s.stepTitle}>{step.title}</span>
                        <span className={s.stepBadge} data-priority={step.skippable ? 'skip' : step.priority}>
                          {priorityLabel(step.priority, step.skippable)}
                        </span>
                        {ch?.has_mindmap && (
                          <span className={s.stepDoneBadge}>
                            <CheckCircle2 size={11} aria-hidden />
                            {tr('已有导图')}
                          </span>
                        )}
                        {ch?.page_start && ch?.page_end && (
                          <span className={s.stepPages}>P.{ch.page_start}–{ch.page_end}</span>
                        )}
                      </div>
                      <p className={s.stepReason}>{step.skip_reason || step.reason}</p>
                      {prereqNames.length > 0 && (
                        <p className={s.stepPrereq}>
                          {tr('建议前置：')} {prereqNames.join(' · ')}
                        </p>
                      )}
                    </div>
                    <Button
                      size="sm"
                      variant={step.skippable ? 'ghost' : 'secondary'}
                      onClick={() => openChapterCoach(step.chapter_id)}
                    >
                      <span>{step.skippable ? tr('按需进入') : tr('进入本章')}</span>
                      <ArrowRight size={13} aria-hidden />
                    </Button>
                  </li>
                )
              })}
            </ol>
          )}
        </section>
      )}
    </div>
  )
}
