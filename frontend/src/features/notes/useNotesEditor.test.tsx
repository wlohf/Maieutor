import 'fake-indexeddb/auto'
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import ToastUIEditor from '@toast-ui/editor'
import { closeStudyDatabase, db, openStudyDatabase } from '../../db/studyDb'
import { toast } from '../../ui/toast'
import { useNotesEditor, writeNoteDraftBackup } from './useNotesEditor'
import { MarkdownLiveEditor } from '../../ui/MarkdownLiveEditor'

vi.mock('../../sync/SyncEngine', () => ({
  syncEngine: { syncAll: vi.fn() },
}))

let root: Root
let host: HTMLDivElement

beforeEach(async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  if (typeof Range !== 'undefined' && !Range.prototype.getClientRects) {
    Range.prototype.getClientRects = () => ({ length: 0, item: () => null, [Symbol.iterator]: function* () {} }) as unknown as DOMRectList
    Range.prototype.getBoundingClientRect = () => new DOMRect(0, 0, 0, 0)
  }
  localStorage.clear()
  await openStudyDatabase({ id: 901, created_at: '2026-11-01T00:00:00Z' })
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

it('keeps equal-timestamp notes in a stable order across renders and silently autosaves to IndexedDB without looping', async () => {
  const sameTs = '2026-11-27T02:35:12.580801Z'
  await db.notes.bulkPut([
    { _localId: 'n-100', _serverId: 100, _syncStatus: 'synced', _updatedAt: sameTs, _lastSyncedAt: sameTs, _conflictAt: null, _conflictServerData: null, title: '大模型推理', content: '原文A', note_type: 'general', material_id: null, chapter_id: null, tags: '[]', links: '[]', created_at: sameTs },
    { _localId: 'n-108', _serverId: 108, _syncStatus: 'synced', _updatedAt: sameTs, _lastSyncedAt: sameTs, _conflictAt: null, _conflictServerData: null, title: '神经元电生理', content: '原文B', note_type: 'general', material_id: null, chapter_id: null, tags: '[]', links: '[]', created_at: sameTs },
    { _localId: 'n-112', _serverId: 112, _syncStatus: 'synced', _updatedAt: sameTs, _lastSyncedAt: sameTs, _conflictAt: null, _conflictServerData: null, title: '注意资源', content: '原文C', note_type: 'general', material_id: null, chapter_id: null, tags: '[]', links: '[]', created_at: sameTs },
    { _localId: 'n-104', _serverId: 104, _syncStatus: 'synced', _updatedAt: sameTs, _lastSyncedAt: sameTs, _conflictAt: null, _conflictServerData: null, title: '货币时间价值', content: '原文D', note_type: 'general', material_id: null, chapter_id: null, tags: '[]', links: '[]', created_at: sameTs },
  ])

  let latest!: ReturnType<typeof useNotesEditor>
  const orderHistory: string[][] = []
  function Harness({ tick }: { tick: number }) {
    const ed = useNotesEditor()
    latest = ed
    if (ed.visible.length > 0) orderHistory.push(ed.visible.map(n => n._localId))
    return <div data-tick={tick} data-status={ed.status}>{ed.visible.map(n => n.title).join(',')}</div>
  }

  await act(async () => root.render(<Harness tick={0} />))
  await act(async () => { await new Promise(r => setTimeout(r, 30)) })

  // Deterministic order by _serverId DESC when _updatedAt ties
  const initialOrder = orderHistory[orderHistory.length - 1]
  expect(initialOrder).toEqual(['n-112', 'n-108', 'n-104', 'n-100'])

  // Force multiple re-renders: order must NEVER flip
  await act(async () => root.render(<Harness tick={1} />))
  await act(async () => root.render(<Harness tick={2} />))
  await act(async () => root.render(<Harness tick={3} />))
  for (const snapshot of orderHistory) {
    expect(snapshot).toEqual(initialOrder)
  }

  // Edit active note -> becomes dirty -> silently persists to Dexie after 700ms and settles to 'clean' without looping
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  await act(async () => {
    latest.setContent('修改后的内容')
  })
  expect(latest.status).toBe('dirty')

  await act(async () => {
    await vi.advanceTimersByTimeAsync(750)
  })
  vi.useRealTimers()
  await act(async () => { await new Promise(r => setTimeout(r, 30)) })

  expect(latest.status).toBe('clean')
  expect(localStorage.getItem('mnemox_note_draft:n-112')).toBeNull()
  const persisted = await db.notes.get('n-112')
  expect(persisted?.content).toBe('修改后的内容')
  expect(persisted?._syncStatus).toBe('pending_update')

  // Re-render again and advance timers: status must stay 'clean' (never loop back to 'dirty')
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  await act(async () => root.render(<Harness tick={4} />))
  await act(async () => {
    await vi.advanceTimersByTimeAsync(2000)
  })
  expect(latest.status).toBe('clean')
})

it('does not falsely fire onChange when MarkdownLiveEditor loads bullet + bold + heading note content', async () => {
  const sample = [
    '### 核心直觉',
    '',
    '- **Transformer注意力机制**：自注意力计算与位置编码基础',
    '- **Token预算与上下文窗口**：长上下文衰减与窗口配额管理',
    '',
    '### 易错卡点与自测',
    '合上笔记后，尝试用不带术语的大白话解释「Transformer注意力机制」。',
  ].join('\n')

  const onChange = vi.fn()
  await act(async () => {
    root.render(<MarkdownLiveEditor value={sample} onChange={onChange} />)
  })
  await act(async () => {
    root.render(<MarkdownLiveEditor value={sample} onChange={onChange} />)
  })
  expect(onChange).not.toHaveBeenCalled()
})

it('flushes pending edits to Dexie on note switch without cross-overwriting, on visibilitychange/beforeunload, and on unmount', async () => {
  const ts = '2026-11-27T02:35:12.580801Z'
  await db.notes.bulkPut([
    { _localId: 'n-a', _serverId: 2, _syncStatus: 'synced', _updatedAt: ts, _lastSyncedAt: ts, _conflictAt: null, _conflictServerData: null, title: '笔记 A', content: '原始 A', note_type: 'general', material_id: null, chapter_id: null, tags: '[]', links: '[]', created_at: ts },
    { _localId: 'n-b', _serverId: 1, _syncStatus: 'synced', _updatedAt: ts, _lastSyncedAt: ts, _conflictAt: null, _conflictServerData: null, title: '笔记 B', content: '原始 B', note_type: 'general', material_id: null, chapter_id: null, tags: '[]', links: '[]', created_at: ts },
  ])

  let latest!: ReturnType<typeof useNotesEditor>
  function Harness() {
    latest = useNotesEditor()
    return <div>{latest.active?._localId}:{latest.content}</div>
  }

  await act(async () => root.render(<Harness />))
  await act(async () => { await new Promise(r => setTimeout(r, 30)) })
  expect(latest.active?._localId).toBe('n-a')

  // 1. Edit Note A within the 700ms debounce window and immediately switch to Note B.
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  await act(async () => {
    latest.setContent('切笔记前最后200ms输入')
  })
  expect(latest.status).toBe('dirty')

  const noteB = latest.notes.find(n => n._localId === 'n-b')!
  await act(async () => {
    latest.open(noteB)
  })
  vi.useRealTimers()
  await act(async () => { await new Promise(r => setTimeout(r, 40)) })

  // Note A must be persisted to Dexie and Note B must remain completely untouched.
  expect(latest.active?._localId).toBe('n-b')
  expect(latest.content).toBe('原始 B')
  expect((await db.notes.get('n-a'))?.content).toBe('切笔记前最后200ms输入')
  expect((await db.notes.get('n-b'))?.content).toBe('原始 B')

  // 2. visibilitychange (hidden) flushes immediately within 700ms.
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  await act(async () => {
    latest.setContent('切走标签页前输入')
  })
  expect(latest.status).toBe('dirty')
  const prevVis = Object.getOwnPropertyDescriptor(document, 'visibilityState')
  Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true })
  try {
    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'))
    })
  } finally {
    if (prevVis) Object.defineProperty(document, 'visibilityState', prevVis)
    else delete (document as { visibilityState?: string }).visibilityState
  }
  vi.useRealTimers()
  await act(async () => { await new Promise(r => setTimeout(r, 40)) })
  expect((await db.notes.get('n-b'))?.content).toBe('切走标签页前输入')

  // 3. beforeunload writes emergency backup synchronously AND kicks off flush.
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  await act(async () => {
    latest.setContent('关闭标签页前输入')
  })
  act(() => {
    window.dispatchEvent(new Event('beforeunload'))
  })
  expect(JSON.parse(localStorage.getItem('mnemox_note_draft:n-b') || 'null')?.content).toBe('关闭标签页前输入')
  vi.useRealTimers()
  await act(async () => { await new Promise(r => setTimeout(r, 40)) })
  expect((await db.notes.get('n-b'))?.content).toBe('关闭标签页前输入')

  // 4. Unmount flushes immediately within 700ms.
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  await act(async () => {
    latest.setContent('切路由卸载前输入')
  })
  act(() => root.unmount())
  vi.useRealTimers()
  await new Promise(r => setTimeout(r, 40))
  expect((await db.notes.get('n-b'))?.content).toBe('切路由卸载前输入')
})

