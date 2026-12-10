import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { TooltipProvider } from '../../ui'
import type { FolderMindmapResponse } from '../../services/materialApi'

const apiMocks = vi.hoisted(() => ({
  getFolderMindmap: vi.fn(),
  updateFolderMindmap: vi.fn(),
  reorganizeFolderMindmap: vi.fn(),
  exportFolderMindmapToNote: vi.fn(),
  updateMaterialDocRole: vi.fn(),
}))

vi.mock('../../services/materialApi', async importOriginal => {
  const actual = await importOriginal<typeof import('../../services/materialApi')>()
  return {
    ...actual,
    getFolderMindmap: (...args: unknown[]) => apiMocks.getFolderMindmap(...args),
    updateFolderMindmap: (...args: unknown[]) => apiMocks.updateFolderMindmap(...args),
    reorganizeFolderMindmap: (...args: unknown[]) => apiMocks.reorganizeFolderMindmap(...args),
    exportFolderMindmapToNote: (...args: unknown[]) => apiMocks.exportFolderMindmapToNote(...args),
    updateMaterialDocRole: (...args: unknown[]) => apiMocks.updateMaterialDocRole(...args),
  }
})

import { FolderMindmapView } from './FolderMindmapView'

function sampleFolderMindmap(overrides: Partial<FolderMindmapResponse> = {}): FolderMindmapResponse {
  return {
    folder_path: '高等数学',
    folder_name: '高等数学',
    mindmap_source:
      'mindmap\n  root((高等数学))\n    微积分教材\n      极限与连续\n    课堂笔记\n      泰勒展开',
    is_custom_edited: false,
    included_count: 2,
    skipped_exam_count: 1,
    skipped_other_count: 0,
    files: [
      {
        id: 101,
        title: '高等数学/微积分教材.pdf',
        display_name: '微积分教材',
        sub_folder: '',
        file_type: 'pdf',
        doc_role: 'textbook',
        doc_role_source: 'auto',
        included: true,
        has_detailed_mindmap: true,
        chapter_count: 8,
        page_count: 240,
      },
      {
        id: 102,
        title: '高等数学/课堂笔记.md',
        display_name: '课堂笔记',
        sub_folder: '笔记',
        file_type: 'md',
        doc_role: 'notes',
        doc_role_source: 'manual',
        included: true,
        has_detailed_mindmap: false,
        chapter_count: 4,
        page_count: null,
      },
      {
        id: 103,
        title: '高等数学/2025期末试卷.pdf',
        display_name: '2025期末试卷',
        sub_folder: '真题',
        file_type: 'pdf',
        doc_role: 'exam',
        doc_role_source: 'auto',
        included: false,
        has_detailed_mindmap: false,
        chapter_count: 0,
        page_count: 8,
      },
    ],
    updated_at: '2026-12-09T04:00:00Z',
    reorganized_by_ai: false,
    ...overrides,
  }
}

let host: HTMLDivElement
let root: Root
let client: QueryClient

async function renderView(folderPath = '高等数学', onBack = vi.fn()) {
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <TooltipProvider>
          <MemoryRouter initialEntries={['/materials?folder_mindmap=' + encodeURIComponent(folderPath)]}>
            <FolderMindmapView folderPath={folderPath} onBack={onBack} />
          </MemoryRouter>
        </TooltipProvider>
      </QueryClientProvider>,
    )
  })
  await act(async () => {
    await new Promise(r => setTimeout(r, 30))
  })
}

function findButton(text: string, container: ParentNode = host): HTMLButtonElement | undefined {
  return [...container.querySelectorAll<HTMLButtonElement>('button')].find(b =>
    b.textContent?.includes(text),
  )
}

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.clearAllMocks()
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  )
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})

afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  client.clear()
  vi.unstubAllGlobals()
})

