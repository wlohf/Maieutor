import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, afterEach, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  listConversations: vi.fn(),
  listProjects: vi.fn(),
  listProjectFolders: vi.fn(),
  createProject: vi.fn(),
  updateProject: vi.fn(),
  getProject: vi.fn(),
  batchUpdateProjectMaterials: vi.fn(),
  deleteProject: vi.fn(),
  updateConversation: vi.fn(),
  deleteConversation: vi.fn(),
}))
vi.mock('../../services/conversationApi', () => api)
const materials = vi.hoisted(() => ({ listMaterials: vi.fn() }))
vi.mock('../../services/materialApi', () => materials)
const sideThreadsApi = vi.hoisted(() => ({
  listSideThreads: vi.fn(),
  deleteSideThread: vi.fn(),
}))
vi.mock('../../services/sideThreadsApi', () => sideThreadsApi)

import { ChatSidebarSection } from './ChatSidebarSection'
import { useCompanion } from '../../features/companion/companionStore'
import { useLocaleStore } from '../../i18n'

let host: HTMLDivElement
let root: Root
let client: QueryClient
let onGo: ReturnType<typeof vi.fn<(to: string) => void>>

const project = {
  id: 12,
  name: 'RAG 学习',
  description: null,
  default_instructions: null,
  is_archived: false,
  color: '#abcabc',
  conversation_count: 1,
  created_at: '',
  updated_at: '',
}
const projectConversation = {
  id: 3,
  title: '检索入门',
  project_id: 12,
  is_pinned: false,
  is_archived: false,
  summary: null,
  created_at: '',
  updated_at: '',
}
const recentConversation = {
  id: 4,
  title: '黑五优惠厂商盘点',
  project_id: null,
  is_pinned: false,
  is_archived: false,
  summary: null,
  created_at: '',
  updated_at: '',
}
const pinnedConversation = {
  id: 5,
  title: '面试问题梳理',
  project_id: null,
  is_pinned: true,
  is_archived: false,
  summary: null,
  created_at: '',
  updated_at: '',
}

async function render(pathname = '/') {
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <ChatSidebarSection ready pathname={pathname} onGo={onGo} />
      </QueryClientProvider>,
    )
  })
}
async function flush() {
  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, 40))
  })
}
function buttonByText(label: string, container: ParentNode = host): HTMLButtonElement {
  const button = Array.from(container.querySelectorAll('button')).find(
    el => el.textContent?.trim() === label || el.textContent?.trim().startsWith(label),
  )
  if (!button) throw new Error('Missing button: ' + label)
  return button
}

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  localStorage.clear()
  vi.clearAllMocks()
  onGo = vi.fn<(to: string) => void>()
  api.listProjects.mockResolvedValue([project])
  api.listProjectFolders.mockResolvedValue([])
  api.getProject.mockResolvedValue({ ...project, material_ids: [15] })
  api.updateProject.mockResolvedValue(project)
  api.updateConversation.mockResolvedValue(recentConversation)
  api.batchUpdateProjectMaterials.mockResolvedValue(true)
  materials.listMaterials.mockResolvedValue([
    { id: 15, title: 'LangGraph 入门' },
    { id: 16, title: 'RAG 实践' },
  ])
  sideThreadsApi.listSideThreads.mockResolvedValue([
    {
      id: 91,
      conversation_id: 4,
      material_id: null,
      term: 'KV Cache 机制',
      source_excerpt: null,
      messages: [],
      confusion_point: '不知道 KV Cache 省了哪一步计算',
      resolution_summary: '缓存历史 token 的 Key 和 Value 矩阵避免重复投影',
      review_prompt: null,
      review_answer: null,
      distill_model: null,
      status: 'resolved',
      inject_main_context: true,
      anki_card_id: null,
      anki_dismissed: false,
      created_at: '',
      updated_at: '',
    },
  ])
  sideThreadsApi.deleteSideThread.mockResolvedValue(undefined)
  useCompanion.setState({ open: false, mode: 'quick', sideThreadId: null })
  api.listConversations.mockImplementation(
    async (options: { archived?: boolean; project_id?: number; search?: string; skip?: number; limit?: number } = {}) => {
      const all = [pinnedConversation, projectConversation, recentConversation]
      if (options.archived) return [{ ...recentConversation, is_archived: true }]
      if (options.search) return all.filter(c => c.title.includes(options.search!))
      if (options.project_id !== undefined) return all.filter(c => c.project_id === options.project_id)
      const skip = options.skip ?? 0
      const limit = options.limit ?? 50
      return all.slice(skip, skip + limit)
    },
  )
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})

afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  client.clear()
  useLocaleStore.getState().setLocale('zh-CN')
})

it('updates an open confirmation without translating its user title', async () => {
  await render()
  await flush()
  const trigger = host.querySelector<HTMLButtonElement>('button[aria-label="管理对话：黑五优惠厂商盘点"]')!
  await act(async () => trigger.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true })))
  const deleteItem = [...document.body.querySelectorAll<HTMLElement>('[role="menuitem"]')].find(el => el.textContent?.trim() === '永久删除')!
  await act(async () => deleteItem.click())
  expect(document.body.textContent).toContain('「黑五优惠厂商盘点」的消息将永久删除')
  await act(async () => useLocaleStore.getState().toggleLocale())
  expect(document.body.textContent).toContain('Messages in “黑五优惠厂商盘点” will be permanently deleted')
  expect(buttonByText('Permanently delete', document.body)).toBeTruthy()
  expect(buttonByText('Cancel', document.body)).toBeTruthy()
  await act(async () => useLocaleStore.getState().toggleLocale())
  expect(buttonByText('永久删除', document.body)).toBeTruthy()
  expect(buttonByText('取消', document.body)).toBeTruthy()
})

it('shows project chats both inside expanded projects and in 最近对话, without 全部/未分类 pills', async () => {
  await render()
  await flush()

  expect(host.textContent).not.toContain('全部')
  expect(host.textContent).not.toContain('未分类')
  expect(host.textContent).not.toContain('归档')

  const sections = [...host.querySelectorAll('[aria-label="置顶对话"], [aria-label="项目"], [aria-label="最近对话"]')]
  expect(sections.map(el => el.getAttribute('aria-label'))).toEqual(['置顶对话', '项目', '最近对话'])

  // Pinned chat appears in 置顶; both project chat (检索入门) and standalone chat appear in 最近对话
  const pinnedSection = host.querySelector<HTMLElement>('[aria-label="置顶对话"]')!
  const projectsSection = host.querySelector<HTMLElement>('[aria-label="项目"]')!
  const recentSection = host.querySelector<HTMLElement>('[aria-label="最近对话"]')!
  expect(buttonByText('面试问题梳理', pinnedSection)).toBeTruthy()
  expect(buttonByText('检索入门', recentSection)).toBeTruthy()
  expect(buttonByText('黑五优惠厂商盘点', recentSection)).toBeTruthy()
  expect(projectsSection.textContent).not.toContain('检索入门')

  // Clicking a project expands its conversations inline without navigating away
  const projectBtn = buttonByText('RAG 学习', projectsSection)
  expect(projectBtn.getAttribute('aria-expanded')).toBe('false')
  await act(async () => { projectBtn.click() })
  await flush()
  expect(projectBtn.getAttribute('aria-expanded')).toBe('true')
  expect(onGo).not.toHaveBeenCalled()
  expect(api.listConversations).toHaveBeenCalledWith(expect.objectContaining({ project_id: 12, archived: false }))
  // Now 检索入门 appears BOTH under RAG 学习 AND under 最近对话
  expect(buttonByText('检索入门', projectsSection)).toBeTruthy()
  expect(buttonByText('检索入门', recentSection)).toBeTruthy()

  // Clicking section rows (置顶 / 项目 / 最近对话) toggles expand/collapse directly
  const projectsHeader = buttonByText('项目', projectsSection)
  expect(projectsHeader.getAttribute('aria-expanded')).toBe('true')
  await act(async () => { projectsHeader.click() })
  expect(projectsHeader.getAttribute('aria-expanded')).toBe('false')

  const recentHeader = buttonByText('最近对话', recentSection)
  expect(recentHeader.getAttribute('aria-expanded')).toBe('true')
  await act(async () => { recentHeader.click() })
  expect(recentHeader.getAttribute('aria-expanded')).toBe('false')
})

