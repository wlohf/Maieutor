import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { MaterialWorkspacePanel } from './MaterialWorkspacePanel'
import { ChapterFocusHero } from '../coach/ChapterFocusHero'
import { RichVisualBlock } from '../../ui/RichVisualBlock'

const mocks = vi.hoisted(() => ({
  getMaterialWorkspace: vi.fn(),
  prepareMaterialWorkspace: vi.fn(),
  saveChapterMindmap: vi.fn(),
  exportMaterialMindmapToNote: vi.fn(),
  listConversations: vi.fn(),
}))

vi.mock('../../services/materialApi', async importOriginal => {
  const actual = await importOriginal<typeof import('../../services/materialApi')>()
  return {
    ...actual,
    getMaterialWorkspace: (...args: unknown[]) => mocks.getMaterialWorkspace(...args),
    prepareMaterialWorkspace: (...args: unknown[]) => mocks.prepareMaterialWorkspace(...args),
    saveChapterMindmap: (...args: unknown[]) => mocks.saveChapterMindmap(...args),
    exportMaterialMindmapToNote: (...args: unknown[]) => mocks.exportMaterialMindmapToNote(...args),
  }
})

vi.mock('../../services/conversationApi', async importOriginal => {
  const actual = await importOriginal<typeof import('../../services/conversationApi')>()
  return {
    ...actual,
    listConversations: (...args: unknown[]) => mocks.listConversations(...args),
  }
})

vi.mock('../../services/noteApi', () => ({
  createNote: vi.fn(async () => ({ id: 91, title: '思维导图' })),
}))

const sampleWorkspace = {
  material_id: 12,
  title: '深度学习精要',
  file_type: 'pdf',
  page_count: 120,
  outline_status: 'ready',
  is_scanned: false,
  goal_id: 7,
  book_mindmap_source: 'mindmap\n  root((深度学习精要))\n    前言与导论\n    第一章 梯度下降\n    第二章 反向传播',
  merged_mindmap_source:
    'mindmap\n  root((深度学习精要))\n    前言与导论\n    第一章 梯度下降\n    第二章 反向传播\n      链式法则相乘',
  chapters_with_mindmap: 1,
  dynamic_roadmap: {
    generated_by: 'ai' as const,
    reordered: true,
    summary: '已跳过导论，优先从核心主干梯度下降切入。',
    steps: [
      {
        order: 1,
        chapter_id: 102,
        title: '第一章 梯度下降',
        stage: '核心主干',
        priority: 'core' as const,
        skippable: false,
        skip_reason: null,
        reason: '核心概念起点，先建直觉再学反向传播。',
        prerequisites: [],
        estimated_minutes: 25,
      },
      {
        order: 2,
        chapter_id: 101,
        title: '前言与导论',
        stage: '背景速览',
        priority: 'optional' as const,
        skippable: true,
        skip_reason: '已有基础可直接跳过。',
        reason: '偏背景介绍。',
        prerequisites: [],
        estimated_minutes: 10,
      },
    ],
  },
  chapters: [
    { id: 101, title: '前言与导论', parent_id: null, order_index: 0, page_start: 1, page_end: 8, content_status: 'pending', has_content: false, has_mindmap: false, mindmap_source: null },
    { id: 102, title: '第一章 梯度下降', parent_id: null, order_index: 1, page_start: 9, page_end: 40, content_status: 'pending', has_content: false, has_mindmap: false, mindmap_source: null },
    { id: 103, title: '第二章 反向传播', parent_id: null, order_index: 2, page_start: 41, page_end: 82, content_status: 'ready', has_content: true, has_mindmap: true, mindmap_source: 'mindmap\n  root((反向传播))\n    链式法则相乘' },
  ],
}

let host: HTMLDivElement
let root: Root
let qc: QueryClient

async function settle() {
  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, 20))
  })
}

beforeEach(() => {
  Object.assign(globalThis, {
    IS_REACT_ACT_ENVIRONMENT: true,
    ResizeObserver: class ResizeObserver {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  })
  mocks.getMaterialWorkspace.mockReset().mockResolvedValue(sampleWorkspace)
  mocks.prepareMaterialWorkspace.mockReset().mockResolvedValue(sampleWorkspace)
  mocks.saveChapterMindmap.mockReset().mockResolvedValue({
    material_id: 12,
    chapter_id: 103,
    title: '第二章 反向传播',
    mindmap_source: 'mindmap\n  root((反向传播))\n    链式法则新节点',
    merged_mindmap_source: 'mindmap\n  root((深度学习精要))\n    第二章 反向传播\n      链式法则新节点',
    chapters_with_mindmap: 1,
    total_chapters: 3,
  })
  mocks.exportMaterialMindmapToNote.mockReset().mockResolvedValue({
    note_id: 55,
    title: '全书总导图：深度学习精要',
    material_id: 12,
    scope: 'merged',
  })
  mocks.listConversations.mockReset().mockResolvedValue([])
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})

afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  qc.clear()
})