it('recovers crash backup drafts automatically, supports immediate Ctrl+S save(), and cancels pending autosave on delete', async () => {
  const ts = '2026-11-27T02:35:12.580801Z'
  await db.notes.bulkPut([
    { _localId: 'n-recover', _serverId: 5, _syncStatus: 'synced', _updatedAt: ts, _lastSyncedAt: ts, _conflictAt: null, _conflictServerData: null, title: '恢复笔记', content: '旧正文', note_type: 'general', material_id: null, chapter_id: null, tags: '[]', links: '[]', created_at: ts },
  ])
  writeNoteDraftBackup('n-recover', { title: '恢复笔记', content: '崩溃前未落盘的内容', tags: ['恢复'] })

  let latest!: ReturnType<typeof useNotesEditor>
  function Harness() {
    latest = useNotesEditor()
    return <div>{latest.active?._localId}:{latest.status}</div>
  }

  await act(async () => root.render(<Harness />))
  await act(async () => { await new Promise(r => setTimeout(r, 40)) })

  // Recovered backup is immediately loaded into editor state and will auto-persist after 700ms (or on save()).
  expect(latest.content).toBe('崩溃前未落盘的内容')
  expect(latest.tags).toEqual(['恢复'])

  await act(async () => {
    await latest.save()
  })
  await act(async () => { await new Promise(r => setTimeout(r, 40)) })
  expect(latest.status).toBe('clean')
  expect(localStorage.getItem('mnemox_note_draft:n-recover')).toBeNull()
  expect((await db.notes.get('n-recover'))?.content).toBe('崩溃前未落盘的内容')

  // Pending edit cancelled cleanly when note is deleted before debounce fires.
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  await act(async () => {
    latest.setContent('即将删除前的临时编辑')
  })
  expect(latest.status).toBe('dirty')

  vi.useRealTimers()
  await act(async () => {
    const ok = await latest.remove()
    expect(ok).toBe(true)
  })
  await new Promise(r => setTimeout(r, 800))
  const deletedRow = await db.notes.get('n-recover')
  expect(deletedRow?._syncStatus).toBe('pending_delete')
  expect(deletedRow?.content).toBe('崩溃前未落盘的内容')
  expect(localStorage.getItem('mnemox_note_draft:n-recover')).toBeNull()
})

