import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { TooltipProvider } from '@radix-ui/react-tooltip'
import { beforeEach, afterEach, expect, it, vi } from 'vitest'
import { Sidebar } from './Sidebar'
import { useShell } from './shellStore'
import { useLocaleStore } from '../../i18n'

const syncStatus = vi.hoisted(() => ({ status: 'idle', online: true, failedCount: 0, conflictCount: 0 }))
vi.mock('../../sync/useSyncStatus', () => ({ useSyncStatus: () => syncStatus }))

let host: HTMLDivElement
let root: Root
let client: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  localStorage.clear()
  Object.assign(syncStatus, { status: 'idle', online: true, failedCount: 0, conflictCount: 0 })
  useShell.setState({ sidebarCollapsed: false, coachChatOpen: true, coachChatPinned: false, showAllNav: false })
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(['conversations', 'sidebar', 'recent'], {
    pages: [[
      { id: 1, title: '置顶对话', is_pinned: true, is_archived: false, project_id: null, updated_at: '2026-11-14T10:00:00Z' },
      { id: 2, title: '最新对话', is_pinned: false, is_archived: false, project_id: null, updated_at: '2026-11-15T10:00:00Z' },
    ]], pageParams: [0],
  })
})

afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  client.clear()
  useLocaleStore.getState().setLocale('zh-CN')
})

it('updates navigation and sync copy in place when toggling locale and stays quiet when synced', async () => {
  await act(async () => {
    root.render(<MemoryRouter><QueryClientProvider client={client}><TooltipProvider><Sidebar ready={false} /></TooltipProvider></QueryClientProvider></MemoryRouter>)
  })
  const today = host.querySelector('[data-nav-key="today"]')
  expect(today?.textContent).toContain('今天')
  // Synced state stays quiet by default (no noisy "已同步" line).
  expect(host.textContent).not.toContain('已同步')
  await act(async () => useLocaleStore.getState().toggleLocale())
  expect(host.querySelector('[data-nav-key="today"]')).toBe(today)
  expect(today?.textContent).toContain('Today')
  expect(host.textContent).not.toContain('Synced')
  expect(host.textContent).toContain('置顶对话') // user title, not UI copy
  await act(async () => useLocaleStore.getState().toggleLocale())
  expect(today?.textContent).toContain('今天')
})

it('hides sync conflict action in account menu when conflictCount is 0 and shows it when > 0', async () => {
  await act(async () => {
    root.render(<MemoryRouter><QueryClientProvider client={client}><TooltipProvider><Sidebar ready={false} /></TooltipProvider></QueryClientProvider></MemoryRouter>)
  })
  const openAccountMenu = async () => {
    const account = host.querySelector<HTMLButtonElement>('button[aria-label="账户和设置"]')!
    await act(async () => {
      account.focus()
      account.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true, cancelable: true }))
    })
  }
  await openAccountMenu()
  expect(document.querySelector('[role="menu"]')?.textContent).not.toContain('处理同步冲突')
  await act(async () => {
    document.querySelector('[role="menu"]')?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
  })

  syncStatus.conflictCount = 2
  await act(async () => {
    root.render(<MemoryRouter><QueryClientProvider client={client}><TooltipProvider><Sidebar ready={false} /></TooltipProvider></QueryClientProvider></MemoryRouter>)
  })
  await openAccountMenu()
  expect(document.querySelector('[role="menu"]')?.textContent).toContain('处理同步冲突')
})

it('updates interpolated sync failures on language changes', async () => {
  syncStatus.failedCount = 3
  syncStatus.status = 'error'
  await act(async () => {
    root.render(<MemoryRouter><QueryClientProvider client={client}><TooltipProvider><Sidebar ready={false} /></TooltipProvider></QueryClientProvider></MemoryRouter>)
  })
  expect(host.textContent).toContain('同步失败 3')
  await act(async () => useLocaleStore.getState().toggleLocale())
  expect(host.textContent).toContain('Sync failed: 3')
  await act(async () => useLocaleStore.getState().toggleLocale())
  expect(host.textContent).toContain('同步失败 3')
})

it('renders coach conversations between 学习 and 资料', async () => {
  await act(async () => {
    root.render(<MemoryRouter><QueryClientProvider client={client}><TooltipProvider><Sidebar ready={false} /></TooltipProvider></QueryClientProvider></MemoryRouter>)
  })
  const nav = host.querySelector('nav[aria-label="页面"]')
  expect(nav).not.toBeNull()
  const labels = [...nav!.querySelectorAll('button')].map(button => button.textContent?.trim())
  const coach = labels.indexOf('学习')
  const first = labels.indexOf('置顶对话')
  const second = labels.indexOf('最新对话')
  const library = labels.indexOf('资料')
  expect(coach).toBeGreaterThanOrEqual(0)
  expect(first).toBeGreaterThan(coach)
  expect(second).toBeGreaterThan(first)
  expect(library).toBeGreaterThan(second)
})

