import { useLiveQuery } from 'dexie-react-hooks'
import { db as activeDb, type LocalAnkiCard } from '../db/studyDb'
import { createLocalAnkiCard, queueAnkiReview } from '../services/offlineAnki'
import { saveLocalOperation } from '../sync/enqueueOperation'

const EMPTY_CARDS: LocalAnkiCard[] = []
const EMPTY_REVIEWS = new Set<string>()

export function useOfflineAnki() {
  const db = activeDb
  const snapshot = useLiveQuery(() => db.transaction('r', db.ankiCards, db.opQueue, async () => ({
    cards: await db.ankiCards.where('_syncStatus').notEqual('pending_delete').toArray(),
    pendingReviews: new Set((await db.opQueue.where('module').equals('ankiCards').toArray())
      .filter(op => op.opType === 'review').map(op => op.localId)),
    error: null as string | null,
  })).catch((error: unknown) => ({ cards: EMPTY_CARDS, pendingReviews: EMPTY_REVIEWS, error: error instanceof Error ? error.message : '无法读取本机卡片' })), [db])
  return {
    cards: snapshot?.cards ?? EMPTY_CARDS, pendingReviews: snapshot?.pendingReviews ?? EMPTY_REVIEWS,
    loading: snapshot === undefined, error: snapshot?.error,
    async createCard(data: { front: string; back: string; category?: string; tags?: string; note?: string }) {
      const saved = await createLocalAnkiCard(data, db)
      return saved
    },
    async updateCard(id: string, data: { front: string; back: string; category?: string; tags?: string; note?: string }) {
      if (!await saveLocalOperation('ankiCards', 'update', id, data, db)) throw new Error('卡片不存在')
    },
    async deleteCard(id: string) {
      await saveLocalOperation('ankiCards', 'delete', id, {}, db)
    },
    async reviewCard(id: string, quality: number) {
      await queueAnkiReview(id, quality, db)
    },
  }
}
