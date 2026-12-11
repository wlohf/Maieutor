import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { TooltipProvider } from '@radix-ui/react-tooltip'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { materialAssetUrl, type MaterialItem } from '../../services/materialApi'

const apiMocks = vi.hoisted(() => ({
  listMaterials: vi.fn(),
  getMaterial: vi.fn(),
  listMaterialChapters: vi.fn(),
  uploadMaterial: vi.fn(),
  uploadMaterialArchive: vi.fn(),
  uploadMaterialAsset: vi.fn(),
  listProjects: vi.fn(),
  getRagHealth: vi.fn(),
  getCurrentStudySession: vi.fn(),
}))

vi.mock('../../services/materialApi', async original => ({
  ...(await original<object>()),
  listMaterials: apiMocks.listMaterials,
  getMaterial: apiMocks.getMaterial,
  listMaterialChapters: apiMocks.listMaterialChapters,
  uploadMaterial: apiMocks.uploadMaterial,
  uploadMaterialArchive: apiMocks.uploadMaterialArchive,
  uploadMaterialAsset: apiMocks.uploadMaterialAsset,
}))

vi.mock('../../services/conversationApi', async original => ({
  ...(await original<object>()),
  listProjects: apiMocks.listProjects,
}))

vi.mock('../../services/ragApi', async original => ({
  ...(await original<object>()),
  getRagHealth: apiMocks.getRagHealth,
}))

vi.mock('../../services/studySessionApi', async original => ({
  ...(await original<object>()),
  getCurrentStudySession: apiMocks.getCurrentStudySession,
}))

import {
  INDEXING_POLL_DELAYS_MS,
  INDEXING_POLL_MAX_ATTEMPTS,
  INDEXING_POLL_MAX_DURATION_MS,
  createIndexingPollState,
  extractReferencedImageTargets,
  nextIndexingPollDelay,
  resetIndexingPoll,
  useMaterialsLibrary,
} from './useMaterials'
import { useMaterialUploadStore } from './materialUploadStore'
import { MaterialsPage } from './MaterialsPage'
import { MaterialReader } from './MaterialReader'

let host: HTMLDivElement
let root: Root

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.stubGlobal('matchMedia', vi.fn().mockReturnValue({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }))
  vi.stubGlobal('ResizeObserver', class {
    observe() {}
    unobserve() {}
    disconnect() {}
  })
  useMaterialUploadStore.getState().reset()
  apiMocks.listMaterials.mockReset().mockResolvedValue([])
  apiMocks.getMaterial.mockReset()
  apiMocks.listMaterialChapters.mockReset().mockResolvedValue([])
  apiMocks.uploadMaterial.mockReset()
  apiMocks.uploadMaterialArchive.mockReset()
  apiMocks.uploadMaterialAsset.mockReset()
  apiMocks.listProjects.mockReset().mockResolvedValue([])
  apiMocks.getRagHealth.mockReset().mockResolvedValue({ embedding_enabled: false, rag_online: false })
  apiMocks.getCurrentStudySession.mockReset().mockResolvedValue(null)

  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
})

afterEach(() => {
  act(() => root.unmount())
  host.remove()
  useMaterialUploadStore.getState().reset()
  vi.unstubAllGlobals()
})

describe('indexing poll exponential backoff', () => {
  it('backs off 4s -> 8s -> 15s -> 30s, ignores duplicate renders, stops at limit, and restarts on reset', () => {
    const state = createIndexingPollState()
    const t0 = 1_000_000

    expect(nextIndexingPollDelay(true, 100, state, t0)).toBe(INDEXING_POLL_DELAYS_MS[0])
    // Duplicate evaluation with same dataUpdatedAt must not consume another attempt.
    expect(nextIndexingPollDelay(true, 100, state, t0 + 500)).toBe(INDEXING_POLL_DELAYS_MS[0])
    expect(nextIndexingPollDelay(true, 200, state, t0 + 4_000)).toBe(INDEXING_POLL_DELAYS_MS[1])
    expect(nextIndexingPollDelay(true, 300, state, t0 + 12_000)).toBe(INDEXING_POLL_DELAYS_MS[2])
    expect(nextIndexingPollDelay(true, 400, state, t0 + 27_000)).toBe(INDEXING_POLL_DELAYS_MS[3])

    for (let i = 4; i < INDEXING_POLL_MAX_ATTEMPTS; i++) {
      expect(nextIndexingPollDelay(true, 400 + i * 100, state, t0 + 27_000 + i * 1_000)).toBe(30_000)
    }
    // Reached max attempts -> stops polling.
    expect(nextIndexingPollDelay(true, 9_999, state, t0 + 60_000)).toBe(false)

    // Manual reset restarts from 4s.
    resetIndexingPoll(state)
    expect(nextIndexingPollDelay(true, 10_000, state, t0 + 61_000)).toBe(4_000)

    // Exceeding max duration also stops polling.
    expect(
      nextIndexingPollDelay(true, 10_001, state, t0 + 61_000 + INDEXING_POLL_MAX_DURATION_MS),
    ).toBe(false)

    // Settled materials clear poll state.
    expect(nextIndexingPollDelay(false, 10_002, state, t0 + 62_000)).toBe(false)
    expect(state.attempts).toBe(0)
  })
})

