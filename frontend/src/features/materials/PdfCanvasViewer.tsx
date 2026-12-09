import { useEffect, useRef, useState } from 'react'
import { ChevronLeft, ChevronRight, FileText, Loader2, Sparkles, ZoomIn, ZoomOut } from 'lucide-react'
import { tr, trf } from '../../i18n'
import { materialFileUrl } from '../../services/materialApi'
import { captureApiSession } from '../../services/sessionScope'
import { Button } from '../../ui'
import s from './pdfViewer.module.css'

interface PdfViewerProps {
  materialId: number
  targetPage?: number | null
  targetPageKey?: number
  onPageChange?: (page: number, total: number) => void
  onFallbackText?: () => void
  onSelection?: (text: string, page: number) => void
  onAskCurrentPage?: (payload: { blob: Blob; page: number; totalPages: number }) => void | Promise<void>
  /** Let the material reader own vertical scrolling; side panels keep an internal stage. */
  embedded?: boolean
}

type PdfModule = typeof import('pdfjs-dist')
type PdfDocumentProxy = Awaited<ReturnType<PdfModule['getDocument']>['promise']>

let pdfjsPromise: Promise<PdfModule> | null = null
async function loadPdfjs(): Promise<PdfModule> {
  if (!pdfjsPromise) {
    pdfjsPromise = import('pdfjs-dist').then(mod => {
      mod.GlobalWorkerOptions.workerSrc = new URL(
        'pdfjs-dist/build/pdf.worker.min.mjs',
        import.meta.url,
      ).toString()
      return mod
    })
  }
  return pdfjsPromise
}