it('keeps coach chat history open/collapsed state stable across route changes', async () => {
  await act(async () => {
    root.render(
      <MemoryRouter initialEntries={['/pomodoro']}>
        <QueryClientProvider client={client}>
          <TooltipProvider><Sidebar ready={false} /></TooltipProvider>
        </QueryClientProvider>
      </MemoryRouter>,
    )
  })
  const toggle = () => host.querySelector<HTMLButtonElement>('button[aria-label="收起对话管理"], button[aria-label="展开对话管理"]')!
  const chatButton = (label: string) =>
    [...host.querySelectorAll<HTMLButtonElement>('button')].find(b => b.textContent?.trim() === label)!

  // Entering /pomodoro auto-expands "更多工具" so deep links stay visible
  expect(chatButton('番茄钟')).toBeTruthy()
  // Clicking a conversation from 番茄钟 must NOT collapse the chat history
  expect(toggle().getAttribute('aria-expanded')).toBe('true')
  await act(async () => { chatButton('置顶对话').click() })
  expect(toggle().getAttribute('aria-expanded')).toBe('true')

  // Collapsing chat history manually must STAY collapsed when switching to 资料 or first click to 学习
  await act(async () => { toggle().click() })
  expect(toggle().getAttribute('aria-expanded')).toBe('false')
  await act(async () => { chatButton('资料').click() })
  expect(toggle().getAttribute('aria-expanded')).toBe('false')
  await act(async () => { chatButton('学习').click() })
  expect(toggle().getAttribute('aria-expanded')).toBe('false')

  // Clicking 学习 row again while already on 学习 directly toggles expand/collapse
  await act(async () => { chatButton('学习').click() })
  expect(toggle().getAttribute('aria-expanded')).toBe('true')
  await act(async () => { chatButton('学习').click() })
  expect(toggle().getAttribute('aria-expanded')).toBe('false')
})

it('always shows 洞察 for newcomers and defaults coach chat collapsed outside coach routes', async () => {
  useShell.setState({ sidebarCollapsed: false, coachChatOpen: false, coachChatPinned: false })
  await act(async () => {
    root.render(
      <MemoryRouter initialEntries={['/today']}>
        <QueryClientProvider client={client}>
          <TooltipProvider><Sidebar ready={false} /></TooltipProvider>
        </QueryClientProvider>
      </MemoryRouter>,
    )
  })
  const toggle = () => host.querySelector<HTMLButtonElement>('button[aria-label="收起对话管理"], button[aria-label="展开对话管理"]')!
  const navBtn = (key: string) => host.querySelector<HTMLButtonElement>(`[data-nav-key="${key}"]`)!
  const moreBtn = () => host.querySelector<HTMLButtonElement>('[data-testid="sidebar-more-tools"]')!

  // Phase 4 T4.2: default sidebar shows 4 core entries + collapsed "更多工具" group
  expect(navBtn('today')).not.toBeNull()
  expect(navBtn('coach')).not.toBeNull()
  expect(navBtn('library')).not.toBeNull()
  expect(navBtn('review')).not.toBeNull()
  expect(moreBtn()).not.toBeNull()
  expect(moreBtn().getAttribute('aria-expanded')).toBe('false')
  expect(host.querySelector('[data-nav-key="insight"]')).toBeNull()

  // Expanding "更多工具" reveals focus, plan, and insight entries
  await act(async () => { moreBtn().click() })
  expect(moreBtn().getAttribute('aria-expanded')).toBe('true')
  expect(navBtn('insight')).not.toBeNull()
  expect(navBtn('insight').textContent).toContain('洞察')

  // Outside coach routes, unpersisted coach chat starts collapsed
  expect(toggle().getAttribute('aria-expanded')).toBe('false')

  // Entering coach route auto-expands unpersisted coach chat
  await act(async () => { navBtn('coach').click() })
  expect(toggle().getAttribute('aria-expanded')).toBe('true')

  // Leaving coach route collapses it again while still unpersisted
  await act(async () => { navBtn('library').click() })
  expect(toggle().getAttribute('aria-expanded')).toBe('false')

  // Explicitly collapsing on coach route pins the preference collapsed
  await act(async () => { navBtn('coach').click() })
  expect(toggle().getAttribute('aria-expanded')).toBe('true')
  await act(async () => { toggle().click() })
  expect(toggle().getAttribute('aria-expanded')).toBe('false')
  expect(localStorage.getItem('mx_sidebar_coach_open')).toBe('false')
})
