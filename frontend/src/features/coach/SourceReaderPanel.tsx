import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  BookOpen,
  Check,
  ChevronsUpDown,
  ExternalLink,
  FileText,
  GitBranch,
  List,
  MessageCircleQuestion,
  MessageSquareText,
  NotebookPen,
  Search,
  Sparkles,
  X,
} from 'lucide-react'
import { qk } from '../../app/queryClient'
import { tr } from '../../i18n'
import { getMaterial, listMaterials, materialAssetUrl, materialFileUrl, type MaterialItem } from '../../services/materialApi'
import { Button, Empty, IconButton, Popover, Skeleton } from '../../ui'
import { ImageLightbox } from '../../ui/ImageLightbox'
import { Prose } from '../../ui/Prose'
import { PdfCanvasViewer } from '../materials/PdfCanvasViewer'
import { ScannedPdfOcrBar } from '../materials/ScannedPdfOcrBar'
import { displayTitle, kindOf, outlineOf, stripLeadingTitle } from '../materials/materialModel'
import { SelectionPopover, type SelectionPopoverAction, type SelectionTarget } from './SelectionPopover'
import s from './sourceReader.module.css'

function formatBadgeOf(item: Pick<MaterialItem, 'file_type' | 'title' | 'content_status'>): string {
  const k = item.content_status === 'image' ? 'image' : kindOf(item)
  if (k === 'image') return 'IMG'
  if (k === 'other') {
    const raw = (item.file_type || '').replace(/^\./, '').trim().toUpperCase()
    return raw ? raw.slice(0, 5) : 'DOC'
  }
  return k.toUpperCase()
}

export interface ReaderSelectionAction {
  text: string
  material: MaterialItem
  page?: number
}

interface SourceReaderPanelProps {
  materialId: number | null
  targetPage?: number | null
  targetPageKey?: number
  onSelectMaterial: (id: number | null) => void
  onClose: () => void
  onOpenInLibrary: (id: number) => void
  onAskSelection: (payload: ReaderSelectionAction) => void
  onDeepReadSelection: (payload: ReaderSelectionAction) => void
  onQuoteSelection: (payload: ReaderSelectionAction) => void
  onSideAskSelection?: (payload: ReaderSelectionAction) => void
  onAskPdfPage?: (payload: { material: MaterialItem; blob: Blob; page: number }) => void | Promise<void>
  onQuickSkill: (skillId: 'deepread' | 'mindmap', material: MaterialItem) => void
  onResizeStart?: (clientX: number) => void
}

