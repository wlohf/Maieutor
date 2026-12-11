import 'fake-indexeddb/auto'
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { TooltipProvider } from '@radix-ui/react-tooltip'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { closeStudyDatabase, db, openStudyDatabase } from '../../db/studyDb'
import { NotesPage } from './NotesPage'

vi.mock('../../sync/SyncEngine', () => ({
  syncEngine: { syncAll: vi.fn().mockResolvedValue(undefined) },
}))

vi.mock('../../services/obsidianImportApi', () => ({
  getObsidianCapabilities: vi.fn().mockResolvedValue({ vault_sync: false, vault_schedules: false }),
}))

vi.mock('../../ui/MarkdownLiveEditor', () => ({
  MarkdownLiveEditor: ({ value, onChange, placeholder }: { value: string; onChange: (v: string) => void; placeholder?: string }) => (
    <textarea
      data-testid="notes-md-editor"
      value={value}
      placeholder={placeholder}
      onChange={e => onChange(e.target.value)}
    />
  ),
}))

let root: Root
let host: HTMLDivElement

async function renderNotesPage(initialPath = '/notes') {
  await act(async () => {
    root.render(
      <TooltipProvider>
        <MemoryRouter initialEntries={[initialPath]}>
          <NotesPage />
        </MemoryRouter>
      </TooltipProvider>,
    )
  })
  await act(async () => {
    await new Promise(r => setTimeout(r, 40))
  })
}

beforeEach(async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  vi.stubGlobal('matchMedia', vi.fn().mockReturnValue({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }))
  localStorage.clear()
  await openStudyDatabase({ id: 902, created_at: '2026-11-01T00:00:00Z' })
  await db.notes.clear()
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})

afterEach(async () => {
  vi.useRealTimers()
  act(() => root?.unmount())
  host?.remove()
  await db.notes.clear()
  await closeStudyDatabase()
  vi.unstubAllGlobals()
})

