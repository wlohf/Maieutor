/** Adopt a note already persisted on the server (REST createNote / mindmap export)
 * directly into Dexie so `/notes` opens it immediately without waiting for SyncEngine.
 *
 * Does NOT enqueue another HTTP mutation and never overwrites unsynced local edits.
 */
import { db as activeDb, type LocalNote } from '../db/studyDb'
import { notesSyncAdapter } from './adapters/notesSyncAdapter'
import { serverMeta, serverVersion, type ServerEntity } from './syncProtocol'
import type { NoteItem } from '../services/noteApi'

export async function adoptServerNote(
  server: NoteItem | ServerEntity | null | undefined,
  db = activeDb,
): Promise<LocalNote | null> {
  if (!server || !Number.isSafeInteger(server.id) || server.id <= 0) {
    return null
  }

  const entity = server as unknown as ServerEntity
  const incomingVersion = serverVersion(entity)
  const mapped = (notesSyncAdapter.mapServer?.(entity) ?? {
    title: server.title ?? '',
    content: server.content ?? '',
    note_type: server.note_type ?? 'general',
    folder_path: server.folder_path ?? null,
    material_id: server.material_id ?? null,
    chapter_id: server.chapter_id ?? null,
    tags: JSON.stringify(server.tags ?? []),
    links: JSON.stringify(server.links ?? []),
    created_at: server.created_at ?? null,
  }) as Partial<LocalNote>
  const meta = serverMeta(entity)
  const fallbackNow = new Date().toISOString()

  try {
    return await db.transaction('rw', db.notes, db.opQueue, async () => {
      const existing = await db.notes.where('_serverId').equals(server.id).first()
      if (existing) {
        if (existing._syncStatus === 'conflicted') return existing
        const pending = await db.opQueue.where({ module: 'notes', localId: existing._localId }).count()
        if (pending > 0) return existing
        if (
          typeof existing._serverVersion === 'number'
          && incomingVersion != null
          && existing._serverVersion > incomingVersion
        ) {
          return existing
        }
        const updated: LocalNote = {
          ...existing,
          ...mapped,
          ...meta,
          _updatedAt: meta._updatedAt ?? existing._updatedAt ?? fallbackNow,
          _serverId: server.id,
          _syncStatus: 'synced',
          _conflictAt: null,
          _conflictServerData: null,
          _syncError: null,
          _syncFailedAt: null,
        }
        await db.notes.put(updated)
        return updated
      }

      const record: LocalNote = {
        _localId: crypto.randomUUID(),
        _serverId: server.id,
        _syncStatus: 'synced',
        _updatedAt: meta._updatedAt ?? fallbackNow,
        _lastSyncedAt: meta._lastSyncedAt ?? fallbackNow,
        _serverVersion: meta._serverVersion ?? null,
        _localRevision: 0,
        _conflictAt: null,
        _conflictServerData: null,
        _syncError: null,
        _syncFailedAt: null,
        title: '',
        content: '',
        note_type: 'general',
        folder_path: null,
        material_id: null,
        chapter_id: null,
        tags: '[]',
        links: '[]',
        created_at: null,
        ...mapped,
      }
      await db.notes.add(record)
      return record
    })
  } catch {
    return null
  }
}
