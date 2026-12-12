import 'fake-indexeddb/auto'
import Dexie from 'dexie'
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { CardsPage } from './CardsPage'
import { TooltipProvider } from '../../ui'
import { db, openStudyDatabase, closeStudyDatabase, type LocalAnkiCard } from '../../db/studyDb'
import { syncEngine } from '../../sync/SyncEngine'
import { createLocalAnkiCard, queueAnkiReview } from '../../services/offlineAnki'
import { localStudyCard, offlineSessionQueue } from './cardModel'

let host: HTMLDivElement
let root: Root
let client: QueryClient
const user = { id: 12345, created_at: '2026-09-29T00:00:00Z' }
async function settle() { await act(async () => { await new Promise(r => setTimeout(r, 30)) }) }
function Location() {
  const location = useLocation()
  return <span data-location={location.pathname + location.search} />
}
async function render(url = '/anki') {
  act(() => root.render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[url]}><Location /><TooltipProvider><CardsPage /></TooltipProvider></MemoryRouter></QueryClientProvider>))
  await settle()
}
function due(id: number, overrides: Partial<LocalAnkiCard> = {}): LocalAnkiCard {
  return {
    _localId: `local-${id}`, _serverId: id, _syncStatus: 'synced', _updatedAt: '2020-01-01T00:00:00Z',
    _lastSyncedAt: null, _conflictAt: null, _conflictServerData: null,
    front: `卡片${id}`, back: `答案${id}`, source: 'manual', tags: null, note: null, category: '复习',
    due_at: '2020-01-01T00:00:00Z', interval_days: 1, ease_factor: 250, repetitions: 1, last_quality: 3,
    created_at: null, ...overrides,
  }
}
async function click(text: string) {
  const button = [...document.querySelectorAll('button')].find(b => b.textContent?.trim() === text)
  expect(button, text).toBeTruthy()
  await act(async () => button!.click())
  await settle()
}
function fill(id: string, value: string) {
  const element = document.getElementById(id) as HTMLTextAreaElement
  act(() => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(element, value)
    element.dispatchEvent(new Event('input', { bubbles: true }))
  })
}
beforeEach(async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  await openStudyDatabase(user)
  vi.spyOn(syncEngine, 'syncAll').mockResolvedValue()
  const offline = { status: 'offline' as const, online: false, failedCount: 0, conflictCount: 0 }
  vi.spyOn(syncEngine, 'getSnapshot').mockReturnValue(offline)
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  vi.stubGlobal('matchMedia', () => ({ matches: true }))
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  host = document.createElement('div'); document.body.append(host); root = createRoot(host)
})
afterEach(async () => {
  act(() => root.unmount()); host.remove(); client.clear()
  closeStudyDatabase()
  for (const name of await Dexie.getDatabaseNames()) await Dexie.delete(name)
  vi.restoreAllMocks(); vi.unstubAllGlobals()
})
it('opens one due server ID offline, grades only its local ID and stops after that card', async () => {
  await db.ankiCards.bulkAdd([due(1, { _localId: '42' }), due(42)])
  await render('/anki?start=1&card_id=42&from=today')
  expect(host.querySelector('[data-location]')?.getAttribute('data-location')).toBe('/anki?from=today')
  expect(host.textContent).toContain('1 / 1')
  expect(host.textContent).toContain('卡片42')
  expect(host.textContent).not.toContain('答案42')
  await act(async () => window.dispatchEvent(new KeyboardEvent('keydown', { key: ' ' })))
  expect(host.textContent).toContain('答案42')
  expect(await db.opQueue.count()).toBe(0)
  await act(async () => window.dispatchEvent(new KeyboardEvent('keydown', { key: '3' })))
  await settle()
  expect(host.textContent).toContain('这一轮做完了')
  expect(await db.opQueue.toArray()).toMatchObject([{ opType: 'review', localId: 'local-42' }])
  await click('回到卡组')
  expect(host.textContent).toContain('1 张卡的自评等待同步')
  await click('开始复习')
  expect(host.textContent).toContain('卡片1')
  expect(host.textContent).not.toContain('卡片42')
})

it('waits for the sync snapshot before deciding on a target absent from the initial deck', async () => {
  let finish!: () => void
  vi.mocked(syncEngine.syncAll).mockImplementationOnce(() => new Promise<void>(resolve => { finish = resolve }))
  await db.ankiCards.add(due(1))
  await render('/anki?start=1&card_id=2')
  expect(host.querySelector('article')).toBeNull()
  expect(host.textContent).not.toContain('暂时无法开始这条建议')
  await act(async () => { await db.ankiCards.add(due(2, { last_quality: null })); finish() })
  await settle()
  expect(host.textContent).toContain('卡片2')
  expect(host.textContent).toContain('1 / 1')
  expect(syncEngine.syncAll).toHaveBeenCalledTimes(1)
})

