import 'fake-indexeddb/auto'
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
  getMaterialSortPreferences: vi.fn(),
  updateMaterialSortPreference: vi.fn(),
  remapMaterialSortPreferences: vi.fn(),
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
  getMaterialSortPreferences: apiMocks.getMaterialSortPreferences,
  updateMaterialSortPreference: apiMocks.updateMaterialSortPreference,
  remapMaterialSortPreferences: apiMocks.remapMaterialSortPreferences,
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
    content_revision: 'a'.repeat(64),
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
  localStorage.removeItem('mx.materials.sort.anon')
  localStorage.removeItem('mx.materials.folders.anon')
  apiMocks.listMaterials.mockReset().mockResolvedValue([])
  apiMocks.getMaterial.mockReset()
  apiMocks.listMaterialChapters.mockReset().mockResolvedValue([])
  apiMocks.createMaterial.mockReset()
  apiMocks.updateMaterial.mockReset()
  apiMocks.deleteMaterial.mockReset()
  apiMocks.getMaterialSortPreferences.mockReset().mockResolvedValue({
    default_sort: 'name_asc',
    folder_sorts: {},
  })
  apiMocks.updateMaterialSortPreference.mockReset().mockImplementation(
    async (folderPath: string, sortMode: string | null) => ({
      default_sort: !folderPath && sortMode && sortMode !== 'inherit' ? sortMode : 'name_asc',
      folder_sorts: folderPath && sortMode && sortMode !== 'inherit' ? { [folderPath]: sortMode } : {},
    }),
  )
  apiMocks.remapMaterialSortPreferences.mockReset().mockResolvedValue({
    default_sort: 'name_asc',
    folder_sorts: {},
  })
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
  localStorage.removeItem('mx.materials.sort.anon')
  localStorage.removeItem('mx.materials.folders.anon')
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

  it('persists resizable/collapsible library shelf and offers split-compare action for personal notes', async () => {
    localStorage.removeItem('maieutor:materials-shelf-width')
    localStorage.removeItem('maieutor:materials-shelf-collapsed')
    const studyDb = await import('../../db/studyDb')
    await studyDb.openStudyDatabase({ id: 91, created_at: '2026-09-01' })
    await studyDb.db.notes.clear()

    try {
      await renderPage([])

      // Resize separator present
      const separator = host.querySelector<HTMLElement>('[role="separator"][aria-label="拖动调整资料库宽度"]')!
      expect(separator).not.toBeNull()

      // Collapse library sidebar and verify persisted state + expand button in empty state
      const collapseBtn = host.querySelector<HTMLButtonElement>('button[aria-label="收起资料库列表"]')!
      expect(collapseBtn).not.toBeNull()
      await act(async () => { collapseBtn.click() })
      expect(localStorage.getItem('maieutor:materials-shelf-collapsed')).toBe('1')

      const expandBtn = host.querySelector<HTMLButtonElement>('button[aria-label="展开资料库列表"]')!
      expect(expandBtn).not.toBeNull()
      await act(async () => { expandBtn.click() })
      expect(localStorage.getItem('maieutor:materials-shelf-collapsed')).toBe('0')

      // Create a personal note via button and verify 分栏对照打开 in note menu
      const newNoteBtn = host.querySelector<HTMLButtonElement>('button[aria-label="新建个人笔记"]')!
      await act(async () => {
        newNoteBtn.click()
        await new Promise(r => setTimeout(r, 60))
      })

      const noteMore = host.querySelector<HTMLButtonElement>('button[aria-label="管理笔记：新笔记"]')!
      expect(noteMore).not.toBeNull()
      await act(async () => {
        noteMore.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0 }))
        noteMore.click()
        await new Promise(r => setTimeout(r, 30))
      })
      const noteMenuItems = [...document.querySelectorAll('[role="menuitem"]')].map(el => el.textContent?.trim())
      expect(noteMenuItems).toContain('分栏对照打开')
    } finally {
      await studyDb.db.notes.clear().catch(() => {})
      studyDb.closeStudyDatabase()
      localStorage.removeItem('maieutor:materials-shelf-width')
      localStorage.removeItem('maieutor:materials-shelf-collapsed')
    }
  })

  it('sorts directory tree files naturally by default and persists global + per-folder sort overrides', async () => {
    const items: MaterialItem[] = [
      { ...makeMaterial(1, '课程 / 10. 第十讲.md'), created_at: '2026-12-05T00:00:00Z', updated_at: '2026-12-05T00:00:00Z' },
      { ...makeMaterial(2, '课程 / 2. 第二讲.md'), created_at: '2026-12-02T00:00:00Z', updated_at: '2026-12-10T00:00:00Z' },
      { ...makeMaterial(3, '课程 / 1. 第一讲.md'), created_at: '2026-12-01T00:00:00Z', updated_at: '' },
      { ...makeMaterial(4, '课程 / A_alpha.md'), created_at: '2026-12-04T00:00:00Z', updated_at: '2026-12-07T00:00:00Z' },
      { ...makeMaterial(5, '课程 / 中文讲义.md'), created_at: '2026-12-03T00:00:00Z', updated_at: '2026-12-08T00:00:00Z' },
      { ...makeMaterial(6, '参考 / 02_参考.md'), created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-11T00:00:00Z' },
      { ...makeMaterial(7, '参考 / 01_参考.md'), created_at: '2026-12-09T00:00:00Z', updated_at: '' },
    ]

    let serverPrefs: { default_sort: string; folder_sorts: Record<string, string> } = {
      default_sort: 'name_asc',
      folder_sorts: {},
    }
    apiMocks.getMaterialSortPreferences.mockImplementation(async () => serverPrefs)
    apiMocks.updateMaterialSortPreference.mockImplementation(
      async (folderPath: string, sortMode: string | null) => {
        if (!folderPath) {
          serverPrefs = {
            ...serverPrefs,
            default_sort: sortMode && sortMode !== 'inherit' ? sortMode : 'name_asc',
          }
        } else {
          const nextFolders = { ...serverPrefs.folder_sorts }
          if (!sortMode || sortMode === 'inherit') delete nextFolders[folderPath]
          else nextFolders[folderPath] = sortMode
          serverPrefs = { ...serverPrefs, folder_sorts: nextFolders }
        }
        return serverPrefs
      },
    )

    await renderPage(items)

    // Expand all folders to inspect leaf file order
    const expandAllBtn = host.querySelector<HTMLButtonElement>('button[aria-label="全部展开"]')!
    await act(async () => {
      expandAllBtn.click()
    })

    const getTreeFileTitles = () =>
      [...host.querySelectorAll<HTMLButtonElement>('[aria-label="资料目录树"] li[draggable="true"] button[title]')].map(btn =>
        btn.getAttribute('title'),
      )

    // Default natural sort: 参考 (01_参考, 02_参考) then 课程 (1., 2., 10., A_alpha, 中文讲义)
    expect(getTreeFileTitles()).toEqual([
      '01_参考',
      '02_参考',
      '1. 第一讲',
      '2. 第二讲',
      '10. 第十讲',
      'A_alpha',
      '中文讲义',
    ])

    // 1. Set independent per-folder sort override on 「课程」 to updated_desc
    const courseMenuBtn = host.querySelector<HTMLButtonElement>('button[aria-label="管理文件夹：课程"]')!
    await act(async () => {
      courseMenuBtn.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0 }))
      courseMenuBtn.click()
      await new Promise(r => setTimeout(r, 30))
    })

    const folderMenu = document.querySelector<HTMLElement>('[role="menu"]')!
    const folderMenuItems = [...folderMenu.querySelectorAll<HTMLElement>('[role="menuitem"]')]
    expect(folderMenuItems.map(el => el.textContent?.trim())).toEqual(
      expect.arrayContaining([
        '跟随默认（A→Z）',
        '文件名（数字 / A→Z）',
        '文件名（Z→A）',
        '编辑时间（从新到旧）',
        '编辑时间（从旧到新）',
        '创建时间（从新到旧）',
        '创建时间（从旧到新）',
      ]),
    )
    // Folder menu includes section separator, 2 Obsidian sort group dividers, and delete separator
    expect(folderMenu.querySelectorAll('[role="separator"]').length).toBe(4)

    const updatedDescFolderItem = folderMenuItems.find(el => el.textContent?.trim() === '编辑时间（从新到旧）')!
    await act(async () => {
      updatedDescFolderItem.click()
      await new Promise(r => setTimeout(r, 40))
    })

    expect(apiMocks.updateMaterialSortPreference).toHaveBeenCalledWith('课程', 'updated_desc')
    expect(JSON.parse(localStorage.getItem('mx.materials.sort.anon') || '{}')).toEqual({
      default_sort: 'name_asc',
      folder_sorts: { 课程: 'updated_desc' },
    })
    // Folder row shows subtle custom sort micro-badge for updated_desc
    expect(host.querySelector('[aria-label="当前文件夹独立排序：编辑时间（从新到旧）"]')?.textContent).toBe('编辑↓')
    // 「参考」 stays natural name_asc while 「课程」 switches to updated_desc (2. 12-10, 中文讲义 12-08, A_alpha 12-07, 10. 12-05, 1. fallback 12-01)
    expect(getTreeFileTitles()).toEqual([
      '01_参考',
      '02_参考',
      '2. 第二讲',
      '中文讲义',
      'A_alpha',
      '10. 第十讲',
      '1. 第一讲',
    ])

    // 1b. Switch 「课程」 override to created_desc and check 创建↓ badge
    const courseMenuBtn1b = host.querySelector<HTMLButtonElement>('button[aria-label="管理文件夹：课程"]')!
    await act(async () => {
      courseMenuBtn1b.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0 }))
      courseMenuBtn1b.click()
      await new Promise(r => setTimeout(r, 30))
    })
    const createdDescFolderItem = [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')].find(
      el => el.textContent?.trim() === '创建时间（从新到旧）',
    )!
    await act(async () => {
      createdDescFolderItem.click()
      await new Promise(r => setTimeout(r, 40))
    })
    expect(apiMocks.updateMaterialSortPreference).toHaveBeenCalledWith('课程', 'created_desc')
    expect(host.querySelector('[aria-label="当前文件夹独立排序：创建时间（从新到旧）"]')?.textContent).toBe('创建↓')
    expect(getTreeFileTitles()).toEqual([
      '01_参考',
      '02_参考',
      '10. 第十讲',
      'A_alpha',
      '中文讲义',
      '2. 第二讲',
      '1. 第一讲',
    ])

    // 2. Switch global default sort to updated_asc via sidebar toolbar menu (verify 6 items + 2 Obsidian group dividers)
    const globalSortBtn = host.querySelector<HTMLButtonElement>('button[aria-label^="默认排序方式："]')!
    expect(globalSortBtn).toBeTruthy()
    await act(async () => {
      globalSortBtn.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0 }))
      globalSortBtn.click()
      await new Promise(r => setTimeout(r, 30))
    })
    const globalMenu = document.querySelector<HTMLElement>('[role="menu"]')!
    const globalItems = [...globalMenu.querySelectorAll<HTMLElement>('[role="menuitem"]')]
    expect(globalItems.map(el => el.textContent?.trim())).toEqual([
      '文件名（数字 / A→Z）',
      '文件名（Z→A）',
      '编辑时间（从新到旧）',
      '编辑时间（从旧到新）',
      '创建时间（从新到旧）',
      '创建时间（从旧到新）',
    ])
    expect(globalMenu.querySelectorAll('[role="separator"]').length).toBe(2)

    const updatedAscGlobal = globalItems.find(el => el.textContent?.trim() === '编辑时间（从旧到新）')!
    await act(async () => {
      updatedAscGlobal.click()
      await new Promise(r => setTimeout(r, 40))
    })

    expect(apiMocks.updateMaterialSortPreference).toHaveBeenCalledWith('', 'updated_asc')
    // 「参考」 follows new global default updated_asc (01_参考 fallback 12-09 before 02_参考 updated 12-11), 「课程」 keeps created_desc override!
    expect(getTreeFileTitles()).toEqual([
      '01_参考',
      '02_参考',
      '10. 第十讲',
      'A_alpha',
      '中文讲义',
      '2. 第二讲',
      '1. 第一讲',
    ])

    // 3. Reset 「课程」 back to inherit default (now 编辑↑)
    const courseMenuBtn2 = host.querySelector<HTMLButtonElement>('button[aria-label="管理文件夹：课程"]')!
    await act(async () => {
      courseMenuBtn2.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0 }))
      courseMenuBtn2.click()
      await new Promise(r => setTimeout(r, 30))
    })
    const inheritItem = [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')].find(
      el => el.textContent?.trim() === '跟随默认（编辑↑）',
    )!
    expect(inheritItem).toBeTruthy()
    await act(async () => {
      inheritItem.click()
      await new Promise(r => setTimeout(r, 40))
    })

    expect(apiMocks.updateMaterialSortPreference).toHaveBeenCalledWith('课程', 'inherit')
    expect(host.querySelector('[aria-label^="当前文件夹独立排序："]')).toBeNull()
    expect(getTreeFileTitles()).toEqual([
      '01_参考',
      '02_参考',
      '1. 第一讲',
      '10. 第十讲',
      'A_alpha',
      '中文讲义',
      '2. 第二讲',
    ])
  })

  it('remaps sort preferences on folder rename/delete and rolls back optimistic update on server failure', async () => {
    localStorage.setItem('mx.materials.folders.anon', JSON.stringify(['空目录']))
    const doc = makeMaterial(20, '旧目录 / 01_笔记.md')
    apiMocks.updateMaterial.mockResolvedValue({ ...doc, title: '新目录 / 01_笔记.md' })

    await renderPage([doc])

    // Rename 「旧目录」 -> 「新目录」
    const oldMenuBtn = host.querySelector<HTMLButtonElement>('button[aria-label="管理文件夹：旧目录"]')!
    await act(async () => {
      oldMenuBtn.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0 }))
      oldMenuBtn.click()
      await new Promise(r => setTimeout(r, 30))
    })
    const renameItem = [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')].find(
      el => el.textContent?.trim() === '重命名文件夹',
    )!
    await act(async () => {
      renameItem.click()
      await new Promise(r => setTimeout(r, 30))
    })
    const nameInput = document.querySelector<HTMLInputElement>('input[aria-label="新文件夹名称"]')!
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!
      setter.call(nameInput, '新目录')
      nameInput.dispatchEvent(new Event('input', { bubbles: true }))
      await new Promise(r => setTimeout(r, 20))
    })
    const saveBtn = [...document.querySelectorAll<HTMLButtonElement>('button')].find(
      b => b.textContent?.trim() === '保存名称',
    )!
    await act(async () => {
      saveBtn.click()
      await new Promise(r => setTimeout(r, 40))
    })
    expect(apiMocks.remapMaterialSortPreferences).toHaveBeenCalledWith('旧目录', '新目录')

    // Delete empty custom folder 「空目录」
    const emptyMenuBtn = host.querySelector<HTMLButtonElement>('button[aria-label="管理文件夹：空目录"]')!
    await act(async () => {
      emptyMenuBtn.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0 }))
      emptyMenuBtn.click()
      await new Promise(r => setTimeout(r, 30))
    })
    const deleteItem = [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')].find(
      el => el.textContent?.trim() === '删除文件夹',
    )!
    await act(async () => {
      deleteItem.click()
      await new Promise(r => setTimeout(r, 40))
    })
    expect(apiMocks.remapMaterialSortPreferences).toHaveBeenCalledWith('空目录', null)

    // Rollback check: server fails when updating global sort
    apiMocks.updateMaterialSortPreference.mockRejectedValueOnce(new Error('network down'))
    const globalSortBtn = host.querySelector<HTMLButtonElement>('button[aria-label^="默认排序方式："]')!
    await act(async () => {
      globalSortBtn.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0 }))
      globalSortBtn.click()
      await new Promise(r => setTimeout(r, 30))
    })
    const createdAscItem = [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')].find(
      el => el.textContent?.trim() === '创建时间（从旧到新）',
    )!
    await act(async () => {
      createdAscItem.click()
      await new Promise(r => setTimeout(r, 60))
    })
    // Rolled back to name_asc
    expect(
      host.querySelector<HTMLButtonElement>('button[aria-label="默认排序方式：文件名（数字 / A→Z）"]'),
    ).toBeTruthy()
  })
})
