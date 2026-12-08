import { useMemo } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowRight, BookOpen, ClipboardCheck, FileWarning, GitBranch, History, Sparkles, X } from 'lucide-react'
import { tr, trf } from '../../i18n'
import { getMaterialWorkspace, saveChapterMindmap, type MaterialWorkspace } from '../../services/materialApi'
import { listConversations, type ConversationStudyMode } from '../../services/conversationApi'
import { getConversationPath } from '../../services/conversationRoute'
import { Button, Notice, Skeleton } from '../../ui'
import { RichVisualBlock } from '../../ui/RichVisualBlock'
import s from './chapterFocus.module.css'

export function ChapterFocusHero({
  materialId,
  chapterId,
  busy,
  onStartMode,
  onExit,
}: {
  materialId: number
  chapterId: number
  busy: boolean
  onStartMode: (mode: 'guided' | 'diagnostic', meta: { materialTitle: string; chapterTitle: string }) => void
  onExit: () => void
}) {
  const navigate = useNavigate()
  const qc = useQueryClient()

  const workspaceQuery = useQuery<MaterialWorkspace>({
    queryKey: ['material', 'workspace', materialId],
    queryFn: () => getMaterialWorkspace(materialId),
    staleTime: 20_000,
  })

  const recentConvQuery = useQuery({
    queryKey: ['conversations', 'chapter', chapterId],
    queryFn: () => listConversations({ chapter_id: chapterId, archived: false, limit: 1 }),
    staleTime: 10_000,
  })

  const workspace = workspaceQuery.data
  const chapter = useMemo(
    () => workspace?.chapters.find(ch => ch.id === chapterId) ?? null,
    [workspace?.chapters, chapterId],
  )
  const latestConv = recentConvQuery.data?.[0] ?? null

  if (workspaceQuery.isLoading) {
    return (
      <div className={s.heroCard}>
        <Skeleton height={22} width="55%" />
        <Skeleton height={80} radius={10} />
      </div>
    )
  }

  if (!workspace || !chapter) {
    return null
  }

  const pageLabel = chapter.page_start && chapter.page_end
    ? `P.${chapter.page_start}–${chapter.page_end}`
    : chapter.page_start
      ? `P.${chapter.page_start}`
      : null

  return (
    <section className={s.heroCard} aria-label={tr('单章聚焦学习入口')}>
      <header className={s.heroHead}>
        <div className={s.breadcrumb}>
          <BookOpen size={14} aria-hidden />
          <span>《{workspace.title}》</span>
          {pageLabel && <span className={s.pageChip}>{pageLabel}</span>}
        </div>
        <div className={s.headActions}>
          <button
            type="button"
            className={s.linkBtn}
            onClick={() => navigate(`/materials?id=${materialId}&view=mindmap`)}
          >
            <GitBranch size={13} aria-hidden />
            <span>{tr('查看全书导图')}</span>
          </button>
          <button type="button" className={s.closeBtn} onClick={onExit} aria-label={tr('切换自由对话')}>
            <X size={14} aria-hidden />
          </button>
        </div>
      </header>

      <h1 className={s.chapterTitle}>{chapter.title}</h1>
      <p className={s.chapterHint}>
        {chapter.content_status === 'pending'
          ? tr('已聚焦本章：开始后系统仅按需提取本章页码内容并附 300 字全书定位锚点，不会载入无关章节。')
          : tr('已聚焦本章正文与前后章定位锚点，选择你当前的基础直接开始：')}
      </p>

      {workspace.is_scanned && (
        <Notice tone="warning" title={tr('扫描版 PDF 提示')}>
          <p>
            <FileWarning size={14} className={s.inlineIcon} aria-hidden />
            {tr('当前章节暂无可选文字层，可以直接把课本页截图粘贴进下方输入框让教练逐节讲解。')}
          </p>
        </Notice>
      )}

      {latestConv && (
        <div className={s.resumeStrip}>
          <History size={14} aria-hidden />
          <span>{trf('本章已有学习对话「{0}」', [latestConv.title])}</span>
          <Button
            size="sm"
            variant="secondary"
            onClick={() => navigate(getConversationPath(latestConv.id))}
          >
            <span>{tr('继续上次对话')}</span>
            <ArrowRight size={13} aria-hidden />
          </Button>
        </div>
      )}

      {chapter.mindmap_source && (
        <div className={s.mindmapPreview}>
          <RichVisualBlock
            lang="mindmap"
            kind="mermaid"
            autoPreview
            code={chapter.mindmap_source}
            onSaveMindmap={async nextSource => {
              await saveChapterMindmap(materialId, chapterId, nextSource)
              void qc.invalidateQueries({ queryKey: ['material', 'workspace', materialId] })
            }}
          >
            <pre>{chapter.mindmap_source}</pre>
          </RichVisualBlock>
        </div>
      )}

      <div className={s.entryButtons}>
        <Button
          variant="primary"
          disabled={busy}
          onClick={() => onStartMode('guided', { materialTitle: workspace.title, chapterTitle: chapter.title })}
        >
          <Sparkles size={15} aria-hidden />
          <span>{tr('从头带我学（零基础）')}</span>
        </Button>
        <Button
          variant="secondary"
          disabled={busy}
          onClick={() => onStartMode('diagnostic', { materialTitle: workspace.title, chapterTitle: chapter.title })}
        >
          <ClipboardCheck size={15} aria-hidden />
          <span>{tr('我学过，直接测漏')}</span>
        </Button>
      </div>
    </section>
  )
}

export function ChapterFocusBanner({
  materialId,
  chapterId,
  studyMode,
}: {
  materialId: number
  chapterId: number
  studyMode?: ConversationStudyMode | null
}) {
  const navigate = useNavigate()
  const workspaceQuery = useQuery<MaterialWorkspace>({
    queryKey: ['material', 'workspace', materialId],
    queryFn: () => getMaterialWorkspace(materialId),
    staleTime: 60_000,
  })
  const workspace = workspaceQuery.data
  const chapter = workspace?.chapters.find(ch => ch.id === chapterId)
  if (!workspace || !chapter) return null

  const modeTag = studyMode === 'diagnostic'
    ? tr('测漏模式')
    : studyMode === 'guided'
      ? tr('零基础精讲')
      : tr('单章聚焦')

  return (
    <div className={s.activeBanner} role="region" aria-label={tr('当前聚焦章节')}>
      <BookOpen size={14} aria-hidden />
      <span className={s.activeBannerText}>
        <strong>{chapter.title}</strong>
        <span className={s.activeBannerBook}> · 《{workspace.title}》</span>
        {chapter.page_start && chapter.page_end && (
          <span className={s.pageChip}>P.{chapter.page_start}–{chapter.page_end}</span>
        )}
      </span>
      <span className={s.modeBadge}>{modeTag}</span>
      <button
        type="button"
        className={s.linkBtn}
        onClick={() => navigate(`/materials?id=${materialId}&view=mindmap`)}
      >
        <GitBranch size={13} aria-hidden />
        <span>{tr('全书总导图')}</span>
      </button>
    </div>
  )
}
