import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { OfflineNoteItem } from '../../hooks/useOfflineNotes'
import { toast } from '../../ui'
import { writeNoteDraftBackup } from '../notes/useNotesEditor'
import { EmbeddedNoteEditor } from './EmbeddedNoteEditor'

vi.mock('../../ui/MarkdownLiveEditor', () => ({
  MarkdownLiveEditor: ({ value, onChange }: { value: string; onChange: (v: string) => void }) => (
    <textarea
      data-testid="embedded-md-editor"
      value={value}
      onChange={e => onChange(e.target.value)}
    />
  ),
}))

function makeNote(id: string, overrides: Partial<OfflineNoteItem> = {}): OfflineNoteItem {
  return {
    _localId: id,
    _serverId: 1,
    _syncStatus: 'synced',
    title: '初始标题',
    content: '初始内容',
    note_type: 'general',
    folder_path: null,
    material_id: null,
    chapter_id: null,
    tags: [],
    links: [],
    created_at: '2026-12-10T00:00:00Z',
    updated_at: '2026-12-10T00:00:00Z',
    ...overrides,
  }
}

let root: Root
let host: HTMLDivElement

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  localStorage.clear()
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})

afterEach(() => {
  vi.useRealTimers()
  act(() => root?.unmount())
  host?.remove()
})

describe('EmbeddedNoteEditor hardened silent autosave', () => {
  it('persists trailing edits typed while a previous save is in flight without dropping keystrokes', async () => {
    let resolveFirst!: () => void
    let callCount = 0
    const onSave = vi.fn().mockImplementation(async () => {
      callCount += 1
      if (callCount === 1) {
        await new Promise<void>(r => { resolveFirst = r })
      }
    })
    const note = makeNote('en-1')

    await act(async () => {
      root.render(<EmbeddedNoteEditor note={note} onSave={onSave} />)
      await Promise.resolve()
    })

    const editor = host.querySelector('[data-testid="embedded-md-editor"]') as HTMLTextAreaElement
    const setVal = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!

    vi.useFakeTimers()
    await act(async () => {
      setVal.call(editor, '第一段')
      editor.dispatchEvent(new Event('input', { bubbles: true }))
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(750)
    })
    expect(onSave).toHaveBeenCalledTimes(1)
    expect(onSave).toHaveBeenNthCalledWith(1, 'en-1', expect.objectContaining({ content: '第一段' }))

    // User keeps typing while the first save promise is still pending.
    await act(async () => {
      setVal.call(editor, '第一段 + 并发补充')
      editor.dispatchEvent(new Event('input', { bubbles: true }))
    })

    // Resolve first flight -> serialized loop immediately persists the newer edit.
    await act(async () => {
      resolveFirst()
      await Promise.resolve()
      await Promise.resolve()
    })
    vi.useRealTimers()

    expect(onSave).toHaveBeenCalledTimes(2)
    expect(onSave).toHaveBeenNthCalledWith(2, 'en-1', expect.objectContaining({ content: '第一段 + 并发补充' }))
    expect(localStorage.getItem('mnemox_note_draft:en-1')).toBeNull()
  })

  it('recovers crash backup on mount and notifies once on save failure without spamming', async () => {
    const errSpy = vi.spyOn(toast, 'error').mockImplementation(() => '')
    const okSpy = vi.spyOn(toast, 'success').mockImplementation(() => '')
    try {
      writeNoteDraftBackup('en-2', { title: '恢复标题', content: '未落盘内容', tags: ['重要'] })
      const onSave = vi.fn()
        .mockRejectedValueOnce(new Error('network down'))
        .mockResolvedValueOnce(undefined)
      const note = makeNote('en-2')

      vi.useFakeTimers()
      await act(async () => {
        root.render(<EmbeddedNoteEditor note={note} onSave={onSave} />)
        await Promise.resolve()
      })

      // Advance 750ms -> autosave attempts to persist recovered draft and fails once.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(750)
      })
      expect(onSave).toHaveBeenCalledTimes(1)
      expect(errSpy).toHaveBeenCalledTimes(1)
      expect(okSpy).not.toHaveBeenCalled()
      expect(JSON.parse(localStorage.getItem('mnemox_note_draft:en-2') || 'null')?.content).toBe('未落盘内容')

      // Advancing further timers must NOT spam retries or error toasts.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3000)
      })
      expect(onSave).toHaveBeenCalledTimes(1)
      expect(errSpy).toHaveBeenCalledTimes(1)

      // Ctrl+S explicitly retries silently on success and clears backup.
      await act(async () => {
        window.dispatchEvent(new KeyboardEvent('keydown', { key: 's', ctrlKey: true, bubbles: true }))
        await Promise.resolve()
      })
      expect(onSave).toHaveBeenCalledTimes(2)
      expect(okSpy).not.toHaveBeenCalled()
      expect(localStorage.getItem('mnemox_note_draft:en-2')).toBeNull()
    } finally {
      errSpy.mockRestore()
      okSpy.mockRestore()
    }
  })
})