describe('materialUploadStore persistence and retry', () => {
  it('persists batch failure details & File refs across unmount/remount and retries failed items', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const okFile = new File(['ok content'], 'ok.md', { type: 'text/markdown' })
    const badFile = new File(['bad content'], 'broken.md', { type: 'text/markdown' })

    apiMocks.uploadMaterial
      .mockResolvedValueOnce({ id: 1, title: 'ok.md', duplicate: false, content_status: 'ready' })
      .mockRejectedValueOnce(new Error('网络中断，解析失败'))
      .mockResolvedValueOnce({ id: 2, title: 'broken.md', duplicate: false, content_status: 'ready' })

    let latest!: ReturnType<typeof useMaterialsLibrary>
    function Harness() {
      latest = useMaterialsLibrary()
      return <div />
    }

    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <Harness />
        </QueryClientProvider>,
      )
    })

    await act(async () => {
      const landed = await latest.upload([okFile, badFile], true, '课程')
      expect(landed).toEqual([1])
    })

    expect(latest.uploadBatch?.failed).toBe(1)
    expect(latest.uploadBatch?.failedItems).toHaveLength(1)
    expect(latest.uploadBatch?.failedItems[0].name).toContain('broken.md')
    expect(latest.uploadBatch?.failedItems[0].error).toContain('网络中断')
    expect(latest.uploadBatch?.failedItems[0].file).toBe(badFile)

    // Unmount and remount: failure details and retry capability persist in store.
    act(() => root.unmount())
    root = createRoot(host)
    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <Harness />
        </QueryClientProvider>,
      )
    })
    expect(latest.uploadBatch?.failedItems).toHaveLength(1)
    expect(latest.uploadBatch?.failedItems[0].file).toBe(badFile)

    // Retry failed batch reuses the original File and lands material #2.
    await act(async () => {
      const retried = await latest.retryFailedBatch()
      expect(retried).toEqual([2])
    })
    expect(apiMocks.uploadMaterial).toHaveBeenCalledTimes(3)
    expect(apiMocks.uploadMaterial.mock.calls[2][0]).toBe(badFile)
    expect(latest.uploads).toHaveLength(0)
  })

  it('does not overwrite another route URL when an in-flight upload finishes after navigating away', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    let resolveUpload!: (v: unknown) => void
    apiMocks.uploadMaterial.mockImplementation(
      () => new Promise(resolve => { resolveUpload = resolve }),
    )

    let currentPath = ''
    let navigateFn!: (to: string) => void
    function LocationProbe() {
      const loc = useLocation()
      const nav = useNavigate()
      currentPath = `${loc.pathname}${loc.search}`
      navigateFn = to => nav(to)
      return null
    }

    await act(async () => root.render(
      <QueryClientProvider client={qc}>
        <TooltipProvider>
          <MemoryRouter initialEntries={['/materials']}>
            <LocationProbe />
            <Routes>
              <Route path="/materials" element={<MaterialsPage />} />
              <Route path="/notes" element={<div>Notes</div>} />
            </Routes>
          </MemoryRouter>
        </TooltipProvider>
      </QueryClientProvider>,
    ))
    expect(currentPath).toBe('/materials')

    const input = host.querySelector('input[type="file"]') as HTMLInputElement
    const file = new File(['hello'], 'lecture.md', { type: 'text/markdown' })
    Object.defineProperty(input, 'files', { value: [file], configurable: true })

    act(() => {
      input.dispatchEvent(new Event('change', { bubbles: true }))
    })
    // Confirm upload started and is tracked in store.
    expect(useMaterialUploadStore.getState().uploads).toHaveLength(1)

    // Navigate away (unmount MaterialsPage) before upload resolves.
    await act(async () => {
      navigateFn('/notes')
    })
    expect(currentPath).toBe('/notes')

    // Resolve upload after MaterialsPage has unmounted.
    await act(async () => {
      resolveUpload({ id: 99, title: 'lecture.md', duplicate: false, content_status: 'ready' })
      await new Promise(r => setTimeout(r, 20))
    })

    // The other page's URL must NOT be polluted with ?id=99.
    expect(currentPath).toBe('/notes')
    expect(useMaterialUploadStore.getState().uploads).toHaveLength(0)
  })
  it('supports cancelling an active batch upload via AbortSignal and skips remaining files', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const signals: AbortSignal[] = []
    let resolveFirst!: (v: unknown) => void

    apiMocks.uploadMaterial
      .mockImplementationOnce((_file: File, opts?: { signal?: AbortSignal }) => {
        if (opts?.signal) signals.push(opts.signal)
        return new Promise(resolve => { resolveFirst = resolve })
      })
      .mockImplementation((_file: File, opts?: { signal?: AbortSignal }) => {
        if (opts?.signal) signals.push(opts.signal)
        return new Promise((_resolve, reject) => {
          opts?.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
        })
      })

    let latest!: ReturnType<typeof useMaterialsLibrary>
    function Harness() {
      latest = useMaterialsLibrary()
      return <MaterialsPage />
    }

    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <TooltipProvider>
            <MemoryRouter initialEntries={['/materials']}>
              <Harness />
            </MemoryRouter>
          </TooltipProvider>
        </QueryClientProvider>,
      )
    })

    const files = [
      new File(['a'], 'a.md', { type: 'text/markdown' }),
      new File(['b'], 'b.md', { type: 'text/markdown' }),
      new File(['c'], 'c.md', { type: 'text/markdown' }),
      new File(['d'], 'd.md', { type: 'text/markdown' }),
    ]

    let uploadPromise!: Promise<number[]>
    await act(async () => {
      uploadPromise = latest.upload(files)
      await new Promise(r => setTimeout(r, 10))
    })

    // Concurrency is capped at 2, and the active dock exposes a cancel button.
    expect(apiMocks.uploadMaterial).toHaveBeenCalledTimes(2)
    const cancelBtn = host.querySelector<HTMLButtonElement>('button[aria-label="取消上传"]')
    expect(cancelBtn).toBeTruthy()

    // Let first file finish, then cancel remaining work.
    await act(async () => {
      resolveFirst({ id: 10, title: 'a.md', content: '# A', duplicate: false, content_status: 'extracted' })
      await new Promise(r => setTimeout(r, 10))
    })

    await act(async () => {
      cancelBtn!.click()
      const landed = await uploadPromise
      expect(landed).toEqual([10])
    })

    expect(signals.some(sig => sig.aborted)).toBe(true)
    expect(apiMocks.uploadMaterial.mock.calls.length).toBeLessThan(4)
    expect(useMaterialUploadStore.getState().uploadBatch?.cancelled).toBe(true)
    expect(useMaterialUploadStore.getState().uploadBatch?.failed).toBe(0)
    expect(host.textContent).toContain('已取消导入')
  })

  it('shows concise skipped reasons in the completion dock and auto-dismisses after 3s', async () => {
    vi.useFakeTimers()
    try {
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      apiMocks.uploadMaterial.mockResolvedValue({
        id: 21,
        title: 'guide.txt',
        content: 'hello world',
        duplicate: false,
        content_status: 'extracted',
      })

      let latest!: ReturnType<typeof useMaterialsLibrary>
      function Harness() {
        latest = useMaterialsLibrary()
        return <MaterialsPage />
      }

      await act(async () => {
        root.render(
          <QueryClientProvider client={qc}>
            <TooltipProvider>
              <MemoryRouter initialEntries={['/materials']}>
                <Harness />
              </MemoryRouter>
            </TooltipProvider>
          </QueryClientProvider>,
        )
      })

      const okFile = new File(['hello'], 'guide.txt', { type: 'text/plain' })
      const legacyDoc = new File(['old'], 'legacy.doc', { type: 'application/msword' })

      await act(async () => {
        await latest.upload([okFile, legacyDoc])
      })

      const dock = host.querySelector('aside[aria-label="上传进度"]')
      expect(dock).toBeTruthy()
      expect(dock?.textContent).toContain('导入完成')
      expect(dock?.textContent).toContain('legacy.doc')
      expect(dock?.textContent).toContain('旧版 .doc 请另存为 .docx')

      // Still visible before 3s, auto-dismissed at 3s.
      await act(async () => {
        vi.advanceTimersByTime(2500)
      })
      expect(host.querySelector('aside[aria-label="上传进度"]')).toBeTruthy()

      await act(async () => {
        vi.advanceTimersByTime(600)
      })
      expect(host.querySelector('aside[aria-label="上传进度"]')).toBeNull()
    } finally {
      vi.useRealTimers()
    }
  })

  it('renders original text immediately while indexing and shows a live indexing progress bar', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const indexingMaterial: MaterialItem = {
      id: 88,
      title: '索引中资料.md',
      file_type: 'md',
      content: '这是索引过程中仍然可以直接阅读的完整原文。',
      content_status: 'extracted',
      created_at: '2026-12-01T00:00:00Z',
      updated_at: '2026-12-01T00:00:00Z',
      retrieval_projection: {
        source_type: 'material',
        source_id: 88,
        backend: 'chroma',
        status: 'indexing',
        operation: 'ingest',
        source_version: 1,
        indexed_version: null,
        chunk_count: 10,
        vector_chunk_count: 4,
        attempt_count: 1,
      },
    }
    apiMocks.getMaterial.mockResolvedValue(indexingMaterial)

    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <TooltipProvider>
            <MemoryRouter initialEntries={['/materials?id=88']}>
              <MaterialReader
                material={indexingMaterial}
                projects={[]}
                semanticAvailable
                onBack={vi.fn()}
                onRemove={vi.fn().mockResolvedValue(undefined)}
                onRetryIndex={vi.fn().mockResolvedValue(undefined)}
                onSetProjects={vi.fn().mockResolvedValue(undefined)}
                onStartLearning={vi.fn().mockResolvedValue({} as any)}
              />
            </MemoryRouter>
          </TooltipProvider>
        </QueryClientProvider>,
      )
    })
    await act(async () => { await new Promise(r => setTimeout(r, 30)) })

    // Original text is readable while indexing, and progress bar shows 40%.
    expect(host.textContent).toContain('这是索引过程中仍然可以直接阅读的完整原文。')
    expect(host.textContent).toContain('正在建立索引 40%')
    const bar = host.querySelector('[role="progressbar"][aria-label="语义索引进度"]')
    expect(bar).toBeTruthy()
    expect(bar?.getAttribute('aria-valuenow')).toBe('40')

    // Updating the shelf material's projection updates reader status immediately
    // even while detail cache is still fresh.
    const readyMaterial: MaterialItem = {
      ...indexingMaterial,
      retrieval_projection: {
        ...indexingMaterial.retrieval_projection!,
        status: 'ready',
        indexed_version: 1,
        vector_chunk_count: 10,
      },
    }
    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <TooltipProvider>
            <MemoryRouter initialEntries={['/materials?id=88']}>
              <MaterialReader
                material={readyMaterial}
                projects={[]}
                semanticAvailable
                onBack={vi.fn()}
                onRemove={vi.fn().mockResolvedValue(undefined)}
                onRetryIndex={vi.fn().mockResolvedValue(undefined)}
                onSetProjects={vi.fn().mockResolvedValue(undefined)}
                onStartLearning={vi.fn().mockResolvedValue({} as any)}
              />
            </MemoryRouter>
          </TooltipProvider>
        </QueryClientProvider>,
      )
    })

    expect(host.textContent).toContain('已建立语义索引')
    expect(host.querySelector('[role="progressbar"][aria-label="语义索引进度"]')).toBeNull()
  })

  it('uploads standalone images directly and previews image materials cleanly', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const imgFile = new File([new Uint8Array([0x89, 0x50, 0x4e, 0x47])], 'arch.png', { type: 'image/png' })
    apiMocks.uploadMaterial.mockResolvedValue({
      id: 301,
      title: 'arch.png',
      file_type: 'png',
      content: null,
      content_status: 'image',
      duplicate: false,
      created_at: '2026-12-01T00:00:00Z',
      updated_at: '2026-12-01T00:00:00Z',
    })

    let latest!: ReturnType<typeof useMaterialsLibrary>
    function Harness() {
      latest = useMaterialsLibrary()
      return <div />
    }

    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <Harness />
        </QueryClientProvider>,
      )
    })

    await act(async () => {
      const landed = await latest.upload([imgFile])
      expect(landed).toEqual([301])
    })

    expect(apiMocks.uploadMaterial).toHaveBeenCalledTimes(1)
    expect(apiMocks.uploadMaterial.mock.calls[0][1]).toMatchObject({ title: 'arch.png', syncToRag: false })

    // Previewing an image material renders <img> pointing to /api/materials/:id/file.
    const imgMat: MaterialItem = {
      id: 301,
      title: 'arch.png',
      file_type: 'png',
      content: null,
      content_status: 'image',
      created_at: '2026-12-01T00:00:00Z',
      updated_at: '2026-12-01T00:00:00Z',
    }
    apiMocks.getMaterial.mockResolvedValue(imgMat)

    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <TooltipProvider>
            <MemoryRouter initialEntries={['/materials?id=301']}>
              <MaterialReader
                material={imgMat}
                projects={[]}
                semanticAvailable={false}
                onBack={vi.fn()}
                onRemove={vi.fn().mockResolvedValue(undefined)}
                onRetryIndex={vi.fn().mockResolvedValue(undefined)}
                onSetProjects={vi.fn().mockResolvedValue(undefined)}
                onStartLearning={vi.fn().mockResolvedValue({} as any)}
              />
            </MemoryRouter>
          </TooltipProvider>
        </QueryClientProvider>,
      )
    })
    const renderedImg = host.querySelector('img[src="/api/materials/301/file"]')
    expect(renderedImg).toBeTruthy()
    expect(host.textContent).not.toContain('这份资料没有可显示的文字')
  })
})