describe('FolderMindmapView', () => {
  it('renders folder title and auto-skipped exam summary pill', async () => {
    apiMocks.getFolderMindmap.mockResolvedValue(sampleFolderMindmap())
    await renderView()

    expect(apiMocks.getFolderMindmap).toHaveBeenCalledWith('高等数学')
    expect(host.textContent).toContain('高等数学 · 文件夹思维导图')
    expect(host.textContent).toContain('已纳入 2 份教材/笔记 · 自动跳过 1 份试卷')
  })

  it('opens scope popover and toggles inclusion via updateFolderMindmap with explicit overrides', async () => {
    const initial = sampleFolderMindmap()
    apiMocks.getFolderMindmap.mockResolvedValue(initial)
    apiMocks.updateFolderMindmap.mockResolvedValue(
      sampleFolderMindmap({
        included_count: 3,
        skipped_exam_count: 0,
        files: initial.files.map(f => (f.id === 103 ? { ...f, included: true } : f)),
      }),
    )

    await renderView()

    const scopeBtn = findButton('调整纳入范围')
    expect(scopeBtn).toBeTruthy()
    await act(async () => {
      scopeBtn!.click()
    })
    await act(async () => {
      await new Promise(r => setTimeout(r, 20))
    })

    // Popover renders into document.body via Radix portal
    const examCheckbox = document.body.querySelector<HTMLInputElement>(
      'input[type="checkbox"][aria-label*="2025期末试卷"]',
    )
    expect(examCheckbox).toBeTruthy()
    expect(examCheckbox!.checked).toBe(false)
    expect(document.body.textContent).toContain('微积分教材')
    expect(document.body.textContent).toContain('试卷')

    await act(async () => {
      examCheckbox!.click()
    })
    await act(async () => {
      await new Promise(r => setTimeout(r, 20))
    })

    expect(apiMocks.updateFolderMindmap).toHaveBeenCalledWith({
      folder_path: '高等数学',
      included_material_ids: [101, 102, 103],
      excluded_material_ids: [],
    })
    expect(host.textContent).toContain('已纳入 3 份教材/笔记')
  })

  it('triggers AI reorganize and shows gentle fallback notice when reorganized_by_ai is false', async () => {
    apiMocks.getFolderMindmap.mockResolvedValue(sampleFolderMindmap())
    apiMocks.reorganizeFolderMindmap.mockResolvedValue(
      sampleFolderMindmap({
        reorganized_by_ai: false,
      }),
    )

    await renderView()

    const aiBtn = findButton('AI 按知识逻辑重组')
    expect(aiBtn).toBeTruthy()
    await act(async () => {
      aiBtn!.click()
    })
    await act(async () => {
      await new Promise(r => setTimeout(r, 20))
    })

    expect(apiMocks.reorganizeFolderMindmap).toHaveBeenCalledWith('高等数学')
    expect(host.textContent).toContain('当前未配置可用 AI 模型，已保留按目录结构合并的思维导图。')
  })

  it('supports inline Mermaid editing and saves via updateFolderMindmap', async () => {
    apiMocks.getFolderMindmap.mockResolvedValue(sampleFolderMindmap())
    const editedSource = 'mindmap\n  root((高等数学精要))\n    极限\n    微积分'
    apiMocks.updateFolderMindmap.mockResolvedValue(
      sampleFolderMindmap({
        mindmap_source: editedSource,
        is_custom_edited: true,
      }),
    )

    await renderView()

    const editBtn = findButton('编辑导图')
    expect(editBtn).toBeTruthy()
    await act(async () => {
      editBtn!.click()
    })

    const codeTab = findButton('源码编辑')
    expect(codeTab).toBeTruthy()
    await act(async () => {
      codeTab!.click()
    })

    const textarea = host.querySelector<HTMLTextAreaElement>(
      'textarea[aria-label="编辑文件夹思维导图源码"]',
    )
    expect(textarea).toBeTruthy()

    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')?.set
    await act(async () => {
      setter?.call(textarea, editedSource)
      textarea!.dispatchEvent(new Event('input', { bubbles: true }))
    })

    const saveBtn = findButton('保存导图')
    expect(saveBtn).toBeTruthy()
    await act(async () => {
      saveBtn!.click()
    })
    await act(async () => {
      await new Promise(r => setTimeout(r, 20))
    })

    expect(apiMocks.updateFolderMindmap).toHaveBeenCalledWith({
      folder_path: '高等数学',
      mindmap_source: editedSource,
    })
    expect(host.textContent).toContain('已手动编辑')
  })

  it('supports refreshing merged mindmap and exporting to note', async () => {
    apiMocks.getFolderMindmap.mockResolvedValue(sampleFolderMindmap({ is_custom_edited: true }))
    apiMocks.updateFolderMindmap.mockResolvedValue(sampleFolderMindmap({ is_custom_edited: false }))
    apiMocks.exportFolderMindmapToNote.mockResolvedValue({
      ok: true,
      note_id: 55,
      title: '高等数学 · 文件夹思维导图',
      route: '/notes',
    })

    await renderView()

    const refreshBtn = findButton('刷新合并')
    expect(refreshBtn).toBeTruthy()
    await act(async () => {
      refreshBtn!.click()
    })
    await act(async () => {
      await new Promise(r => setTimeout(r, 20))
    })
    expect(apiMocks.updateFolderMindmap).toHaveBeenCalledWith({
      folder_path: '高等数学',
      reset_to_merged: true,
    })

    const exportBtn = findButton('导出到笔记')
    expect(exportBtn).toBeTruthy()
    await act(async () => {
      exportBtn!.click()
    })
    await act(async () => {
      await new Promise(r => setTimeout(r, 20))
    })
    expect(apiMocks.exportFolderMindmapToNote).toHaveBeenCalledWith('高等数学')
  })
})