describe('NotesPage always-tree sidebar and chrome-free silent autosave', () => {
  it('renders the empty state when there are 0 folders and 0 notes', async () => {
    await renderNotesPage()
    expect(host.textContent).toContain('还没有笔记')
    expect(host.querySelector('ul[aria-label="个人笔记目录树"]')).toBeNull()
  })

  it('always renders NoteTreeSection with full row action menus even when 0 folders exist, and hides manual save/delete/undo buttons', async () => {
    const ts = '2026-12-10T10:00:00Z'
    await db.notes.bulkPut([
      { _localId: 'n-1', _serverId: 1, _syncStatus: 'synced', _updatedAt: ts, _lastSyncedAt: ts, _conflictAt: null, _conflictServerData: null, title: '根目录笔记一', content: '内容一', note_type: 'general', folder_path: null, material_id: null, chapter_id: null, tags: '["线性代数"]', links: '[]', created_at: ts },
      { _localId: 'n-2', _serverId: 2, _syncStatus: 'synced', _updatedAt: ts, _lastSyncedAt: ts, _conflictAt: null, _conflictServerData: null, title: '根目录笔记二', content: '内容二', note_type: 'general', folder_path: null, material_id: null, chapter_id: null, tags: '[]', links: '[]', created_at: ts },
    ])

    await renderNotesPage()

    // File tree is ALWAYS used even with 0 folders — never degraded to flat cards.
    const tree = host.querySelector('ul[aria-label="个人笔记目录树"]')
    expect(tree).toBeTruthy()
    expect(host.querySelector('button[aria-label="管理笔记：根目录笔记一"]')).toBeTruthy()
    expect(host.querySelector('button[aria-label="管理笔记：根目录笔记二"]')).toBeTruthy()

    // Editor bar keeps Aa reading prefs and removes manual Save / Delete / Undo buttons.
    expect(host.querySelector('button[aria-label="阅读排版设置"]')).toBeTruthy()
    expect(host.querySelector('button[aria-label="删除笔记"]')).toBeNull()
    expect(host.querySelector('button[aria-label="放弃未保存的修改"]')).toBeNull()
    expect([...host.querySelectorAll('button')].some(b => b.textContent?.trim() === '保存')).toBe(false)
  })

  it('keeps the file tree and auto-expands matching folders while searching or filtering by tag, hiding unrelated empty folders', async () => {
    const ts = '2026-12-10T10:00:00Z'
    localStorage.setItem('maieutor:note-custom-folders:guest', JSON.stringify(['空文件夹']))
    await db.notes.bulkPut([
      { _localId: 'n-dp', _serverId: 11, _syncStatus: 'synced', _updatedAt: ts, _lastSyncedAt: ts, _conflictAt: null, _conflictServerData: null, title: '背包问题', content: '状态转移方程', note_type: 'general', folder_path: '算法 / 动态规划', material_id: null, chapter_id: null, tags: '["dp"]', links: '[]', created_at: ts },
      { _localId: 'n-other', _serverId: 12, _syncStatus: 'synced', _updatedAt: ts, _lastSyncedAt: ts, _conflictAt: null, _conflictServerData: null, title: '英语语法', content: '从句', note_type: 'general', folder_path: '语言', material_id: null, chapter_id: null, tags: '["英语"]', links: '[]', created_at: ts },
    ])

    await renderNotesPage()

    // Initially folders are collapsed, custom empty folder is visible.
    expect(host.querySelector('ul[aria-label="个人笔记目录树"]')).toBeTruthy()
    expect(host.textContent).toContain('空文件夹')
    expect(host.querySelector('button[aria-label="管理笔记：背包问题"]')).toBeNull()

    // Search for "背包": tree remains active, matching nested folder auto-expands, empty folder is hidden.
    const searchInput = host.querySelector('input[aria-label="搜索笔记"]') as HTMLInputElement
    expect(searchInput).toBeTruthy()
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!
      setter.call(searchInput, '背包')
      searchInput.dispatchEvent(new Event('input', { bubbles: true }))
    })

    expect(host.querySelector('ul[aria-label="个人笔记目录树"]')).toBeTruthy()
    expect(host.querySelector('button[aria-label="管理笔记：背包问题"]')).toBeTruthy()
    expect(host.textContent).not.toContain('空文件夹')
    expect(host.textContent).not.toContain('英语语法')

    // Clear search and filter by tag chip "#dp": tree stays active and auto-expands matching folder.
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!
      setter.call(searchInput, '')
      searchInput.dispatchEvent(new Event('input', { bubbles: true }))
    })
    const dpChip = [...host.querySelectorAll('button')].find(b => b.textContent?.includes('dp'))
    expect(dpChip).toBeTruthy()
    await act(async () => {
      dpChip!.click()
    })

    expect(host.querySelector('ul[aria-label="个人笔记目录树"]')).toBeTruthy()
    expect(host.querySelector('button[aria-label="管理笔记：背包问题"]')).toBeTruthy()
    expect(host.textContent).not.toContain('空文件夹')
  })

  it('silently autosaves edits via Ctrl+S without requiring a Save button', async () => {
    const ts = '2026-12-10T10:00:00Z'
    await db.notes.bulkPut([
      { _localId: 'n-save', _serverId: 21, _syncStatus: 'synced', _updatedAt: ts, _lastSyncedAt: ts, _conflictAt: null, _conflictServerData: null, title: '随手记录', content: '原始内容', note_type: 'general', folder_path: null, material_id: null, chapter_id: null, tags: '[]', links: '[]', created_at: ts },
    ])

    await renderNotesPage()

    const editor = host.querySelector('[data-testid="notes-md-editor"]') as HTMLTextAreaElement
    expect(editor).toBeTruthy()
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!
      setter.call(editor, '通过后台自动保存的新内容')
      editor.dispatchEvent(new Event('input', { bubbles: true }))
    })

    // Trigger Ctrl+S for immediate flush.
    await act(async () => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 's', ctrlKey: true, bubbles: true }))
    })
    await act(async () => {
      await new Promise(r => setTimeout(r, 40))
    })

    const saved = await db.notes.get('n-save')
    expect(saved?.content).toBe('通过后台自动保存的新内容')
    expect(host.querySelector('button[aria-label="放弃未保存的修改"]')).toBeNull()
  })

  it('opens the exact target note immediately when navigated with ?noteId=<serverId>', async () => {
    const olderTs = '2026-12-10T09:00:00Z'
    const newerTs = '2026-12-10T11:00:00Z'
    await db.notes.bulkPut([
      { _localId: 'n-newer', _serverId: 91, _syncStatus: 'synced', _updatedAt: newerTs, _lastSyncedAt: newerTs, _conflictAt: null, _conflictServerData: null, title: '最新普通笔记', content: '最新正文', note_type: 'general', folder_path: null, material_id: null, chapter_id: null, tags: '[]', links: '[]', created_at: newerTs },
      { _localId: 'n-target', _serverId: 88, _syncStatus: 'synced', _updatedAt: olderTs, _lastSyncedAt: olderTs, _conflictAt: null, _conflictServerData: null, title: '思维导图：第2章', content: '```mindmap\nmindmap\n  root((第2章))\n```', note_type: 'summary', folder_path: '导图', material_id: null, chapter_id: null, tags: '["思维导图"]', links: '[]', created_at: olderTs },
    ])

    await renderNotesPage('/notes?noteId=88')

    const titleInput = host.querySelector<HTMLTextAreaElement>('textarea[aria-label="笔记标题"]')
    const editor = host.querySelector<HTMLTextAreaElement>('[data-testid="notes-md-editor"]')
    expect(titleInput?.value).toBe('思维导图：第2章')
    expect(editor?.value).toContain('root((第2章))')
  })
})