it('shows 8 recent conversations by default and reveals 8 more on scroll / load more', async () => {
  const many = Array.from({ length: 18 }, (_, i) => ({
    id: 100 + i,
    title: `对话记录 ${i + 1}`,
    project_id: i % 3 === 0 ? 12 : null,
    is_pinned: false,
    is_archived: false,
    summary: null,
    created_at: '',
    updated_at: '',
  }))
  api.listConversations.mockImplementation(
    async (options: { project_id?: number; skip?: number; limit?: number } = {}) => {
      if (options.project_id !== undefined) return many.filter(c => c.project_id === options.project_id)
      const skip = options.skip ?? 0
      const limit = options.limit ?? 24
      return many.slice(skip, skip + limit)
    },
  )

  await render()
  await flush()

  const recentSection = host.querySelector<HTMLElement>('[aria-label="最近对话"]')!
  const recentItems = () => recentSection.querySelectorAll('[draggable="true"]')
  expect(recentItems().length).toBe(8)
  expect(recentSection.textContent).toContain('下滑加载更多')

  // Clicking or scrolling loads the next 8 items (8 -> 16)
  await act(async () => {
    buttonByText('下滑加载更多', recentSection).click()
  })
  expect(recentItems().length).toBe(16)

  // Wait past debounce and wheel-scroll at bottom to load the final 2 items (16 -> 18)
  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, 250))
    const historyEl = recentSection.querySelector<HTMLElement>('[onwheel], div[class*="chatHistory"]')!
    historyEl.dispatchEvent(new WheelEvent('wheel', { deltaY: 120, bubbles: true }))
  })
  expect(recentItems().length).toBe(18)
  expect(recentSection.textContent).not.toContain('下滑加载更多')
})

it('opens the create-project dialog with project instructions', async () => {
  await render()
  await act(async () => {
    host.querySelector<HTMLButtonElement>('button[aria-label="新建项目"]')?.click()
  })
  expect(document.body.textContent).toContain('新建项目')
  expect(document.body.textContent).toContain('项目专属指令')
  expect(document.body.querySelector<HTMLInputElement>('input[placeholder="例如：Agent 学习"]')).not.toBeNull()
})

it('opens a conversation management menu with move and delete actions', async () => {
  await render()
  await flush()
  const trigger = host.querySelector<HTMLButtonElement>('button[aria-label="管理对话：黑五优惠厂商盘点"]')
  expect(trigger).not.toBeNull()
  await act(async () => {
    trigger!.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }))
  })
  expect(document.body.textContent).toContain('移动到项目 / 分类')
  expect(document.body.textContent).not.toContain('归档对话')
  expect(document.body.textContent).toContain('永久删除')
})

it('edits project color and saves multiple material attachments without removing existing links', async () => {
  await render()
  await flush()
  const trigger = host.querySelector<HTMLButtonElement>('button[aria-label="管理项目：RAG 学习"]')!
  await act(async () => {
    trigger.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }))
  })
  const edit = [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')].find(el =>
    el.textContent?.includes('编辑项目'),
  )
  expect(edit).toBeTruthy()
  await act(async () => { edit!.click() })
  await flush()
  expect(api.getProject).toHaveBeenCalledWith(12)
  expect(materials.listMaterials).toHaveBeenCalled()
  const nextColor = document.querySelector<HTMLButtonElement>('button[aria-label="选择颜色 #16a34a"]')!
  expect(nextColor).toBeTruthy()
  await act(async () => { nextColor.click() })
  expect(nextColor.getAttribute('aria-pressed')).toBe('true')
  const checkbox = [...document.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')].find(input =>
    input.closest('label')?.textContent?.includes('RAG 实践'),
  )!
  expect(checkbox.checked).toBe(false)
  await act(async () => { checkbox.click() })
  const save = [...document.querySelectorAll<HTMLButtonElement>('button')].find(el => el.textContent?.trim() === '保存')!
  await act(async () => {
    save.click()
    await new Promise(resolve => setTimeout(resolve, 40))
  })
  expect(api.updateProject).toHaveBeenCalledWith(12, expect.objectContaining({ color: '#16a34a' }))
  expect(api.batchUpdateProjectMaterials).toHaveBeenCalledWith(12, [16], [])
})

