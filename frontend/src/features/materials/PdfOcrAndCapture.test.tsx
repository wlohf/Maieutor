import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { MaterialChapter, MaterialItem, MaterialOcrStatus } from '../../services/materialApi'
import { useShell } from '../../app/shell/shellStore'

const ocrMocks = vi.hoisted(() => ({
  getMaterialOcrStatus: vi.fn(),
  startMaterialOcr: vi.fn(),
  cancelMaterialOcrJob: vi.fn(),
}))

const pdfMocks = vi.hoisted(() => ({
  getDocument: vi.fn(),
  getPage: vi.fn(),
  render: vi.fn(),
  destroy: vi.fn(),
  textRender: vi.fn(),
}))

vi.mock('../../services/materialApi', async importOriginal => {
  const actual = await importOriginal<typeof import('../../services/materialApi')>()
  return {
    ...actual,
    getMaterialOcrStatus: (...args: unknown[]) => ocrMocks.getMaterialOcrStatus(...args),
    startMaterialOcr: (...args: unknown[]) => ocrMocks.startMaterialOcr(...args),
    cancelMaterialOcrJob: (...args: unknown[]) => ocrMocks.cancelMaterialOcrJob(...args),
  }
})

vi.mock('pdfjs-dist', () => ({
  GlobalWorkerOptions: {},
  getDocument: pdfMocks.getDocument,
  TextLayer: class {
    render = pdfMocks.textRender
    cancel = vi.fn()
  },
}))

vi.mock('../../services/sessionScope', () => ({
  captureApiSession: () => ({ userId: 1, signal: new AbortController().signal }),
}))

import { ScannedPdfOcrBar } from './ScannedPdfOcrBar'
import { PdfCanvasViewer } from './PdfCanvasViewer'

let host: HTMLDivElement
let root: Root

function makePdf(id: number, overrides: Partial<MaterialItem> = {}): MaterialItem {
  return {
    id,
    title: `扫描讲义-${id}.pdf`,
    file_type: 'pdf',
    content: '',
    content_status: 'partial',
    outline_status: 'scanned',
    page_count: 10,
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
    ...overrides,
  }
}

function makeStatus(overrides: Partial<MaterialOcrStatus> = {}): MaterialOcrStatus {
  return {
    material_id: 1,
    is_scanned: true,
    page_count: 10,
    recognized_pages: 2,
    recognized_page_numbers: [1, 2],
    thin_doc_threshold: 15,
    active_job: null,
    latest_job: null,
    ...overrides,
  }
}

function findButton(text: string): HTMLButtonElement | undefined {
  return [...host.querySelectorAll<HTMLButtonElement>('button')].find(b =>
    b.textContent?.includes(text),
  )
}

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.clearAllMocks()
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})

afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('ScannedPdfOcrBar', () => {
  it('offers full-document OCR for thin scanned PDFs and starts scope=full', async () => {
    const status = makeStatus({ material_id: 10, page_count: 10, recognized_pages: 0, thin_doc_threshold: 15 })
    ocrMocks.getMaterialOcrStatus.mockResolvedValue(status)
    ocrMocks.startMaterialOcr.mockResolvedValue({
      ok: true,
      job: {
        id: 'job-thin',
        scope: 'full',
        start_page: 1,
        end_page: 10,
        total_pages: 10,
        completed_pages: 0,
        cached_pages: 0,
        failed_pages: 0,
        status: 'running',
      },
      status: {
        ...status,
        active_job: {
          id: 'job-thin',
          scope: 'full',
          start_page: 1,
          end_page: 10,
          total_pages: 10,
          completed_pages: 0,
          cached_pages: 0,
          failed_pages: 0,
          status: 'running',
        },
      },
    })

    await act(async () => {
      root.render(<ScannedPdfOcrBar material={makePdf(10, { page_count: 10 })} currentPage={1} />)
    })
    await act(async () => {
      await Promise.resolve()
    })

    expect(host.textContent).toContain('扫描版 PDF · 共 10 页 · 已缓存 0 页')
    const fullBtn = findButton('全文转为可搜索文本（10 页）')
    expect(fullBtn).toBeTruthy()

    await act(async () => {
      fullBtn!.click()
    })
    expect(ocrMocks.startMaterialOcr).toHaveBeenCalledWith(10, { scope: 'full' })
    expect(host.textContent).toContain('已识别 0 / 10 页')
    expect(findButton('停止识别')).toBeTruthy()
  })

  it('offers TOC OCR for thick scanned PDFs without chapters, plus current-page OCR', async () => {
    const status = makeStatus({ material_id: 20, page_count: 180, recognized_pages: 3, thin_doc_threshold: 15 })
    ocrMocks.getMaterialOcrStatus.mockResolvedValue(status)
    ocrMocks.startMaterialOcr.mockResolvedValue({ ok: true, job: { id: 'j', scope: 'toc', start_page: 1, end_page: 8, total_pages: 8, completed_pages: 1, cached_pages: 0, failed_pages: 0, status: 'running' }, status })

    await act(async () => {
      root.render(
        <ScannedPdfOcrBar
          material={makePdf(20, { page_count: 180 })}
          chapters={[]}
          currentPage={5}
        />,
      )
    })
    await act(async () => {
      await Promise.resolve()
    })

    expect(host.textContent).toContain('扫描版 PDF · 共 180 页 · 已缓存 3 页')
    const tocBtn = findButton('先识别目录页（前 8 页）')
    expect(tocBtn).toBeTruthy()
    await act(async () => {
      tocBtn!.click()
    })
    expect(ocrMocks.startMaterialOcr).toHaveBeenCalledWith(20, { scope: 'toc' })

    const pageBtn = findButton('仅识别当前页')
    expect(pageBtn).toBeTruthy()
    await act(async () => {
      pageBtn!.click()
    })
    expect(ocrMocks.startMaterialOcr).toHaveBeenCalledWith(20, {
      scope: 'pages',
      start_page: 5,
      end_page: 5,
    })
  })

  it('offers chapter OCR with page range when chapters exist on a thick PDF', async () => {
    const status = makeStatus({ material_id: 30, page_count: 200, recognized_pages: 8, thin_doc_threshold: 15 })
    ocrMocks.getMaterialOcrStatus.mockResolvedValue(status)
    ocrMocks.startMaterialOcr.mockResolvedValue({
      ok: true,
      job: {
        id: 'job-ch',
        scope: 'chapter',
        chapter_id: 502,
        start_page: 12,
        end_page: 28,
        total_pages: 17,
        completed_pages: 0,
        cached_pages: 0,
        failed_pages: 0,
        status: 'running',
      },
      status,
    })

    const chapters: MaterialChapter[] = [
      { id: 501, title: '第一章 导论', page_start: 1, page_end: 11 },
      { id: 502, title: '第二章 线性空间', page_start: 12, page_end: 28 },
    ]

    await act(async () => {
      root.render(
        <ScannedPdfOcrBar
          material={makePdf(30, { page_count: 200 })}
          chapters={chapters}
          currentPage={15}
        />,
      )
    })
    await act(async () => {
      await Promise.resolve()
    })

    // Auto-selects the chapter containing currentPage=15
    const chapterBtn = findButton('识别本章（第 12–28 页 · 共 17 页）')
    expect(chapterBtn).toBeTruthy()
    await act(async () => {
      chapterBtn!.click()
    })
    expect(ocrMocks.startMaterialOcr).toHaveBeenCalledWith(30, {
      scope: 'chapter',
      chapter_id: 502,
    })
  })

  it('shows running progress, cancels active OCR job, and opens AI settings on start error', async () => {
    const runningStatus = makeStatus({
      material_id: 40,
      page_count: 12,
      recognized_pages: 4,
      active_job: {
        id: 'job-run-1',
        scope: 'full',
        start_page: 1,
        end_page: 12,
        total_pages: 12,
        completed_pages: 4,
        cached_pages: 0,
        failed_pages: 0,
        status: 'running',
      },
    })
    ocrMocks.getMaterialOcrStatus.mockResolvedValue(runningStatus)
    ocrMocks.cancelMaterialOcrJob.mockResolvedValue({
      ok: true,
      job: { ...runningStatus.active_job!, status: 'cancelled' },
    })

    await act(async () => {
      root.render(<ScannedPdfOcrBar material={makePdf(40, { page_count: 12 })} />)
    })
    await act(async () => {
      await Promise.resolve()
    })

    const bar = host.querySelector('[role="progressbar"]')
    expect(bar).toBeTruthy()
    expect(bar!.getAttribute('aria-valuenow')).toBe('33')
    expect(host.textContent).toContain('已识别 4 / 12 页')
    expect(host.textContent).toContain('已识别页会自动保留')

    const stopBtn = findButton('停止识别')
    expect(stopBtn).toBeTruthy()
    await act(async () => {
      stopBtn!.click()
    })
    expect(ocrMocks.cancelMaterialOcrJob).toHaveBeenCalledWith(40, 'job-run-1')

    // Now test error + settings link
    ocrMocks.startMaterialOcr.mockRejectedValue(new Error('未配置支持视觉识别的模型'))
    const openSettingsSpy = vi.spyOn(useShell.getState(), 'openSettings')
    const fullBtn = findButton('全文转为可搜索文本（12 页）')
    expect(fullBtn).toBeTruthy()
    await act(async () => {
      fullBtn!.click()
    })

    expect(host.textContent).toContain('未配置支持视觉识别的模型')
    const configBtn = findButton('去配置视觉 OCR 模型')
    expect(configBtn).toBeTruthy()
    await act(async () => {
      configBtn!.click()
    })
    expect(openSettingsSpy).toHaveBeenCalledWith('ai')
  })

  it('stays hidden cleanly when OCR status returns null (404) for a normal PDF', async () => {
    ocrMocks.getMaterialOcrStatus.mockResolvedValue(null)
    await act(async () => {
      root.render(
        <ScannedPdfOcrBar material={makePdf(50, { outline_status: 'ready', content: '已有正文' })} />,
      )
    })
    await act(async () => {
      await Promise.resolve()
    })
    expect(host.innerHTML).toBe('')
  })
})

