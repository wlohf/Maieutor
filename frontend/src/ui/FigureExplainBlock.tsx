import { useMemo, useState } from 'react'
import { Crosshair, ExternalLink, GripVertical, Image as ImageIcon, LayoutGrid, Maximize2, NotebookPen, ScanSearch } from 'lucide-react'
import { tr } from '../i18n'
import { clearChatBlockDragState, requestInsertBlockToNotes, writeChatBlockDragData } from '../lib/chatBlockDrag'
import { ImageLightbox } from './ImageLightbox'
import s from './figureExplain.module.css'

export interface FigureRegion {
  label: string
  bbox: [number, number, number, number]
  explanation: string
}

export interface FigureExplainSpec {
  src: string
  title?: string
  caption?: string
  materialId?: number | null
  defaultView?: 'overview' | 'split'
  regions: FigureRegion[]
}

const MATERIAL_URL_ID_RE = /^\/api\/materials\/(\d+)\/(?:file|assets\/|image-crop)/i

export function extractMaterialIdFromImageUrl(src: string): number | null {
  const match = MATERIAL_URL_ID_RE.exec((src || '').trim())
  if (!match) return null
  const id = Number(match[1])
  return Number.isSafeInteger(id) && id > 0 ? id : null
}

export function isSafeFigureSrc(raw: string): boolean {
  const src = (raw || '').trim()
  if (!src || /[\r\n\0]/.test(src)) return false
  if (src.startsWith('/api/materials/') || src.startsWith('/api/uploads/')) {
    return !src.includes('..')
  }
  if (/^https:\/\//i.test(src)) return true
  return false
}

function normalizeBbox(raw: unknown): [number, number, number, number] | null {
  if (!Array.isArray(raw) || raw.length < 4) return null
  const nums = raw.slice(0, 4).map(v => Number(v))
  if (nums.some(n => !Number.isFinite(n))) return null
  let [x, y, w, h] = nums
  // Tolerate 0..100 percentage coordinates if a model emits them.
  const maxVal = Math.max(Math.abs(x), Math.abs(y), Math.abs(w), Math.abs(h))
  if (maxVal > 1 && maxVal <= 100) {
    x /= 100
    y /= 100
    w /= 100
    h /= 100
  }
  if (w <= 0 || h <= 0) return null
  x = Math.min(0.96, Math.max(0, x))
  y = Math.min(0.96, Math.max(0, y))
  w = Math.min(1 - x, Math.max(0.04, w))
  h = Math.min(1 - y, Math.max(0.04, h))
  return [x, y, w, h]
}

export function parseFigureExplainSpec(
  rawCode: string,
  resolveImageSrc?: (src: string) => string,
): FigureExplainSpec | null {
  const cleaned = rawCode
    .trim()
    .replace(/,\s*([}\]])/g, '$1')
  if (!cleaned) return null
  let parsed: unknown
  try {
    parsed = JSON.parse(cleaned)
  } catch {
    return null
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null
  const obj = parsed as Record<string, unknown>
  const rawSrc = typeof obj.src === 'string'
    ? obj.src.trim()
    : typeof obj.image_url === 'string'
      ? obj.image_url.trim()
      : ''
  if (!rawSrc) return null
  const resolvedSrc = resolveImageSrc ? resolveImageSrc(rawSrc) : rawSrc
  if (!isSafeFigureSrc(resolvedSrc)) return null

  const rawMaterialId = obj.material_id ?? obj.materialId
  const explicitMaterialId = typeof rawMaterialId === 'number' && Number.isSafeInteger(rawMaterialId) && rawMaterialId > 0
    ? rawMaterialId
    : null
  const materialId = explicitMaterialId ?? extractMaterialIdFromImageUrl(resolvedSrc)

  const regions: FigureRegion[] = []
  if (Array.isArray(obj.regions)) {
    for (const entry of obj.regions.slice(0, 12)) {
      if (!entry || typeof entry !== 'object' || Array.isArray(entry)) continue
      const item = entry as Record<string, unknown>
      const bbox = normalizeBbox(item.bbox)
      const label = typeof item.label === 'string' ? item.label.trim() : ''
      const explanation = typeof item.explanation === 'string' ? item.explanation.trim() : ''
      if (!bbox || (!label && !explanation)) continue
      regions.push({
        label: label || `区域 ${regions.length + 1}`,
        bbox,
        explanation,
      })
    }
  }

  const defaultViewRaw = obj.default_view ?? obj.defaultView
  const defaultView = defaultViewRaw === 'split' ? 'split' : 'overview'

  return {
    src: resolvedSrc,
    title: typeof obj.title === 'string' ? obj.title.trim() : undefined,
    caption: typeof obj.caption === 'string' ? obj.caption.trim() : undefined,
    materialId,
    defaultView,
    regions,
  }
}