it('preserves localStorage backup and surfaces error without looping when persistence fails, then recovers on retry', async () => {
  const ts = '2026-11-27T02:35:12.580801Z'
  await db.notes.bulkPut([
    { _localId: 'n-err', _serverId: 9, _syncStatus: 'synced', _updatedAt: ts, _lastSyncedAt: ts, _conflictAt: null, _conflictServerData: null, title: '容错笔记', content: '初始内容', note_type: 'general', material_id: null, chapter_id: null, tags: '[]', links: '[]', created_at: ts },
  ])

  let latest!: ReturnType<typeof useNotesEditor>
  function Harness() {
    latest = useNotesEditor()
    return <div>{latest.status}:{latest.saveError ?? ''}</div>
  }

  await act(async () => root.render(<Harness />))
  await act(async () => { await new Promise(r => setTimeout(r, 30)) })

  // Force the Dexie transaction to fail once.
  const txSpy = vi.spyOn(db, 'transaction').mockRejectedValueOnce(new Error('磁盘空间不足'))
  try {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    await act(async () => {
      latest.setContent('关键学习总结')
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(750)
    })
    expect(latest.status).toBe('error')
    expect(latest.saveError).toContain('磁盘空间不足')
    expect(JSON.parse(localStorage.getItem('mnemox_note_draft:n-err') || 'null')?.content).toBe('关键学习总结')

    // Advancing timers further must NOT loop failing saves automatically.
    const callsAfterFirstFail = txSpy.mock.calls.length
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000)
    })
    expect(txSpy.mock.calls.length).toBe(callsAfterFirstFail)

    // Explicit retry succeeds and clears error + backup.
    vi.useRealTimers()
    txSpy.mockRestore()
    await act(async () => {
      const saved = await latest.save()
      expect(saved?.content).toBe('关键学习总结')
    })
    await act(async () => { await new Promise(r => setTimeout(r, 30)) })
    expect(latest.status).toBe('clean')
    expect(latest.saveError).toBeNull()
    expect(localStorage.getItem('mnemox_note_draft:n-err')).toBeNull()
    expect((await db.notes.get('n-err'))?.content).toBe('关键学习总结')
  } finally {
    txSpy.mockRestore()
  }
})

