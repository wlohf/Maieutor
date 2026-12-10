import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { JournalList } from './JournalList'

const api = vi.hoisted(() => ({
  listCoachJournals: vi.fn(),
  deleteCoachJournal: vi.fn(),
  batchDeleteCoachJournals: vi.fn(),
  undoSleepMemory: vi.fn(),
  restoreSleepMemory: vi.fn(),
}))
vi.mock('../../services/coachJournalApi', () => api)
vi.mock('../../stores/authStore', () => ({ useAuthStore: (select: (v: {user: {id: number}}) => unknown) => select({user: {id: 777}}) }))

let root: Root
let element: HTMLDivElement
let qc: QueryClient
const entry = (i: number) => ({ id: i, local_date: `2026-11-${String(i).padStart(2, '0')}`, body: `学习手记${i}`, mode: 'template', evidence_refs: [{source:`review:${i}`,version:'abc',label:'复习'}], remembered: [], pending_count: 0 })

beforeEach(() => {
  api.listCoachJournals.mockReset().mockResolvedValue({items: [entry(12)], total: 1})
  element = document.createElement('div'); document.body.appendChild(element)
  root = createRoot(element)
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})
afterEach(async () => { await act(async () => root.unmount()); qc.clear(); element.remove() })
async function render() {
  await act(async () => { root.render(<MemoryRouter><QueryClientProvider client={qc}><JournalList /></QueryClientProvider></MemoryRouter>) })
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
}

it('renders dated journal and evidence without exposing raw source', async () => {
  await render()
  expect(element.textContent).toContain('学习手记12')
  expect(element.textContent).toContain('2026-11-12')
  expect(element.textContent).toContain('复习')
  expect(element.textContent).not.toContain('review:12')
})

it('renders the approved empty state', async () => {
  api.listCoachJournals.mockResolvedValue({items: [], total: 0})
  await render()
  expect(element.textContent).toContain('还没有手记')
})

it('paginates 30 items', async () => {
  api.listCoachJournals.mockImplementation(async (offset: number) => offset ? {items: [entry(31)], total: 31} : {items: Array.from({length: 30}, (_, i) => entry(i+1)), total: 31})
  await render()
  expect(element.textContent).toContain('加载更多')
  const button = Array.from(element.querySelectorAll('button')).find(b => b.textContent?.includes('加载更多'))!
  await act(async () => { button.click(); await new Promise(resolve => setTimeout(resolve, 60)) })
  expect(api.listCoachJournals).toHaveBeenCalledWith(30)
  await vi.waitFor(() => expect(element.textContent).toContain('学习手记31'), { timeout: 1000 })
})

it('supports batch selecting and deleting journals', async () => {
  api.listCoachJournals.mockResolvedValue({ items: [entry(1), entry(2)], total: 2 })
  api.batchDeleteCoachJournals.mockResolvedValue({ ok: true, deleted_ids: [1, 2], deleted_count: 2 })
  await render()
  const manageBtn = Array.from(element.querySelectorAll('button')).find(b => b.textContent?.includes('批量管理'))!
  await act(async () => { manageBtn.click() })
  const selectAll = element.querySelector<HTMLButtonElement>('[role="checkbox"]')!
  await act(async () => { selectAll.click() })
  const batchBtn = Array.from(element.querySelectorAll('button')).find(b => b.textContent?.includes('批量删除 (2)'))!
  await act(async () => { batchBtn.click() })
  const confirmBtn = Array.from(document.body.querySelectorAll('button')).find(b => b.textContent?.trim() === '批量删除')!
  await act(async () => { confirmBtn.click(); await new Promise(resolve => setTimeout(resolve, 20)) })
  expect(api.batchDeleteCoachJournals).toHaveBeenCalledWith([1, 2])
})
