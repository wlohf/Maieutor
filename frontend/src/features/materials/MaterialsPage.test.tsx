import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { TooltipProvider } from '@radix-ui/react-tooltip'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { MaterialItem } from '../../services/materialApi'
import { useChrome } from '../../app/shell/shellStore'
import { useMaterialUploadStore } from './materialUploadStore'

const apiMocks = vi.hoisted(() => ({
  listMaterials: vi.fn(),
  getMaterial: vi.fn(),
  listMaterialChapters: vi.fn(),
  createMaterial: vi.fn(),
  updateMaterial: vi.fn(),
  deleteMaterial: vi.fn(),
  listProjects: vi.fn(),
  getRagHealth: vi.fn(),
  getCurrentStudySession: vi.fn(),
}))

vi.mock('../../services/materialApi', async original => ({
  ...(await original<object>()),
  listMaterials: apiMocks.listMaterials,
  getMaterial: apiMocks.getMaterial,
  listMaterialChapters: apiMocks.listMaterialChapters,
  createMaterial: apiMocks.createMaterial,
  updateMaterial: apiMocks.updateMaterial,
  deleteMaterial: apiMocks.deleteMaterial,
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

vi.mock('../../ui/MarkdownLiveEditor', () => ({
  MarkdownLiveEditor: ({ value, onChange }: { value: string; onChange: (v: string) => void }) => (
    <textarea data-testid="md-editor" value={value} onChange={e => onChange(e.target.value)} />
  ),
}))

import { MaterialsPage } from './MaterialsPage'

let host: HTMLDivElement
let root: Root

function makeMaterial(id: number, title: string, file_type = 'md', content = '# 标题\n\n正文'): MaterialItem {
  return {
    id,
    title,
    file_type,
    content,
    content_status: 'extracted',
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
  }
}

async function renderPage(items: MaterialItem[]) {
  apiMocks.listMaterials.mockResolvedValue(items)
  apiMocks.getMaterial.mockImplementation(async (id: number) => items.find(i => i.id === id) ?? null)
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  await act(async () => {
    root.render(
      <QueryClientProvider client={qc}>
        <TooltipProvider>
          <MemoryRouter initialEntries={['/materials']}>
            <MaterialsPage />
          </MemoryRouter>
        </TooltipProvider>
      </QueryClientProvider>,
    )
  })
  await act(async () => {
    await new Promise(r => setTimeout(r, 60))
  })
}

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  vi.stubGlobal('matchMedia', vi.fn().mockReturnValue({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }))
  useMaterialUploadStore.getState().reset()
  apiMocks.listMaterials.mockReset().mockResolvedValue([])
  apiMocks.getMaterial.mockReset()
  apiMocks.listMaterialChapters.mockReset().mockResolvedValue([])
  apiMocks.createMaterial.mockReset()
  apiMocks.updateMaterial.mockReset()
  apiMocks.deleteMaterial.mockReset()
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

describe('MaterialsPage Obsidian-style tree and markdown workflow', () => {
  it('omits top-right chrome actions and places upload inside the directory tree toolbar without kind/sort filters', async () => {
    await renderPage([makeMaterial(1, 'Projects / 学习笔记')])

    expect(useChrome.getState().actions).toBeUndefined()

    expect(host.textContent).not.toContain('全部类型')
    expect(host.textContent).not.toContain('最近加入')
    expect(host.textContent).not.toContain('全部项目')
    expect(host.textContent).not.toContain('支持拖入 PDF')

    expect(host.querySelector('button[aria-label="刷新资料列表"]')).toBeNull()
    expect(host.querySelector('button[aria-label="新建 Markdown 文档"]')).toBeTruthy()
    expect(host.querySelector('button[aria-label="新建文件夹"]')).toBeTruthy()
    expect(host.querySelector('button[aria-label="上传资料"]')).toBeTruthy()
    expect(host.querySelector('button[aria-label="网址导入"]')).toBeTruthy()
    expect(host.querySelector('button[aria-label="批量操作"]')).toBeTruthy()
  })

  it('shows the project filter only when projects exist and docks bulk tools cleanly inside the shelf', async () => {
    apiMocks.listProjects.mockResolvedValue([
      {
        id: 10,
        name: '机器学习',
        description: null,
        color: '#3D7A4A',
        is_archived: false,
        created_at: '2026-12-01T00:00:00Z',
        updated_at: '2026-12-01T00:00:00Z',
      },
    ])

    await renderPage([makeMaterial(1, 'Projects / 学习笔记')])

    expect(host.textContent).toContain('全部项目')
    expect(host.textContent).not.toContain('支持拖入 PDF')

    const bulkBtn = host.querySelector('button[aria-label="批量操作"]') as HTMLButtonElement | null
    expect(bulkBtn).toBeTruthy()
    await act(async () => {
      bulkBtn!.click()
    })
    expect(host.querySelector('[role="region"][aria-label="批量操作"]')).toBeTruthy()
  })

  it('creates a Markdown doc inside a folder via its + action and opens it in edit mode', async () => {
    const existing = makeMaterial(1, 'Projects / 已有资料')
    const created = makeMaterial(2, 'Projects / 未命名文档', 'md', '# 未命名文档\n\n')
    apiMocks.listMaterials.mockResolvedValue([existing])
    apiMocks.createMaterial.mockResolvedValue(created)
    apiMocks.getMaterial.mockImplementation(async (id: number) => (id === 2 ? created : existing))

    await renderPage([existing])

    const addInFolderBtn = host.querySelector('button[aria-label="在「Projects」下新建文档"]') as HTMLButtonElement | null
    const folderMenuBtn = host.querySelector('button[aria-label="管理文件夹：Projects"]')
    expect(addInFolderBtn).toBeTruthy()
    expect(folderMenuBtn).toBeTruthy()

    const expandAllBtn = host.querySelector('button[aria-label="全部展开"]') as HTMLButtonElement | null
    expect(expandAllBtn).toBeTruthy()
    await act(async () => {
      expandAllBtn!.click()
    })
    expect(host.querySelector('button[aria-label="管理资料：已有资料"]')).toBeTruthy()

    await act(async () => {
      addInFolderBtn!.click()
      await new Promise(r => setTimeout(r, 80))
    })

    expect(apiMocks.createMaterial).toHaveBeenCalledTimes(1)
    expect(apiMocks.createMaterial).toHaveBeenCalledWith(
      expect.objectContaining({
        title: 'Projects / 未命名文档',
        file_type: 'md',
      }),
    )
    expect(host.querySelector('[data-testid="md-editor"]')).not.toBeNull()
  })

  it('omits 新建文档 from document menus and shows desktop explorer/copy-path actions only on Electron', async () => {
    const pdfDoc: MaterialItem = {
      ...makeMaterial(10, 'Projects / 论文.pdf', 'pdf', ''),
      file_path: 'data/uploads/paper.pdf',
    }
    const mdDoc = makeMaterial(11, 'Projects / 纯文本草稿', 'md', '# 草稿')

    // 1. Pure web mode: document menu has no 新建文档 and no 在系统资源管理器打开
    delete window.mnemoxDesktop
    await renderPage([pdfDoc, mdDoc])
    const expandAllBtn = host.querySelector('button[aria-label="全部展开"]') as HTMLButtonElement | null
    await act(async () => {
      expandAllBtn?.click()
    })

    const pdfMore = host.querySelector('button[aria-label="管理资料：论文"]') as HTMLButtonElement | null
    expect(pdfMore).toBeTruthy()
    await act(async () => {
      pdfMore!.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0 }))
      pdfMore!.click()
      await new Promise(r => setTimeout(r, 30))
    })
    expect(document.body.textContent).not.toContain('在系统资源管理器打开')
    expect(document.body.textContent).toContain('重命名')
    expect(document.body.textContent).toContain('删除资料')
    const menuItemsWeb = [...document.querySelectorAll('[role="menuitem"]')].map(el => el.textContent?.trim())
    expect(menuItemsWeb).not.toContain('新建文档')

    // Close menu and remount under Electron desktop bridge
    await act(async () => {
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
      root.unmount()
    })
    root = createRoot(host)

    const showInFolder = vi.fn().mockResolvedValue({ ok: true, path: 'C:\\Users\\demo\\data\\uploads\\paper.pdf' })
    const resolvePath = vi.fn().mockResolvedValue({ ok: true, path: 'C:\\Users\\demo\\data\\uploads\\paper.pdf' })
    window.mnemoxDesktop = {
      showDataFileInFolder: showInFolder,
      resolveDataFilePath: resolvePath,
    }
    try {
      await renderPage([pdfDoc, mdDoc])
      const expandAllDesktop = host.querySelector('button[aria-label="全部展开"]') as HTMLButtonElement | null
      await act(async () => {
        expandAllDesktop?.click()
      })

      // File-backed PDF shows 在系统资源管理器打开 and 复制路径
      const pdfMoreDesktop = host.querySelector('button[aria-label="管理资料：论文"]') as HTMLButtonElement | null
      await act(async () => {
        pdfMoreDesktop!.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0 }))
        pdfMoreDesktop!.click()
        await new Promise(r => setTimeout(r, 30))
      })
      const pdfMenuItems = [...document.querySelectorAll('[role="menuitem"]')].map(el => el.textContent?.trim())
      expect(pdfMenuItems).not.toContain('新建文档')
      expect(pdfMenuItems).toContain('在系统资源管理器打开')
      expect(pdfMenuItems).toContain('复制路径')

      // In-app MD without file_path hides 在系统资源管理器打开 but keeps 复制路径
      await act(async () => {
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
        await new Promise(r => setTimeout(r, 20))
      })
      const mdMoreDesktop = host.querySelector('button[aria-label="管理资料：纯文本草稿"]') as HTMLButtonElement | null
      await act(async () => {
        mdMoreDesktop!.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0 }))
        mdMoreDesktop!.click()
        await new Promise(r => setTimeout(r, 30))
      })
      const mdMenuItems = [...document.querySelectorAll('[role="menuitem"]')].map(el => el.textContent?.trim())
      expect(mdMenuItems).not.toContain('新建文档')
      expect(mdMenuItems).not.toContain('在系统资源管理器打开')
      expect(mdMenuItems).toContain('复制路径')
    } finally {
      delete window.mnemoxDesktop
    }
  })
})