describe('MaterialReader outline alignment and long-document jump', () => {
  it('jumps accurately past plain-text chapter lines and expands limit before scrolling to late headings', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const longFiller = '这是一段很长的背景正文。'.repeat(5_500) // ~66,000 chars (> 60,000 RENDER_CHUNK)
    const markdown = [
      '# 开头导论',
      '第一章 文本插叙',
      '## 核心概念',
      longFiller,
      '## 终章总结',
      '最后一段收尾内容。',
    ].join('\n\n')

    const material: MaterialItem = {
      id: 77,
      title: '长文档测试.md',
      file_type: 'md',
      created_at: '2026-11-28T00:00:00Z',
      updated_at: '2026-11-28T00:00:00Z',
      content_status: 'ready',
    }
    apiMocks.getMaterial.mockResolvedValue({ ...material, content: markdown })

    const scrolledTargets: Array<{ text: string; options: unknown }> = []
    const origScrollIntoView = HTMLElement.prototype.scrollIntoView
    HTMLElement.prototype.scrollIntoView = function (this: HTMLElement, options?: unknown) {
      scrolledTargets.push({ text: this.textContent ?? '', options })
    }

    try {
      await act(async () => {
        root.render(
          <QueryClientProvider client={qc}>
            <TooltipProvider>
              <MemoryRouter initialEntries={['/materials?id=77']}>
                <MaterialReader
                  material={material}
                  projects={[]}
                  semanticAvailable={false}
                  onBack={vi.fn()}
                  onRemove={vi.fn().mockResolvedValue(undefined)}
                  onRetryIndex={vi.fn().mockResolvedValue(undefined)}
                  onSetProjects={vi.fn().mockResolvedValue(undefined)}
                  onStartLearning={vi.fn().mockResolvedValue({} as any)}
                />
              </MemoryRouter>
            </TooltipProvider>
          </QueryClientProvider>,
        )
      })
      await act(async () => { await new Promise(r => setTimeout(r, 40)) })

      // Initially truncated: 终章总结 heading is beyond 60,000 chars and not rendered yet.
      expect(host.textContent).toContain('继续显示')
      const renderedH2TextsBefore = [...host.querySelectorAll('h2')].map(el => el.textContent)
      expect(renderedH2TextsBefore).toContain('核心概念')
      expect(renderedH2TextsBefore).not.toContain('终章总结')

      // Clicking "核心概念" (which sits after plain-text "第一章 文本插叙") must scroll directly to <h2>核心概念</h2>.
      const outlineButtons = [...host.querySelectorAll<HTMLButtonElement>('nav[aria-label="文档目录"] button')]
      const coreBtn = outlineButtons.find(b => b.textContent === '核心概念')
      expect(coreBtn).toBeTruthy()
      act(() => coreBtn!.click())
      expect(scrolledTargets[scrolledTargets.length - 1]?.text).toBe('核心概念')

      // Clicking "终章总结" (beyond 60,000-char limit) expands rendered content and scrolls smoothly on next frame.
      const lateBtn = outlineButtons.find(b => b.textContent === '终章总结')
      expect(lateBtn).toBeTruthy()
      await act(async () => {
        lateBtn!.click()
      })
      await act(async () => {
        await new Promise(r => setTimeout(r, 50))
      })

      const renderedH2TextsAfter = [...host.querySelectorAll('h2')].map(el => el.textContent)
      expect(renderedH2TextsAfter).toContain('终章总结')
      expect(scrolledTargets[scrolledTargets.length - 1]).toEqual({
        text: '终章总结',
        options: { block: 'start', behavior: 'smooth' },
      })
    } finally {
      HTMLElement.prototype.scrollIntoView = origScrollIntoView
    }
  })
})