export function PdfCanvasViewer({ materialId, targetPage, targetPageKey, onPageChange, onFallbackText, onSelection, onAskCurrentPage, embedded = false }: PdfViewerProps) {
  const [doc, setDoc] = useState<PdfDocumentProxy | null>(null)
  const [numPages, setNumPages] = useState(0)
  const [page, setPage] = useState(1)
  const [pageInput, setPageInput] = useState('1')
  const [scale, setScale] = useState(1.1)
  const [loading, setLoading] = useState(true)
  const [rendering, setRendering] = useState(false)
  const [capturing, setCapturing] = useState(false)
  const [error, setError] = useState('')
  const [stageWidth, setStageWidth] = useState(0)

  const stageRef = useRef<HTMLDivElement | null>(null)
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const textLayerRef = useRef<HTMLDivElement | null>(null)
  const docMaterialRef = useRef<number | null>(null)
  const renderSettledRef = useRef<Promise<void>>(Promise.resolve())

  useEffect(() => {
    let active = true
    let loadedDoc: PdfDocumentProxy | null = null
    let loadingTask: ReturnType<PdfModule['getDocument']> | null = null
    const session = captureApiSession()
    const abort = new AbortController()
    const onSessionAbort = () => abort.abort()
    session.signal.addEventListener('abort', onSessionAbort)

    setLoading(true)
    setError('')
    setDoc(null)
    setPage(1)
    setPageInput('1')
    setNumPages(0)
    setScale(1.1)
    setStageWidth(0)
    setRendering(false)

    const headers: Record<string, string> = {}
    if (session.userId !== null) headers['X-Mnemox-User-Id'] = String(session.userId)

    void fetch(materialFileUrl(materialId), {
      credentials: 'include',
      headers,
      signal: abort.signal,
    })
      .then(async res => {
        if (!res.ok) throw new Error(res.status === 404 ? tr('未找到 PDF 原件文件') : tr('加载 PDF 原件失败'))
        const buf = await res.arrayBuffer()
        const pdfjs = await loadPdfjs()
        if (!active || abort.signal.aborted) return
        loadingTask = pdfjs.getDocument({ data: new Uint8Array(buf) })
        const pdfDoc = await loadingTask.promise
        if (!active) {
          void pdfDoc.destroy()
          return
        }
        loadedDoc = pdfDoc
        docMaterialRef.current = materialId
        setDoc(pdfDoc)
        setNumPages(pdfDoc.numPages)
        const initial = targetPage && targetPage >= 1
          ? Math.min(pdfDoc.numPages, Math.floor(targetPage))
          : 1
        setPage(initial)
        setPageInput(String(initial))
        onPageChange?.(initial, pdfDoc.numPages)
      })
      .catch(err => {
        if (!active || abort.signal.aborted) return
        setError(err instanceof Error ? err.message : tr('无法渲染 PDF 原件'))
      })
      .finally(() => {
        if (active) setLoading(false)
      })

    return () => {
      active = false
      session.signal.removeEventListener('abort', onSessionAbort)
      abort.abort()
      docMaterialRef.current = null
      if (loadedDoc) void loadedDoc.destroy()
      else if (loadingTask) void loadingTask.destroy()
    }
  }, [materialId])

  useEffect(() => {
    if (!doc || !targetPage || targetPage < 1) return
    const clamped = Math.max(1, Math.min(doc.numPages, Math.floor(targetPage)))
    setPage(clamped)
    setPageInput(String(clamped))
  }, [doc, targetPage, targetPageKey])

  useEffect(() => {
    const stage = stageRef.current
    if (!stage) return
    let active = true
    let timer: ReturnType<typeof setTimeout> | undefined
    const measure = () => {
      if (active) setStageWidth(stage.clientWidth)
    }
    measure()
    const observer = new ResizeObserver(() => {
      clearTimeout(timer)
      timer = setTimeout(measure, 100)
    })
    observer.observe(stage)
    return () => {
      active = false
      clearTimeout(timer)
      observer.disconnect()
    }
  }, [loading, error, materialId])

  useEffect(() => {
    if (!doc || docMaterialRef.current !== materialId || stageWidth <= 28 || !canvasRef.current || !textLayerRef.current) return
    let cancelled = false
    let renderTask: { cancel: () => void; promise: Promise<void> } | null = null
    let textLayerCancel: (() => void) | null = null

    setRendering(true)
    onPageChange?.(page, doc.numPages)

    const previousRender = renderSettledRef.current
    const work = doc.getPage(page).then(async pdfPage => {
      // Cancellation is asynchronous in pdf.js. Do not reuse the canvas until
      // the preceding render has actually settled.
      await previousRender
      if (cancelled || !canvasRef.current || !textLayerRef.current) return
      const pdfjs = await loadPdfjs()
      if (cancelled || !canvasRef.current || !textLayerRef.current) return

      const baseViewport = pdfPage.getViewport({ scale: 1 })
      const fitScale = (stageWidth - 28) / baseViewport.width
      const effectiveScale = Math.min(3, fitScale * scale)
      const viewport = pdfPage.getViewport({ scale: effectiveScale })

      const dpr = Math.min(window.devicePixelRatio || 1, 2)
      const canvas = canvasRef.current
      canvas.width = Math.floor(viewport.width * dpr)
      canvas.height = Math.floor(viewport.height * dpr)
      canvas.style.width = `${Math.floor(viewport.width)}px`
      canvas.style.height = `${Math.floor(viewport.height)}px`

      const ctx = canvas.getContext('2d')
      if (!ctx) return
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)

      renderTask = pdfPage.render({ canvasContext: ctx, viewport })
      await renderTask.promise
      if (cancelled || !textLayerRef.current) return

      const layerEl = textLayerRef.current
      layerEl.innerHTML = ''
      layerEl.style.width = `${Math.floor(viewport.width)}px`
      layerEl.style.height = `${Math.floor(viewport.height)}px`
      layerEl.style.setProperty('--scale-factor', String(viewport.scale))

      const textContent = await pdfPage.getTextContent()
      if (cancelled) return
      const textLayer = new pdfjs.TextLayer({
        textContentSource: textContent,
        container: layerEl,
        viewport,
      })
      textLayerCancel = () => textLayer.cancel()
      await textLayer.render()
    }).catch(() => {
      // Cancelled page switch or transient render abort
    }).finally(() => {
      if (!cancelled) setRendering(false)
    })
    renderSettledRef.current = work

    return () => {
      cancelled = true
      try { renderTask?.cancel() } catch { /* ignore */ }
      try { textLayerCancel?.() } catch { /* ignore */ }
    }
  }, [doc, page, scale, stageWidth, materialId])

  const goTo = (nextPage: number) => {
    if (!numPages) return
    const clamped = Math.max(1, Math.min(numPages, Math.floor(nextPage)))
    setPage(clamped)
    setPageInput(String(clamped))
  }

  const reportSelection = () => {
    if (!onSelection || !textLayerRef.current) return
    const sel = window.getSelection()
    if (!sel || sel.isCollapsed) return
    const anchor = sel.anchorNode
    if (!anchor || !textLayerRef.current.contains(anchor)) return
    const picked = sel.toString().replace(/\s+/g, ' ').trim()
    if (picked.length >= 2) onSelection(picked.slice(0, 1200), page)
  }

  const handleAskCurrentPage = async () => {
    if (!onAskCurrentPage || capturing || loading || rendering || !canvasRef.current) return
    setCapturing(true)
    try {
      const canvas = canvasRef.current
      const blob = await new Promise<Blob | null>(resolve => {
        if (typeof canvas.toBlob === 'function') {
          canvas.toBlob(resolve, 'image/jpeg', 0.88)
        } else {
          resolve(null)
        }
      })
      if (!blob) return
      await onAskCurrentPage({ blob, page, totalPages: numPages })
    } finally {
      setCapturing(false)
    }
  }

  if (loading) {
    return <div className={s.state}>{tr('正在加载 PDF 原件…')}</div>
  }

  if (error) {
    return (
      <div className={s.state}>
        <p>{error}</p>
        {onFallbackText && (
          <Button size="sm" variant="secondary" icon={<FileText />} onClick={onFallbackText}>
            {tr('查看提取文本')}
          </Button>
        )}
      </div>
    )
  }

  return (
    <div className={s.wrap} data-embedded={embedded || undefined}>
      <div className={s.bar}>
        <div className={s.group}>
          <button
            type="button"
            className={s.btn}
            disabled={page <= 1}
            aria-label={tr('上一页')}
            onClick={() => goTo(page - 1)}
          >
            <ChevronLeft size={14} aria-hidden />
          </button>
          <form
            className={s.pageForm}
            onSubmit={e => {
              e.preventDefault()
              const parsed = Number(pageInput)
              if (Number.isFinite(parsed)) goTo(parsed)
              else setPageInput(String(page))
            }}
          >
            <input
              type="text"
              inputMode="numeric"
              aria-label={tr('当前页码')}
              className={s.pageInput}
              value={pageInput}
              onChange={e => setPageInput(e.target.value)}
              onBlur={() => setPageInput(String(page))}
            />
            <span className={s.pageTotal}>/ {numPages}</span>
          </form>
          <button
            type="button"
            className={s.btn}
            disabled={page >= numPages}
            aria-label={tr('下一页')}
            onClick={() => goTo(page + 1)}
          >
            <ChevronRight size={14} aria-hidden />
          </button>
        </div>

        <div className={s.group}>
          <button
            type="button"
            className={s.btn}
            disabled={scale <= 0.65}
            aria-label={tr('缩小页面')}
            onClick={() => setScale(v => Math.max(0.6, +(v - 0.15).toFixed(2)))}
          >
            <ZoomOut size={14} aria-hidden />
          </button>
          <button
            type="button"
            className={s.scaleLabel}
            title={tr('重置缩放')}
            onClick={() => setScale(1.0)}
          >
            {Math.round(scale * 100)}%
          </button>
          <button
            type="button"
            className={s.btn}
            disabled={scale >= 2.2}
            aria-label={tr('放大页面')}
            onClick={() => setScale(v => Math.min(2.2, +(v + 0.15).toFixed(2)))}
          >
            <ZoomIn size={14} aria-hidden />
          </button>
        </div>

        <div className={s.barEnd}>
          {rendering && <span className={s.hint}>{trf('第 {0} 页渲染中…', [page])}</span>}
          {onAskCurrentPage && (
            <button
              type="button"
              className={s.askPageBtn}
              disabled={loading || rendering || capturing || numPages === 0}
              onClick={() => void handleAskCurrentPage()}
            >
              {capturing ? <Loader2 size={13} className={s.spin} aria-hidden /> : <Sparkles size={13} aria-hidden />}
              <span>{capturing ? tr('正在截取当前页…') : tr('让教练看当前页')}</span>
            </button>
          )}
        </div>
      </div>

      <div className={s.stage} ref={stageRef} onMouseUp={reportSelection}>
        <div className={s.pageFrame}>
          <canvas ref={canvasRef} className={s.canvas} />
          <div ref={textLayerRef} className={s.textLayer} />
        </div>
      </div>
    </div>
  )
}
