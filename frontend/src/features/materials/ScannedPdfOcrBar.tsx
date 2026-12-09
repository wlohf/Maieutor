import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { AlertCircle, Loader2, ScanText, Settings2, Square } from 'lucide-react'
import { qk, queryClient } from '../../app/queryClient'
import { useShell } from '../../app/shell/shellStore'
import { tr, trf } from '../../i18n'
import { getApiErrorMessage } from '../../services/apiClient'
import {
  cancelMaterialOcrJob,
  getMaterialOcrStatus,
  startMaterialOcr,
  type MaterialChapter,
  type MaterialItem,
  type MaterialOcrStatus,
} from '../../services/materialApi'
import { Button, toast } from '../../ui'
import { kindOf } from './materialModel'
import s from './materials.module.css'

export interface ScannedPdfOcrBarProps {
  material: MaterialItem
  chapters?: MaterialChapter[]
  currentPage?: number
  compact?: boolean
  onOcrCompleted?: () => void
}

const POLL_INTERVAL_MS = 2500

export function ScannedPdfOcrBar({
  material,
  chapters = [],
  currentPage,
  compact = false,
  onOcrCompleted,
}: ScannedPdfOcrBarProps) {
  const isPdf = kindOf(material) === 'pdf'
  const [ocrStatus, setOcrStatus] = useState<MaterialOcrStatus | null>(null)
  const [busyAction, setBusyAction] = useState<string | null>(null)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)
  const [manualChapterId, setManualChapterId] = useState<number | null>(null)

  const wasRunningRef = useRef(false)
  const onOcrCompletedRef = useRef(onOcrCompleted)
  onOcrCompletedRef.current = onOcrCompleted

  const invalidateAfterOcr = useCallback((materialId: number) => {
    void queryClient.invalidateQueries({ queryKey: qk.materials })
    void queryClient.invalidateQueries({ queryKey: ['materials', 'detail', materialId] })
    void queryClient.invalidateQueries({ queryKey: ['materials', materialId, 'chapters'] })
    void queryClient.invalidateQueries({ queryKey: ['material', 'workspace', materialId] })
    onOcrCompletedRef.current?.()
  }, [])

  // Reset state and passively load OCR status when material changes
  useEffect(() => {
    setOcrStatus(null)
    setErrorMsg(null)
    setBusyAction(null)
    setManualChapterId(null)
    wasRunningRef.current = false

    if (!isPdf || typeof getMaterialOcrStatus !== 'function') return
    let cancelled = false
    void getMaterialOcrStatus(material.id)
      .then(status => {
        if (cancelled) return
        setOcrStatus(status)
        if (status?.active_job?.status === 'running') {
          wasRunningRef.current = true
        }
      })
      .catch(() => {
        // Passive load: silently ignore transient or unavailable endpoint errors
      })
    return () => {
      cancelled = true
    }
  }, [material.id, isPdf])

  const activeJob = ocrStatus?.active_job?.status === 'running' ? ocrStatus.active_job : null
  const isRunning = Boolean(activeJob)

  // Poll every 2.5s while a job is running; stop and invalidate when finished
  useEffect(() => {
    if (!isPdf || !isRunning || typeof getMaterialOcrStatus !== 'function') return
    let cancelled = false
    const timer = window.setInterval(() => {
      void getMaterialOcrStatus(material.id)
        .then(status => {
          if (cancelled || !status) return
          setOcrStatus(status)
          const stillRunning = status.active_job?.status === 'running'
          if (wasRunningRef.current && !stillRunning) {
            wasRunningRef.current = false
            invalidateAfterOcr(material.id)
          }
        })
        .catch(() => {
          // Keep polling quietly on transient network hiccup
        })
    }, POLL_INTERVAL_MS)

    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [material.id, isPdf, isRunning, invalidateAfterOcr])

  // Top-level or page-bearing chapters for thick-doc chapter OCR
  const selectableChapters = useMemo(() => {
    if (!chapters.length) return []
    const withPages = chapters.filter(c => c.page_start != null || c.page_end != null)
    return withPages.length > 0 ? withPages : chapters
  }, [chapters])

  const selectedChapter = useMemo(() => {
    if (!selectableChapters.length) return null
    if (manualChapterId != null) {
      const found = selectableChapters.find(c => c.id === manualChapterId)
      if (found) return found
    }
    if (currentPage != null && currentPage >= 1) {
      const covering = selectableChapters.find(
        c =>
          c.page_start != null &&
          c.page_end != null &&
          currentPage >= c.page_start &&
          currentPage <= c.page_end,
      )
      if (covering) return covering
    }
    return selectableChapters[0]
  }, [selectableChapters, manualChapterId, currentPage])

  if (!isPdf) return null

  const isVisible =
    material.outline_status === 'scanned' ||
    Boolean(ocrStatus?.is_scanned) ||
    isRunning

  if (!isVisible) return null

  const pageCount = ocrStatus?.page_count ?? material.page_count ?? 0
  const recognizedPages = ocrStatus?.recognized_pages ?? 0
  const thinThreshold = ocrStatus?.thin_doc_threshold ?? 15
  const isThin = pageCount > 0 && pageCount <= thinThreshold

  const startJob = async (
    actionKey: string,
    body: {
      scope: 'full' | 'chapter' | 'toc' | 'pages'
      chapter_id?: number
      start_page?: number
      end_page?: number
    },
  ) => {
    if (busyAction || typeof startMaterialOcr !== 'function') return
    setBusyAction(actionKey)
    setErrorMsg(null)
    try {
      const res = await startMaterialOcr(material.id, body)
      if (res.status) {
        setOcrStatus(res.status)
      }
      if (res.job?.status === 'running' || res.status?.active_job?.status === 'running') {
        wasRunningRef.current = true
      } else {
        wasRunningRef.current = false
        invalidateAfterOcr(material.id)
      }
    } catch (err) {
      const msg = getApiErrorMessage(err, tr('启动视觉识别失败，请检查模型配置后重试'))
      setErrorMsg(msg)
      toast.error(msg)
    } finally {
      setBusyAction(null)
    }
  }

  const handleCancel = async () => {
    if (!activeJob || busyAction || typeof cancelMaterialOcrJob !== 'function') return
    setBusyAction('cancel')
    try {
      const res = await cancelMaterialOcrJob(material.id, activeJob.id)
      wasRunningRef.current = false
      setOcrStatus(prev =>
        prev
          ? {
              ...prev,
              active_job: null,
              latest_job: res.job ?? prev.latest_job,
            }
          : prev,
      )
      invalidateAfterOcr(material.id)
      toast.info(tr('已停止识别，已识别页会自动保留'))
    } catch (err) {
      toast.error(getApiErrorMessage(err, tr('停止识别失败，请稍后重试')))
    } finally {
      setBusyAction(null)
    }
  }

  const openAiSettings = () => {
    useShell.getState().openSettings('ai')
  }

  const progressPct =
    activeJob && activeJob.total_pages > 0
      ? Math.min(100, Math.round((activeJob.completed_pages / activeJob.total_pages) * 100))
      : 0

  const latestFailedMsg =
    !isRunning && !errorMsg && ocrStatus?.latest_job?.status === 'failed'
      ? ocrStatus.latest_job.error_message || tr('上次视觉识别未完成，请检查模型配置后重试')
      : null

  const chapterButtonLabel = (() => {
    if (!selectedChapter) return ''
    if (selectedChapter.page_start != null && selectedChapter.page_end != null) {
      const span = Math.max(1, selectedChapter.page_end - selectedChapter.page_start + 1)
      return trf('识别本章（第 {0}–{1} 页 · 共 {2} 页）', [
        selectedChapter.page_start,
        selectedChapter.page_end,
        span,
      ])
    }
    return trf('识别本章（{0}）', [selectedChapter.title])
  })()

  return (
    <div
      className={s.ocrBar}
      data-compact={compact || undefined}
      data-running={isRunning || undefined}
      role="region"
      aria-label={tr('扫描版 PDF 视觉识别')}
    >
      <div className={s.ocrTop}>
        <div className={s.ocrSummary}>
          <ScanText size={14} className={s.ocrIcon} aria-hidden />
          <span className={s.ocrSummaryText}>
            {trf('扫描版 PDF · 共 {0} 页 · 已缓存 {1} 页', [pageCount, recognizedPages])}
          </span>
        </div>

        {isRunning && activeJob ? (
          <div className={s.ocrActions}>
            <span className={s.ocrKeepHint}>{tr('已识别页会自动保留')}</span>
            <Button
              size="sm"
              variant="secondary"
              disabled={busyAction !== null}
              loading={busyAction === 'cancel'}
              icon={<Square size={12} />}
              onClick={() => void handleCancel()}
            >
              {tr('停止识别')}
            </Button>
          </div>
        ) : (
          <div className={s.ocrActions}>
            {isThin ? (
              <Button
                size="sm"
                variant="primary"
                disabled={busyAction !== null}
                loading={busyAction === 'full'}
                onClick={() => void startJob('full', { scope: 'full' })}
              >
                {trf('全文转为可搜索文本（{0} 页）', [pageCount])}
              </Button>
            ) : selectableChapters.length === 0 ? (
              <Button
                size="sm"
                variant="primary"
                disabled={busyAction !== null}
                loading={busyAction === 'toc'}
                onClick={() => void startJob('toc', { scope: 'toc' })}
              >
                {tr('先识别目录页（前 8 页）')}
              </Button>
            ) : (
              <>
                {!compact && selectableChapters.length > 1 && selectedChapter && (
                  <select
                    className={s.ocrChapterSelect}
                    aria-label={tr('选择要识别的章节')}
                    value={selectedChapter.id}
                    disabled={busyAction !== null}
                    onChange={e => setManualChapterId(Number(e.target.value))}
                  >
                    {selectableChapters.map(ch => (
                      <option key={ch.id} value={ch.id}>
                        {ch.page_start != null && ch.page_end != null
                          ? `${ch.title} (P.${ch.page_start}–${ch.page_end})`
                          : ch.title}
                      </option>
                    ))}
                  </select>
                )}
                {selectedChapter && (
                  <Button
                    size="sm"
                    variant="primary"
                    disabled={busyAction !== null}
                    loading={busyAction === 'chapter'}
                    onClick={() =>
                      void startJob('chapter', {
                        scope: 'chapter',
                        chapter_id: selectedChapter.id,
                      })
                    }
                  >
                    {chapterButtonLabel}
                  </Button>
                )}
              </>
            )}

            {currentPage != null && currentPage >= 1 && (
              <Button
                size="sm"
                variant="secondary"
                disabled={busyAction !== null}
                loading={busyAction === 'page'}
                onClick={() =>
                  void startJob('page', {
                    scope: 'pages',
                    start_page: currentPage,
                    end_page: currentPage,
                  })
                }
              >
                {tr('仅识别当前页')}
              </Button>
            )}
          </div>
        )}
      </div>

      {isRunning && activeJob && (
        <div className={s.ocrProgressWrap}>
          <div
            className={s.ocrProgressTrack}
            role="progressbar"
            aria-label={tr('OCR 识别进度')}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={progressPct}
          >
            <div className={s.ocrProgressFill} style={{ width: `${Math.max(4, progressPct)}%` }} />
          </div>
          <span className={s.ocrProgressText}>
            <Loader2 size={12} className={s.ocrSpin} aria-hidden />
            {trf('已识别 {0} / {1} 页', [activeJob.completed_pages, activeJob.total_pages])}
          </span>
        </div>
      )}

      {(errorMsg || latestFailedMsg) && (
        <div className={s.ocrErrorRow} role="alert">
          <AlertCircle size={13} aria-hidden />
          <span className={s.ocrErrorText}>{errorMsg || latestFailedMsg}</span>
          <button type="button" className={s.ocrConfigLink} onClick={openAiSettings}>
            <Settings2 size={12} aria-hidden />
            <span>{tr('去配置视觉 OCR 模型')}</span>
          </button>
        </div>
      )}
    </div>
  )
}