describe('PdfCanvasViewer current-page capture', () => {
  it('captures current canvas as JPEG blob and invokes onAskCurrentPage', async () => {
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe = vi.fn()
        disconnect = vi.fn()
      },
    )
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(600)
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
      setTransform: vi.fn(),
    } as unknown as CanvasRenderingContext2D)
    const fakeBlob = new Blob(['jpeg-bytes'], { type: 'image/jpeg' })
    const toBlobSpy = vi
      .spyOn(HTMLCanvasElement.prototype, 'toBlob')
      .mockImplementation((cb, type, quality) => {
        expect(type).toBe('image/jpeg')
        expect(quality).toBe(0.88)
        cb(fakeBlob)
      })
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: true,
        arrayBuffer: async () => new ArrayBuffer(8),
      }),
    )
    pdfMocks.getDocument.mockReturnValue({
      promise: Promise.resolve({
        numPages: 6,
        getPage: pdfMocks.getPage,
        destroy: pdfMocks.destroy,
      }),
    })
    pdfMocks.getPage.mockResolvedValue({
      getViewport: ({ scale }: { scale: number }) => ({ width: 600 * scale, height: 800 * scale, scale }),
      render: () => ({ promise: Promise.resolve(), cancel: vi.fn() }),
      getTextContent: async () => ({ items: [] }),
    })
    pdfMocks.textRender.mockResolvedValue(undefined)

    const onAskCurrentPage = vi.fn()
    await act(async () => {
      root.render(<PdfCanvasViewer materialId={99} onAskCurrentPage={onAskCurrentPage} />)
    })
    await act(async () => {
      await new Promise(r => setTimeout(r, 30))
    })

    const askBtn = findButton('让教练看当前页')
    expect(askBtn).toBeTruthy()
    expect(askBtn!.disabled).toBe(false)

    await act(async () => {
      askBtn!.click()
    })
    await act(async () => {
      await Promise.resolve()
    })

    expect(toBlobSpy).toHaveBeenCalledTimes(1)
    expect(onAskCurrentPage).toHaveBeenCalledWith({
      blob: fakeBlob,
      page: 1,
      totalPages: 6,
    })
  })
})