it('clears conflicting filters and keeps newly created/imported notes active while useLiveQuery catches up', async () => {
  const ts = '2026-11-27T02:35:12.580801Z'
  await db.notes.bulkPut([
    { _localId: 'n-existing', _serverId: 10, _syncStatus: 'synced', _updatedAt: ts, _lastSyncedAt: ts, _conflictAt: null, _conflictServerData: null, title: '旧笔记', content: '旧内容', note_type: 'general', material_id: null, chapter_id: null, tags: '["数学"]', links: '[]', created_at: ts },
  ])

  let latest!: ReturnType<typeof useNotesEditor>
  function Harness() {
    latest = useNotesEditor()
    return <div>{latest.active?._localId}</div>
  }

  await act(async () => root.render(<Harness />))
  await act(async () => { await new Promise(r => setTimeout(r, 30)) })

  // Apply conflicting search query and pending folder filter.
  await act(async () => {
    latest.setQuery('不存在的搜索词')
    latest.setFolder('pending')
  })
  expect(latest.visible).toHaveLength(0)

  let createdId = ''
  await act(async () => {
    const created = await latest.create()
    createdId = created._localId
  })
  // Immediately active even before Dexie live query emits, with conflicting filters cleared.
  expect(latest.query).toBe('')
  expect(latest.folder).toBe('all')
  expect(latest.active?._localId).toBe(createdId)

  await act(async () => { await new Promise(r => setTimeout(r, 40)) })
  expect(latest.active?._localId).toBe(createdId)
  expect(latest.visible.some(n => n._localId === createdId)).toBe(true)

  // Importing while filtered by a tag clears the conflicting tag filter and keeps the imported note active.
  await act(async () => {
    latest.setFolder('tag:数学')
    latest.setQuery('数学')
  })
  let importedId = ''
  await act(async () => {
    const imported = await latest.createNote({ title: '导入笔记', content: '来自 Obsidian', note_type: 'general', tags: [] })
    importedId = imported._localId
    latest.openCreated(imported)
  })
  expect(latest.query).toBe('')
  expect(latest.folder).toBe('all')
  expect(latest.active?._localId).toBe(importedId)

  await act(async () => { await new Promise(r => setTimeout(r, 40)) })
  expect(latest.active?._localId).toBe(importedId)
})