export function SourceReaderPanel({
  materialId,
  targetPage,
  targetPageKey,
  onSelectMaterial,
  onClose,
  onOpenInLibrary,
  onAskSelection,
  onDeepReadSelection,
  onQuoteSelection,
  onSideAskSelection,
  onAskPdfPage,
  onQuickSkill,
  onResizeStart,
}: SourceReaderPanelProps) {
  const list = useQuery({
    queryKey: qk.materials,
    queryFn: () => listMaterials(200),
    staleTime: 30_000,
  })
  const materials = list.data ?? []

  useEffect(() => {
    if (materialId == null && materials.length > 0) {
      onSelectMaterial(materials[0].id)
    }
  }, [materialId, materials, onSelectMaterial])

  const currentSummary = materials.find(m => m.id === materialId) ?? null
  const detail = useQuery({
    queryKey: ['materials', 'detail', materialId ?? 0],
    queryFn: () => getMaterial(materialId!),
    enabled: materialId != null,
    staleTime: 5 * 60_000,
  })

  const material = detail.data ?? currentSummary
  const kind = material ? kindOf(material) : 'other'
  const isPdf = kind === 'pdf'
  const isImage = kind === 'image' || material?.content_status === 'image'
  const [pdfMode, setPdfMode] = useState<'pdf' | 'text'>('pdf')
  const [currentPdfPage, setCurrentPdfPage] = useState(1)
  const [imageLightboxOpen, setImageLightboxOpen] = useState(false)
  const [selection, setSelection] = useState<SelectionTarget | null>(null)
  const [showOutline, setShowOutline] = useState(false)
  const [activeOutlineIdx, setActiveOutlineIdx] = useState(0)
  const [pickerOpen, setPickerOpen] = useState(false)
  const [materialQuery, setMaterialQuery] = useState('')
  const bodyWrapRef = useRef<HTMLDivElement | null>(null)
  const bodyRef = useRef<HTMLDivElement | null>(null)
  const contentRef = useRef<HTMLDivElement | null>(null)
  const selectionPageRef = useRef<number | undefined>(undefined)

  useEffect(() => {
    setPdfMode('pdf')
    setCurrentPdfPage(1)
    setImageLightboxOpen(false)
    setSelection(null)
    selectionPageRef.current = undefined
    setShowOutline(false)
    setActiveOutlineIdx(0)
  }, [materialId])

  useEffect(() => {
    if (targetPage && targetPage >= 1) {
      setPdfMode('pdf')
    }
  }, [targetPage, targetPageKey])

  const filteredMaterials = useMemo(() => {
    const q = materialQuery.trim().toLowerCase()
    if (!q) return materials
    return materials.filter(item => {
      const title = displayTitle(item.title).toLowerCase()
      const rawTitle = item.title.toLowerCase()
      const fmt = formatBadgeOf(item).toLowerCase()
      return title.includes(q) || rawTitle.includes(q) || fmt.includes(q)
    })
  }, [materials, materialQuery])

  const rawText = detail.data?.content ?? ''
  const textContent = useMemo(
    () => (material && kind === 'md' ? stripLeadingTitle(rawText, material.title) : rawText),
    [material, kind, rawText],
  )
  const outline = useMemo(() => outlineOf(textContent, 40), [textContent])

  // Track which outline heading is currently visible while scrolling text.
  useEffect(() => {
    const container = bodyRef.current
    if (!container || outline.length < 2) return
    const normalize = (value: string) => value.replace(/\s+/g, ' ').trim()
    const syncActive = () => {
      const headings = [...container.querySelectorAll<HTMLElement>('h1, h2, h3, h4, h5, h6')]
      if (!headings.length) return
      const containerTop = container.getBoundingClientRect().top
      let currentHeading: HTMLElement | null = headings[0]
      for (const heading of headings) {
        if (heading.getBoundingClientRect().top - containerTop <= 72) {
          currentHeading = heading
        } else {
          break
        }
      }
      if (!currentHeading) return
      const label = normalize(currentHeading.textContent ?? '')
      const idx = outline.findIndex(item => normalize(item.text) === label)
      if (idx >= 0) setActiveOutlineIdx(idx)
    }
    container.addEventListener('scroll', syncActive, { passive: true })
    return () => container.removeEventListener('scroll', syncActive)
  }, [outline, materialId, pdfMode])

  const dismissSelection = useCallback(() => {
    setSelection(null)
  }, [])

  const captureSelectionTarget = useCallback((picked: string, page?: number) => {
    const clean = picked.replace(/\s+/g, ' ').trim()
    if (clean.length < 2) return
    const text = clean.slice(0, 1200)
    const term = text.length <= 36 ? text : `${text.slice(0, 36)}…`

    let rect: DOMRect | null = null
    const sel = window.getSelection()
    if (sel && sel.rangeCount > 0) {
      const range = sel.getRangeAt(0)
      const direct = range.getBoundingClientRect()
      if (direct.width > 0 || direct.height > 0) {
        rect = direct
      } else {
        const rects = range.getClientRects()
        if (rects.length > 0) rect = rects[0]
      }
    }

    if (!rect || (rect.width === 0 && rect.height === 0)) {
      const box = contentRef.current?.getBoundingClientRect() ?? bodyRef.current?.getBoundingClientRect()
      if (box && (box.width > 0 || box.height > 0)) {
        const top = box.top + Math.min(120, Math.max(48, box.height * 0.25))
        rect = {
          top,
          bottom: top + 20,
          left: box.left + box.width * 0.25,
          right: box.left + box.width * 0.75,
          width: box.width * 0.5,
          height: 20,
          x: box.left + box.width * 0.25,
          y: top,
          toJSON: () => ({}),
        } as DOMRect
      } else {
        rect = {
          top: 140,
          bottom: 160,
          left: 240,
          right: 360,
          width: 120,
          height: 20,
          x: 240,
          y: 140,
          toJSON: () => ({}),
        } as DOMRect
      }
    }

    const capsuleHeight = 40
    const gap = 10
    const minVisibleTop = 56
    const canPlaceAbove = rect.top - minVisibleTop >= capsuleHeight + gap
    const placement: 'top' | 'bottom' = canPlaceAbove ? 'top' : 'bottom'
    const top = canPlaceAbove ? rect.top - capsuleHeight - gap : rect.bottom + gap
    const left = rect.left + rect.width / 2
    selectionPageRef.current = page
    setSelection({ text, term, top, left, placement })
  }, [])

  const captureTextSelection = useCallback(() => {
    if (!bodyRef.current) return
    const sel = window.getSelection()
    if (!sel || sel.isCollapsed) return
    if (!sel.anchorNode || !bodyRef.current.contains(sel.anchorNode)) return
    captureSelectionTarget(sel.toString())
  }, [captureSelectionTarget])

  const readerSelectionActions = useMemo<SelectionPopoverAction[]>(() => {
    if (!material) return []
    const items: SelectionPopoverAction[] = [
      {
        key: 'deepread',
        label: tr('精读这段'),
        tone: 'ink',
        icon: <Sparkles aria-hidden="true" />,
        onSelect: target => onDeepReadSelection({ text: target.text, material, page: selectionPageRef.current }),
      },
      {
        key: 'ask',
        label: tr('问教练'),
        tone: 'ink',
        icon: <MessageSquareText aria-hidden="true" />,
        onSelect: target => onAskSelection({ text: target.text, material, page: selectionPageRef.current }),
      },
    ]
    if (onSideAskSelection) {
      items.push({
        key: 'side',
        label: tr('临时小窗'),
        tone: 'live',
        icon: <MessageCircleQuestion aria-hidden="true" />,
        onSelect: target => onSideAskSelection({ text: target.text, material, page: selectionPageRef.current }),
      })
    }
    items.push({
      key: 'note',
      label: tr('摘录笔记'),
      tone: 'evidence',
      icon: <NotebookPen aria-hidden="true" />,
      onSelect: target => onQuoteSelection({ text: target.text, material, page: selectionPageRef.current }),
    })
    return items
  }, [material, onAskSelection, onDeepReadSelection, onQuoteSelection, onSideAskSelection])

  const jumpToOutlineEntry = (entry: { line: number; text: string }, entryIndex: number) => {
    setActiveOutlineIdx(entryIndex)
    const shouldAutoCollapse = !bodyWrapRef.current || bodyWrapRef.current.clientWidth < 660
    const container = bodyRef.current
    if (!container) return
    const normalize = (value: string) => value.replace(/\s+/g, ' ').trim()
    const targetText = normalize(entry.text)
    let occurrence = 0
    for (let i = 0; i < entryIndex; i++) {
      if (normalize(outline[i]?.text ?? '') === targetText) occurrence += 1
    }
    const headings = [...container.querySelectorAll<HTMLElement>('h1, h2, h3, h4, h5, h6')]
    const matches = headings.filter(el => normalize(el.textContent ?? '') === targetText)
    const matchedHeading = matches[occurrence] ?? matches[0]
    if (matchedHeading) {
      const containerTop = container.getBoundingClientRect().top
      const headingTop = matchedHeading.getBoundingClientRect().top
      if (containerTop !== 0 || headingTop !== 0) {
        container.scrollTo({
          top: Math.max(0, headingTop - containerTop + container.scrollTop - 16),
          behavior: 'smooth',
        })
      } else if (typeof matchedHeading.scrollIntoView === 'function') {
        matchedHeading.scrollIntoView({ block: 'start', behavior: 'smooth' })
      }
      if (shouldAutoCollapse) setShowOutline(false)
      return
    }
    const totalLines = Math.max(1, textContent.split(/\r?\n/).length)
    const ratio = entry.line / totalLines
    container.scrollTop = Math.max(0, ratio * container.scrollHeight - 40)
    if (shouldAutoCollapse) setShowOutline(false)
  }

  return (
    <aside className={s.panel} aria-label={tr('精读原文面板')}>
      {onResizeStart && (
        <div
          className={s.resizeHandle}
          role="separator"
          aria-orientation="vertical"
          aria-label={tr('拖动调整精读区宽度')}
          onPointerDown={e => {
            e.preventDefault()
            onResizeStart(e.clientX)
          }}
        />
      )}

      <header className={s.head}>
        <div className={s.headTop}>
          <Popover
            open={pickerOpen}
            onOpenChange={next => {
              setPickerOpen(next)
              if (!next) setMaterialQuery('')
            }}
            align="start"
            side="bottom"
            sideOffset={6}
            width={320}
            className={s.materialPopover}
            trigger={
              <button
                type="button"
                className={s.materialTrigger}
                aria-label={tr('选择精读资料')}
                aria-haspopup="listbox"
                aria-expanded={pickerOpen}
                disabled={materials.length === 0}
              >
                <BookOpen size={14} className={s.triggerIcon} aria-hidden />
                <span className={s.triggerTitle}>
                  {material ? displayTitle(material.title) : tr('暂无资料')}
                </span>
                {material && (
                  <span className={s.formatTag}>{formatBadgeOf(material)}</span>
                )}
                <ChevronsUpDown size={13} className={s.triggerChevron} aria-hidden />
              </button>
            }
          >
            <div className={s.materialSearchWrap}>
              <Search size={14} className={s.materialSearchIcon} aria-hidden />
              <input
                type="search"
                className={s.materialSearchInput}
                value={materialQuery}
                onChange={e => setMaterialQuery(e.target.value)}
                onKeyDown={e => {
                  if (e.key === 'Enter' && filteredMaterials.length === 1) {
                    e.preventDefault()
                    onSelectMaterial(filteredMaterials[0].id)
                    setPickerOpen(false)
                    setMaterialQuery('')
                  }
                }}
                placeholder={tr('搜索资料标题…')}
                aria-label={tr('搜索精读资料')}
                autoFocus
              />
              {materialQuery && (
                <button
                  type="button"
                  className={s.materialSearchClear}
                  aria-label={tr('清空搜索')}
                  onClick={() => setMaterialQuery('')}
                >
                  <X size={12} aria-hidden />
                </button>
              )}
            </div>
            <div className={s.materialList} role="listbox" aria-label={tr('精读资料列表')}>
              {filteredMaterials.length === 0 ? (
                <div className={s.materialEmpty}>{tr('没有找到匹配的资料')}</div>
              ) : (
                filteredMaterials.map(item => {
                  const active = item.id === materialId
                  return (
                    <button
                      key={item.id}
                      type="button"
                      role="option"
                      aria-selected={active}
                      className={s.materialOption}
                      data-active={active || undefined}
                      onClick={() => {
                        onSelectMaterial(item.id)
                        setPickerOpen(false)
                        setMaterialQuery('')
                      }}
                    >
                      <span className={s.materialOptionTitle} title={displayTitle(item.title)}>
                        {displayTitle(item.title)}
                      </span>
                      <span className={s.formatTag}>{formatBadgeOf(item)}</span>
                      <span className={s.optionCheck} aria-hidden>
                        {active && <Check size={13} />}
                      </span>
                    </button>
                  )
                })
              )}
            </div>
          </Popover>
          {material && (
            <IconButton label={tr('在资料库打开')} size="sm" onClick={() => onOpenInLibrary(material.id)}>
              <ExternalLink size={15} />
            </IconButton>
          )}
          <IconButton label={tr('关闭精读面板')} size="sm" onClick={onClose}>
            <X size={16} />
          </IconButton>
        </div>

        {material && (
          <div className={s.subBar}>
            {isPdf && (
              <div className={s.modeTabs} role="tablist" aria-label={tr('PDF 查看方式')}>
                <button
                  type="button"
                  role="tab"
                  aria-selected={pdfMode === 'pdf'}
                  className={pdfMode === 'pdf' ? `${s.modeTab} ${s.modeTabActive}` : s.modeTab}
                  onClick={() => setPdfMode('pdf')}
                >
                  {tr('原件 PDF')}
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={pdfMode === 'text'}
                  className={pdfMode === 'text' ? `${s.modeTab} ${s.modeTabActive}` : s.modeTab}
                  onClick={() => setPdfMode('text')}
                >
                  {tr('提取文本')}
                </button>
              </div>
            )}
            {(!isPdf || pdfMode === 'text') && outline.length >= 2 && (
              <button
                type="button"
                className={s.pillBtn}
                data-active={showOutline || undefined}
                aria-expanded={showOutline}
                onClick={() => setShowOutline(v => !v)}
              >
                <List size={13} aria-hidden />
                <span>{showOutline ? tr('收起目录') : tr('章节目录')}</span>
              </button>
            )}
            <div className={s.quickActions}>
              <button
                type="button"
                className={s.pillBtn}
                onClick={() => onQuickSkill('mindmap', material)}
              >
                <GitBranch size={13} aria-hidden />
                <span>{tr('思维导图')}</span>
              </button>
            </div>
          </div>
        )}
      </header>

      <div className={s.bodyWrap} ref={bodyWrapRef}>
        {showOutline && outline.length >= 2 && (
          <>
            <button
              type="button"
              className={s.outlineBackdrop}
              aria-label={tr('关闭目录')}
              onClick={() => setShowOutline(false)}
            />
            <div className={s.outline}>
              <div className={s.outlineHead}>
                <span className={s.outlineTitle}>{tr('目录')}</span>
                <span className={s.outlineCount}>{outline.length}</span>
                <button
                  type="button"
                  className={s.outlineClose}
                  aria-label={tr('收起目录')}
                  onClick={() => setShowOutline(false)}
                >
                  <X size={13} aria-hidden />
                </button>
              </div>
              <nav className={s.outlineList} aria-label={tr('文档目录')}>
                {outline.map((entry, idx) => (
                  <button
                    key={`${entry.line}-${idx}`}
                    type="button"
                    className={s.outlineItem}
                    data-level={entry.level}
                    data-active={idx === activeOutlineIdx || undefined}
                    title={entry.text}
                    style={{ paddingLeft: `${0.65 + Math.min(3, Math.max(0, entry.level - 1)) * 0.65}rem` }}
                    onClick={() => jumpToOutlineEntry(entry, idx)}
                  >
                    <span className={s.outlineItemText}>{entry.text}</span>
                  </button>
                ))}
              </nav>
            </div>
          </>
        )}

        <div className={s.content} ref={contentRef}>
        {isPdf && material && (material.outline_status === 'scanned' || (!textContent.trim() && !detail.isPending)) && (
          <ScannedPdfOcrBar
            material={material}
            currentPage={pdfMode === 'pdf' ? currentPdfPage : undefined}
            compact
            onOcrCompleted={() => void detail.refetch()}
          />
        )}
        {list.isPending ? (
          <div className={s.pad}>
            <Skeleton width="60%" height={18} />
            <Skeleton width="95%" height={14} style={{ marginTop: 12 }} />
            <Skeleton width="88%" height={14} style={{ marginTop: 8 }} />
          </div>
        ) : !material ? (
          <div className={s.pad}>
            <Empty
              icon={<BookOpen />}
              title={tr('还没有可精读的资料')}
              body={tr('先去资料库上传 PDF、Markdown、Word 或 TXT 资料，就能在这里边读原文边向教练提问。')}
              actions={
                <Button size="sm" variant="secondary" onClick={() => onOpenInLibrary(0)}>
                  {tr('去上传资料')}
                </Button>
              }
            />
          </div>
        ) : isImage ? (
          <div className={s.imagePreviewWrap}>
            <img
              src={materialFileUrl(material.id)}
              alt={displayTitle(material.title)}
              className={s.imagePreview}
              title={tr('点击放大查看原图')}
              onClick={() => setImageLightboxOpen(true)}
            />
            <ImageLightbox
              open={imageLightboxOpen}
              src={materialFileUrl(material.id)}
              alt={displayTitle(material.title)}
              caption={displayTitle(material.title)}
              onClose={() => setImageLightboxOpen(false)}
            />
          </div>
        ) : isPdf && pdfMode === 'pdf' ? (
          <PdfCanvasViewer
            materialId={material.id}
            targetPage={targetPage}
            targetPageKey={targetPageKey}
            onPageChange={p => setCurrentPdfPage(p)}
            onFallbackText={() => setPdfMode('text')}
            onSelection={(text, page) => captureSelectionTarget(text, page)}
            onAskCurrentPage={
              onAskPdfPage
                ? ({ blob, page }) => onAskPdfPage({ material, blob, page })
                : undefined
            }
          />
        ) : detail.isPending ? (
          <div className={s.pad}>
            <Skeleton width="70%" height={18} />
            <Skeleton width="100%" height={14} style={{ marginTop: 12 }} />
            <Skeleton width="92%" height={14} style={{ marginTop: 8 }} />
          </div>
        ) : !textContent.trim() ? (
          <div className={s.pad}>
            <Empty
              icon={<FileText />}
              title={tr('没有可显示的文本内容')}
              body={tr('如果这是扫描版 PDF，请切换到「原件 PDF」查看页面内容。')}
            />
          </div>
        ) : (
          <div
            className={s.textScroll}
            ref={bodyRef}
            onMouseUp={captureTextSelection}
            onTouchEnd={captureTextSelection}
          >
            {kind === 'md' || kind === 'html' || kind === 'docx' || kind === 'pptx' || kind === 'epub' ? (
              <Prose resolveImageSrc={material?.id ? src => materialAssetUrl(material.id, src) : undefined}>{textContent}</Prose>
            ) : (
              <div className={s.plainText}>{textContent}</div>
            )}
          </div>
        )}
        </div>
      </div>

      {material && (
        <SelectionPopover
          target={selection}
          actions={readerSelectionActions}
          ariaLabel={tr('原文划词操作')}
          onDismiss={dismissSelection}
        />
      )}
    </aside>
  )
}