it('drags a recent conversation into a project and expands that project', async () => {
  await render()
  await flush()
  const recentSection = host.querySelector<HTMLElement>('[aria-label="最近对话"]')!
  const row = buttonByText('黑五优惠厂商盘点', recentSection).closest<HTMLElement>('[draggable="true"]')!
  const transfer = { effectAllowed: '', dropEffect: '', setData: vi.fn(), getData: vi.fn() }
  const drag = new Event('dragstart', { bubbles: true, cancelable: true })
  Object.defineProperty(drag, 'dataTransfer', { value: transfer })
  await act(async () => { row.dispatchEvent(drag) })
  const drop = new Event('drop', { bubbles: true, cancelable: true })
  Object.defineProperty(drop, 'dataTransfer', { value: transfer })
  const target = host.querySelector<HTMLElement>('[title="RAG 学习"]')!
  await act(async () => {
    target.dispatchEvent(drop)
    await new Promise(resolve => setTimeout(resolve, 30))
  })
  expect(api.updateConversation).toHaveBeenCalledWith(4, { project_id: 12 })
  expect(buttonByText('RAG 学习').getAttribute('aria-expanded')).toBe('true')
})

it('drags a conversation out of an expanded project onto 最近对话 to unfile it', async () => {
  await render()
  await flush()
  const projectsSection = host.querySelector<HTMLElement>('[aria-label="项目"]')!
  await act(async () => { buttonByText('RAG 学习', projectsSection).click() })
  await flush()

  const projectChatRow = buttonByText('检索入门', projectsSection).closest<HTMLElement>('[draggable="true"]')!
  const transfer = { effectAllowed: '', dropEffect: '', setData: vi.fn(), getData: vi.fn() }
  const drag = new Event('dragstart', { bubbles: true, cancelable: true })
  Object.defineProperty(drag, 'dataTransfer', { value: transfer })
  await act(async () => { projectChatRow.dispatchEvent(drag) })

  const recentDropZone = host.querySelector<HTMLElement>('[aria-label="最近对话"]')!
  const drop = new Event('drop', { bubbles: true, cancelable: true })
  Object.defineProperty(drop, 'dataTransfer', { value: transfer })
  await act(async () => {
    recentDropZone.dispatchEvent(drop)
    await new Promise(resolve => setTimeout(resolve, 30))
  })
  expect(api.updateConversation).toHaveBeenCalledWith(3, { project_id: null })
})

it('renders 临时提问 alongside 项目 and 最近对话 and opens the side thread drawer on click', async () => {
  await render()
  await flush()

  const sideSection = host.querySelector<HTMLElement>('[aria-label="临时提问"]')!
  expect(sideSection).toBeTruthy()
  expect(sideSection.textContent).toContain('临时提问')
  expect(sideSection.textContent).toContain('KV Cache 机制')

  const itemBtn = buttonByText('KV Cache 机制', sideSection)
  await act(async () => {
    itemBtn.click()
  })

  expect(onGo).toHaveBeenCalledWith('/conversations/4')
  expect(useCompanion.getState().open).toBe(true)
  expect(useCompanion.getState().mode).toBe('side')
  expect(useCompanion.getState().sideThreadId).toBe(91)
})