it('shows uploading placeholder, replaces on success, reverts + toasts on failure, and ignores post-unmount resolution', async () => {
  let capturedHook: ((blob: Blob | File, cb: (url: string, alt?: string) => void) => void) | null = null
  const origAddHook = ToastUIEditor.prototype.addHook
  const addHookSpy = vi.spyOn(ToastUIEditor.prototype, 'addHook').mockImplementation(function (this: any, ...args: unknown[]) {
    const [type, handler] = args
    if (type === 'addImageBlobHook') capturedHook = handler as typeof capturedHook
    return origAddHook.apply(this, args as [string, any])
  })
  const toastErrSpy = vi.spyOn(toast, 'error').mockImplementation(() => '')

  try {
    let resolveUpload!: (v: { url: string; markdown: string; alt: string } | null) => void
    const onUploadImage = vi.fn(() => new Promise<{ url: string; markdown: string; alt: string } | null>(r => { resolveUpload = r }))
    const onChange = vi.fn()

    await act(async () => {
      root.render(<MarkdownLiveEditor value="笔记开头" onChange={onChange} onUploadImage={onUploadImage} />)
    })
    expect(capturedHook).toBeTypeOf('function')

    // 1. Success flow: placeholder appears while pending, then replaced by real markdown + onChange notified.
    const file = new File(['abc'], 'diagram.png', { type: 'image/png' })
    act(() => {
      capturedHook!(file, vi.fn())
    })
    expect(host.textContent).toContain('上传中…')

    await act(async () => {
      resolveUpload({ url: '/api/images/1.png', markdown: '![diagram](/api/images/1.png)', alt: 'diagram' })
      await Promise.resolve()
    })
    expect(host.textContent).not.toContain('上传中…')
    expect(onChange).toHaveBeenCalled()
    expect(onChange.mock.calls[onChange.mock.calls.length - 1][0]).toContain('![diagram](/api/images/1.png)')

    // 2. Failure flow: placeholder is reverted and toast.error is shown.
    onChange.mockClear()
    const failUpload = vi.fn().mockResolvedValue(null)
    await act(async () => {
      root.render(<MarkdownLiveEditor value="纯文本" onChange={onChange} onUploadImage={failUpload} />)
    })
    await act(async () => {
      capturedHook!(file, vi.fn())
      await Promise.resolve()
    })
    expect(host.textContent).not.toContain('上传中…')
    expect(toastErrSpy).toHaveBeenCalledWith('图片上传失败')

    // 3. Unmount race: resolving after unmount must not throw or fire onChange.
    onChange.mockClear()
    let resolveLate!: (v: { url: string; markdown: string; alt: string } | null) => void
    const slowUpload = vi.fn(() => new Promise<{ url: string; markdown: string; alt: string } | null>(r => { resolveLate = r }))
    await act(async () => {
      root.render(<MarkdownLiveEditor value="切换前" onChange={onChange} onUploadImage={slowUpload} />)
    })
    act(() => {
      capturedHook!(file, vi.fn())
    })
    act(() => root.unmount())
    await act(async () => {
      resolveLate({ url: '/api/images/late.png', markdown: '![late](/api/images/late.png)', alt: 'late' })
      await Promise.resolve()
    })
    expect(onChange).not.toHaveBeenCalled()
  } finally {
    addHookSpy.mockRestore()
    toastErrSpy.mockRestore()
  }
})