it('does not reopen a reviewed card or auto-start a replacement after queue changes', async () => {
  await db.ankiCards.bulkAdd([due(1), due(2)])
  await queueAnkiReview('local-2', 4)
  await render('/anki?start=1&card_id=2')
  expect(host.textContent).toContain('暂时无法开始这条建议')
  expect(host.textContent).toContain('1 张卡的自评等待同步')
  expect(host.querySelector('[data-location]')?.getAttribute('data-location')).toBe('/anki')
  await act(async () => {
    await db.opQueue.clear()
    await db.ankiCards.update('local-2', { _syncStatus: 'synced' })
  })
  await settle()
  expect(host.querySelector('article')).toBeNull()
  await click('开始复习')
  expect(host.textContent).toContain('1 / 2')
})

it.each(['', '1e0', '1&card_id=2', '2', '3', '4', '5', '6', '7', '999'])('does not auto-start an invalid, unavailable or unsynced target %s', async id => {
  await db.ankiCards.bulkAdd([
    due(1), due(2, { _syncStatus: 'conflicted' }), due(3, { _syncStatus: 'pending_update' }),
    due(4, { _syncStatus: 'sync_failed' }), due(5, { due_at: '2099-01-01T00:00:00Z' }),
    due(6, { retracted_at: '2020-12-01T00:00:00Z' }), due(7, { _syncStatus: 'pending_delete' }),
  ])
  await render(`/anki?start=1&card_id=${id}`)
  expect(host.textContent).toContain('暂时无法开始这条建议')
  expect(host.querySelector('article')).toBeNull()
  expect(await db.opQueue.count()).toBe(0)
  await click('回到今天')
  expect(host.querySelector('[data-location]')?.getAttribute('data-location')).toBe('/today')
})

it('creates and reviews offline through the routed page, then excludes the pending review after reopening', async () => {
  await render()
  expect(host.textContent).toContain('离线模式')
  await click('写一张卡')
  fill('card-front', '离线问题')
  fill('card-back', '离线答案')
  await click('保存')
  expect(await db.ankiCards.count()).toBe(1)
  expect(host.textContent).toContain('离线问题')
  await click('开始复习')
  await act(async () => window.dispatchEvent(new KeyboardEvent('keydown', { key: ' ' })))
  await act(async () => {
    window.dispatchEvent(new KeyboardEvent('keydown', { key: '3' }))
    window.dispatchEvent(new KeyboardEvent('keydown', { key: '1' }))
  })
  await settle()
  expect(host.textContent).toContain('等待同步后更新')
  expect(host.querySelector('[role="status"]')?.textContent).toContain('本机已保存')
  expect(host.querySelector('[role="status"]')?.textContent).toContain('下次：等待同步后更新')
  expect(host.textContent).toContain('这一轮做完了')
  expect(host.textContent).toContain('自评')
  expect(host.textContent).not.toMatch(/答对了|已熟练|明天再来/)
  await act(async () => {
    window.dispatchEvent(new KeyboardEvent('keydown', { key: '3' }))
  })
  expect((await db.opQueue.toArray()).map(o => o.opType)).toEqual(['create', 'review'])
  const review = (await db.opQueue.toArray()).find(o => o.opType === 'review')!
  expect(JSON.parse(review.payload).quality).toBe(4)
  await click('回到卡组')
  expect(host.textContent).toContain('1 张卡的自评等待同步')
  expect([...host.querySelectorAll('button')].some(b => b.textContent === '开始复习')).toBe(false)
  act(() => root.unmount())
  closeStudyDatabase(); await openStudyDatabase(user)
  root = createRoot(host); await render()
  expect(host.textContent).toContain('离线问题')
  expect(host.textContent).toContain('1 张卡的自评等待同步')
  expect((await db.opQueue.toArray()).find(o => o.opType === 'review')!.operationId).toBe(review.operationId)
})
it('excludes cards with unsynced edits, failures or conflicts and keeps local IDs distinct', async () => {
  const first = await createLocalAnkiCard({ front: '甲', back: '答' })
  const second = await createLocalAnkiCard({ front: '乙', back: '答' })
  const available = [first, second].map(c => localStudyCard(c, new Set()))
  expect(offlineSessionQueue(available)).toHaveLength(2)
  expect(offlineSessionQueue(available.map(c => ({ ...c, syncStatus: 'pending_update' })))).toEqual([])
  expect(offlineSessionQueue(available.map(c => ({ ...c, syncStatus: 'conflicted' })))).toEqual([])
  await render()
  expect(host.textContent).toContain('甲')
  act(() => root.unmount())
  closeStudyDatabase(); await openStudyDatabase({ ...user, id: 12346 })
  root = createRoot(host); await render()
  expect(host.textContent).not.toContain('甲')
  expect(host.textContent).toContain('还没有记忆卡')
})