describe('Companion image attribution, asset failure reporting & path normalization', () => {
  it('normalizes internal parent segments in materialAssetUrl', () => {
    expect(materialAssetUrl(9, 'a/b/../c.png')).toBe('/api/materials/9/assets/a/c.png')
    expect(materialAssetUrl(9, '../images/fig 1.png?v=2')).toBe('/api/materials/9/assets/images/fig%201.png')
    expect(materialAssetUrl(9, '/api/materials/9/file')).toBe('/api/materials/9/file')
  })

  it('matches exact referenced image filenames without substring false positives like 1.png vs 11.png', () => {
    const refs = extractReferencedImageTargets('![图11](assets/11.png)\n![[diagram.svg|架构]]')
    expect(refs.basenames.has('11.png')).toBe(true)
    expect(refs.basenames.has('1.png')).toBe(false)
    expect(refs.basenames.has('diagram.svg')).toBe(true)
  })

  it('keeps unreferenced standalone images visible in library and reports failed companion assets with retry', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const mdFile = new File(['# 架构\n![架构图](images/arch.png)'], 'notes.md', { type: 'text/markdown' })
    const refImg = new File([new Uint8Array([0x89, 0x50, 0x4e, 0x47])], 'arch.png', { type: 'image/png' })
    const unrelatedImg = new File([new Uint8Array([0x89, 0x50, 0x4e, 0x47])], 'poster.png', { type: 'image/png' })

    apiMocks.uploadMaterial
      .mockResolvedValueOnce({
        id: 401,
        title: 'course / notes.md',
        file_type: 'md',
        content: '# 架构\n![架构图](images/arch.png)',
        content_status: 'extracted',
        duplicate: false,
      })
      .mockResolvedValueOnce({
        id: 402,
        title: 'course / poster.png',
        file_type: 'png',
        content: null,
        content_status: 'image',
        duplicate: false,
      })
    apiMocks.uploadMaterialAsset
      .mockRejectedValueOnce(new Error('图片格式校验失败'))
      .mockResolvedValueOnce({ ok: true, path: 'images/arch.png' })

    let latest!: ReturnType<typeof useMaterialsLibrary>
    function Harness() {
      latest = useMaterialsLibrary()
      return <div />
    }

    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <Harness />
        </QueryClientProvider>,
      )
    })

    let landed: number[] = []
    await act(async () => {
      landed = await latest.upload([
        { file: mdFile, relativePath: 'course/notes.md' },
        { file: refImg, relativePath: 'course/images/arch.png' },
        { file: unrelatedImg, relativePath: 'course/poster.png' },
      ])
    })

    // Unrelated image is uploaded as standalone material (402), not swallowed by notes.md!
    expect(landed).toEqual([401, 402])
    expect(apiMocks.uploadMaterialAsset).toHaveBeenCalledTimes(1)
    expect(apiMocks.uploadMaterialAsset).toHaveBeenCalledWith(401, refImg, 'images/arch.png', expect.any(Object))

    // Failed companion asset is surfaced in failedItems with retry capability.
    const batch = useMaterialUploadStore.getState().uploadBatch
    expect(batch?.failed).toBe(1)
    expect(batch?.failedItems).toHaveLength(1)
    expect(batch?.failedItems[0].kind).toBe('asset')
    expect(batch?.failedItems[0].docId).toBe(401)
    expect(batch?.done).toBe(batch?.total)

    await act(async () => {
      await latest.retryUpload(batch!.failedItems[0].id)
    })
    expect(apiMocks.uploadMaterialAsset).toHaveBeenCalledTimes(2)
  })
})