function CroppedRegionPreview({
  src,
  alt,
  bbox,
  naturalSize,
}: {
  src: string
  alt: string
  bbox: [number, number, number, number]
  naturalSize: { w: number; h: number } | null
}) {
  const [x, y, w, h] = bbox
  const rawAspect = naturalSize && naturalSize.w > 0 && naturalSize.h > 0
    ? (w * naturalSize.w) / (h * naturalSize.h)
    : (w * 16) / (h * 10)
  // Keep extreme aspect ratios legible inside split cards.
  const clampedAspect = Math.min(3.2, Math.max(0.6, rawAspect))
  return (
    <div
      className={s.cropViewport}
      style={{ aspectRatio: `${clampedAspect}` }}
    >
      <img
        src={src}
        alt={alt}
        className={s.cropImage}
        loading="lazy"
        style={{
          width: `${100 / w}%`,
          height: `${100 / h}%`,
          left: `${-(x / w) * 100}%`,
          top: `${-(y / h) * 100}%`,
        }}
      />
    </div>
  )
}

export function FigureExplainBlock({
  code,
  streaming,
  embeddedInEditor,
  resolveImageSrc,
  onOpenMaterial,
}: {
  code: string
  streaming?: boolean
  embeddedInEditor?: boolean
  resolveImageSrc?: (src: string) => string
  onOpenMaterial?: (materialId: number) => void
}) {
  const spec = useMemo(
    () => (streaming ? null : parseFigureExplainSpec(code, resolveImageSrc)),
    [code, streaming, resolveImageSrc],
  )
  const [viewMode, setViewMode] = useState<'overview' | 'split' | null>(null)
  const [activeIdx, setActiveIdx] = useState<number>(0)
  const [naturalSize, setNaturalSize] = useState<{ w: number; h: number } | null>(null)
  const [imgFailed, setImgFailed] = useState(false)
  const [lightboxOpen, setLightboxOpen] = useState(false)

  if (streaming) {
    return (
      <div className={s.card} data-streaming="true">
        <div className={s.streamingHint}>
          <ImageIcon size={15} aria-hidden />
          <span>正在整理原图拆解…</span>
        </div>
      </div>
    )
  }

  if (!spec) {
    return (
      <div className={s.fallback}>
        <ImageIcon size={14} aria-hidden />
        <span>原图拆解卡片格式无效，未能加载。</span>
      </div>
    )
  }

  const hasRegions = spec.regions.length > 0
  const effectiveView: 'overview' | 'split' = hasRegions ? (viewMode ?? spec.defaultView ?? 'overview') : 'overview'
  const clampedActive = hasRegions ? Math.min(activeIdx, spec.regions.length - 1) : -1

  return (
    <figure className={s.card} data-figure-explain="true">
      <header className={s.header}>
        <div className={s.heading}>
          <span className={s.title}>{spec.title || spec.caption || '原图精讲'}</span>
          {spec.caption && spec.title && spec.caption !== spec.title && (
            <span className={s.caption}>{spec.caption}</span>
          )}
        </div>
        <div className={s.controls}>
          {hasRegions && (
            <div className={s.segmented} role="tablist" aria-label="原图展示方式">
              <button
                type="button"
                role="tab"
                aria-selected={effectiveView === 'overview'}
                className={s.segBtn}
                data-active={effectiveView === 'overview' || undefined}
                onClick={() => setViewMode('overview')}
              >
                <ScanSearch size={13} aria-hidden />
                <span>整图标注</span>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={effectiveView === 'split'}
                className={s.segBtn}
                data-active={effectiveView === 'split' || undefined}
                onClick={() => setViewMode('split')}
              >
                <LayoutGrid size={13} aria-hidden />
                <span>拆开精讲</span>
              </button>
            </div>
          )}
          {spec.materialId != null && onOpenMaterial && (
            <button
              type="button"
              className={s.actionBtn}
              title="在精读面板打开原资料"
              onClick={() => onOpenMaterial(spec.materialId!)}
            >
              <ExternalLink size={13} aria-hidden />
              <span>原资料</span>
            </button>
          )}
          {!embeddedInEditor && (
            <>
              <span
                className={s.iconBtn}
                draggable
                style={{ cursor: 'grab' }}
                title={tr('拖拽到笔记')}
                aria-label={tr('拖拽图解到笔记')}
                onDragStart={e =>
                  writeChatBlockDragData(e.dataTransfer, {
                    kind: 'figure-explain',
                    markdown: `\`\`\`figure-explain\n${code.trim()}\n\`\`\``,
                    title: spec.title,
                  })
                }
                onDragEnd={clearChatBlockDragState}
              >
                <GripVertical size={13} aria-hidden />
              </span>
              <button
                type="button"
                className={s.actionBtn}
                title={tr('移入笔记')}
                onClick={() =>
                  requestInsertBlockToNotes({
                    kind: 'figure-explain',
                    markdown: `\`\`\`figure-explain\n${code.trim()}\n\`\`\``,
                    title: spec.title,
                  })
                }
              >
                <NotebookPen size={13} aria-hidden />
                <span>{tr('移入笔记')}</span>
              </button>
            </>
          )}
          {!imgFailed && (
            <button
              type="button"
              className={s.iconBtn}
              aria-label="放大查看原图"
              title="放大查看原图"
              onClick={() => setLightboxOpen(true)}
            >
              <Maximize2 size={14} aria-hidden />
            </button>
          )}
        </div>
      </header>

      {imgFailed ? (
        <div className={s.broken}>
          <ImageIcon size={16} aria-hidden />
          <span>原图未能加载（可能已被删除或尚未随文档上传）。</span>
        </div>
      ) : effectiveView === 'overview' ? (
        <div className={s.overviewBody}>
          <div className={s.stageWrap}>
            <div className={s.stageInner}>
              <img
                src={spec.src}
                alt={spec.title || spec.caption || '资料原图'}
                className={s.fullImage}
                loading="lazy"
                onLoad={e => {
                  const el = e.currentTarget
                  if (el.naturalWidth > 0 && el.naturalHeight > 0) {
                    setNaturalSize({ w: el.naturalWidth, h: el.naturalHeight })
                  }
                }}
                onError={() => setImgFailed(true)}
                onClick={() => setLightboxOpen(true)}
              />
              {hasRegions && (
                <div className={s.overlayLayer} aria-label="原图区域标注">
                  {spec.regions.map((region, idx) => {
                    const [x, y, w, h] = region.bbox
                    const isActive = idx === clampedActive
                    return (
                      <button
                        key={`${region.label}-${idx}`}
                        type="button"
                        className={s.regionBox}
                        data-active={isActive || undefined}
                        aria-pressed={isActive}
                        aria-label={`区域 ${idx + 1}：${region.label}`}
                        title={region.label}
                        style={{
                          left: `${x * 100}%`,
                          top: `${y * 100}%`,
                          width: `${w * 100}%`,
                          height: `${h * 100}%`,
                        }}
                        onClick={e => {
                          e.stopPropagation()
                          setActiveIdx(idx)
                        }}
                      >
                        <span className={s.regionBadge}>{idx + 1}</span>
                      </button>
                    )
                  })}
                </div>
              )}
            </div>
          </div>

          {hasRegions && (
            <ol className={s.regionList}>
              {spec.regions.map((region, idx) => {
                const isActive = idx === clampedActive
                return (
                  <li
                    key={`${region.label}-${idx}`}
                    className={s.regionItem}
                    data-active={isActive || undefined}
                    onClick={() => setActiveIdx(idx)}
                  >
                    <span className={s.itemNum}>{idx + 1}</span>
                    <div className={s.itemBody}>
                      <div className={s.itemHead}>
                        <strong className={s.itemLabel}>{region.label}</strong>
                        <button
                          type="button"
                          className={s.inlineFocusBtn}
                          onClick={e => {
                            e.stopPropagation()
                            setActiveIdx(idx)
                            setViewMode('split')
                          }}
                        >
                          局部特写
                        </button>
                      </div>
                      {region.explanation && <p className={s.itemText}>{region.explanation}</p>}
                    </div>
                  </li>
                )
              })}
            </ol>
          )}
        </div>
      ) : (
        <div className={s.splitBody}>
          {/* Hidden image loader ensures natural dimensions are captured even if default_view === 'split'. */}
          {!naturalSize && (
            <img
              src={spec.src}
              alt=""
              aria-hidden
              className={s.probeImg}
              onLoad={e => {
                const el = e.currentTarget
                if (el.naturalWidth > 0 && el.naturalHeight > 0) {
                  setNaturalSize({ w: el.naturalWidth, h: el.naturalHeight })
                }
              }}
              onError={() => setImgFailed(true)}
            />
          )}
          <div className={s.splitGrid}>
            {spec.regions.map((region, idx) => (
              <article
                key={`${region.label}-${idx}`}
                className={s.splitCard}
                data-active={idx === clampedActive || undefined}
                onClick={() => setActiveIdx(idx)}
              >
                <div className={s.splitCardHead}>
                  <span className={s.itemNum}>{idx + 1}</span>
                  <strong className={s.splitCardTitle}>{region.label}</strong>
                  <button
                    type="button"
                    className={s.locateBtn}
                    title="在整图中定位此区域"
                    onClick={e => {
                      e.stopPropagation()
                      setActiveIdx(idx)
                      setViewMode('overview')
                    }}
                  >
                    <Crosshair size={12} aria-hidden />
                    <span>整图定位</span>
                  </button>
                </div>
                <CroppedRegionPreview
                  src={spec.src}
                  alt={region.label}
                  bbox={region.bbox}
                  naturalSize={naturalSize}
                />
                {region.explanation && <p className={s.splitText}>{region.explanation}</p>}
              </article>
            ))}
          </div>
        </div>
      )}

      <ImageLightbox
        open={lightboxOpen}
        src={spec.src}
        alt={spec.title || spec.caption || '资料原图'}
        caption={spec.title || spec.caption}
        materialId={spec.materialId}
        onOpenMaterial={onOpenMaterial}
        onClose={() => setLightboxOpen(false)}
      />
    </figure>
  )
}