it('renders merged full-book mindmap view and exports merged mindmap to note', async () => {
  await act(async () => {
    root.render(
      <MemoryRouter>
        <QueryClientProvider client={qc}>
          <MaterialWorkspacePanel materialId={12} view="mindmap" />
        </QueryClientProvider>
      </MemoryRouter>,
    )
  })
  await settle()

  expect(host.textContent).toContain('全书知识导图')
  expect(host.textContent).toContain('全书合并总导图')
  expect(host.textContent).toContain('P.9–40')

  const exportBtn = [...host.querySelectorAll<HTMLButtonElement>('button')].find(b =>
    b.textContent?.includes('导出总导图到笔记'),
  )!
  await act(async () => { exportBtn.click() })
  await settle()
  expect(mocks.exportMaterialMindmapToNote).toHaveBeenCalledWith(12, { scope: 'merged' })
})

it('renders AI reordered dynamic roadmap with skippable badges and zero approval wall', async () => {
  await act(async () => {
    root.render(
      <MemoryRouter>
        <QueryClientProvider client={qc}>
          <MaterialWorkspacePanel materialId={12} view="roadmap" />
        </QueryClientProvider>
      </MemoryRouter>,
    )
  })
  await settle()

  expect(host.textContent).toContain('已按知识依赖重排')
  expect(host.textContent).toContain('核心概念起点')
  expect(host.textContent).toContain('可跳过')
})

it('renders ChapterFocusHero dual entry buttons (guided vs diagnostic) and triggers chosen study mode', async () => {
  const onStartMode = vi.fn()
  await act(async () => {
    root.render(
      <MemoryRouter>
        <QueryClientProvider client={qc}>
          <ChapterFocusHero
            materialId={12}
            chapterId={103}
            busy={false}
            onStartMode={onStartMode}
            onExit={vi.fn()}
          />
        </QueryClientProvider>
      </MemoryRouter>,
    )
  })
  await settle()

  expect(host.textContent).toContain('第二章 反向传播')
  expect(host.textContent).toContain('P.41–82')

  const diagBtn = [...host.querySelectorAll<HTMLButtonElement>('button')].find(b =>
    b.textContent?.includes('我学过，直接测漏'),
  )!
  await act(async () => { diagBtn.click() })
  expect(onStartMode).toHaveBeenCalledWith('diagnostic', {
    materialTitle: '深度学习精要',
    chapterTitle: '第二章 反向传播',
  })
})

it('supports online editing of a mindmap in RichVisualBlock and saves back via onSaveMindmap', async () => {
  const onSaveMindmap = vi.fn(async () => undefined)
  await act(async () => {
    root.render(
      <RichVisualBlock
        lang="mindmap"
        kind="mermaid"
        autoPreview
        code={'mindmap\n  root((反向传播))\n    局部梯度'}
        onSaveMindmap={onSaveMindmap}
      >
        <pre>mindmap</pre>
      </RichVisualBlock>,
    )
  })
  await settle()

  const editBtn = [...host.querySelectorAll<HTMLButtonElement>('button')].find(b =>
    b.textContent?.includes('编辑导图'),
  )!
  await act(async () => { editBtn.click() })

  const codeTab = [...host.querySelectorAll<HTMLButtonElement>('button')].find(b =>
    b.textContent?.includes('源码编辑'),
  )!
  await act(async () => { codeTab.click() })

  const area = host.querySelector<HTMLTextAreaElement>('textarea[aria-label="思维导图源码编辑"]')!
  expect(area).not.toBeNull()
  const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')?.set
  await act(async () => {
    setter?.call(area, 'mindmap\n  root((反向传播))\n    链式法则新节点')
    area.dispatchEvent(new Event('input', { bubbles: true }))
  })

  const saveBtn = [...host.querySelectorAll<HTMLButtonElement>('button')].find(b =>
    b.textContent?.includes('保存回本章导图'),
  )!
  await act(async () => { saveBtn.click() })
  await settle()

  expect(onSaveMindmap).toHaveBeenCalledWith('mindmap\n  root((反向传播))\n    链式法则新节点')
})
