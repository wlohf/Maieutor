import 'fake-indexeddb/auto'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { closeStudyDatabase, db, openStudyDatabase } from '../db/studyDb'
import { adoptServerNote } from './adoptServerNote'
import { saveLocalOperation } from './enqueueOperation'

beforeEach(async () => {
  await openStudyDatabase({ id: 915, created_at: '2026-12-01T00:00:00Z' })
  await db.notes.clear()
  await db.opQueue.clear()
})

afterEach(async () => {
  await db.notes.clear()
  await db.opQueue.clear()
  await closeStudyDatabase()
})

describe('adoptServerNote', () => {
  it('immediately inserts a newly created server note as synced without enqueueing opQueue', async () => {
    const adopted = await adoptServerNote({
      id: 301,
      title: '思维导图：上下文工程',
      content: '```mindmap\nmindmap\n  root((上下文工程))\n```\n',
      note_type: 'summary',
      tags: ['思维导图'],
      links: [],
      created_at: '2026-12-10T10:00:00Z',
      updated_at: '2026-12-10T10:00:00Z',
      sync_version: 1,
    })

    expect(adopted).not.toBeNull()
    expect(adopted!._serverId).toBe(301)
    expect(adopted!._syncStatus).toBe('synced')
    expect(adopted!.title).toBe('思维导图：上下文工程')

    const stored = await db.notes.where('_serverId').equals(301).first()
    expect(stored?.content).toContain('root((上下文工程))')
    expect(await db.opQueue.count()).toBe(0)
  })

  it('does not overwrite unsynced local edits already queued in opQueue', async () => {
    const ts = '2026-12-10T10:00:00Z'
    await db.notes.add({
      _localId: 'local-302',
      _serverId: 302,
      _serverVersion: 1,
      _syncStatus: 'synced',
      _updatedAt: ts,
      _lastSyncedAt: ts,
      _conflictAt: null,
      _conflictServerData: null,
      title: '原始标题',
      content: '原始内容',
      note_type: 'general',
      folder_path: null,
      material_id: null,
      chapter_id: null,
      tags: '[]',
      links: '[]',
      created_at: ts,
    })
    await saveLocalOperation('notes', 'update', 'local-302', { content: '本地未同步修改' }, db)

    await adoptServerNote({
      id: 302,
      title: '服务器旧标题',
      content: '服务器内容',
      tags: [],
      links: [],
      updated_at: '2026-12-10T10:05:00Z',
      sync_version: 2,
    })

    const stored = await db.notes.get('local-302')
    expect(stored?.content).toBe('本地未同步修改')
  })
})
