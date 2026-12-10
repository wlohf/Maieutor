import { createCrudAdapter, pick } from './createCrudAdapter'
import { fetchAllPages } from '../../services/pagedCollection'
import type { ServerEntity } from '../syncProtocol'
import { utcTimestamp } from '../syncProtocol'

const editable = ['content', 'question_type', 'answer', 'explanation', 'difficulty', 'chapter_id', 'knowledge_point', 'error_type', 'tags', 'tags_source', 'ai_classified_at', 'mastery_status']
export const wrongQuestionsSyncAdapter = createCrudAdapter({
  module: 'wrongQuestions', collection: '/api/wrong-questions',
  createBody: payload => pick(payload, ['content', 'question_type', 'answer', 'explanation', 'difficulty', 'chapter_id', 'knowledge_point', 'error_type', 'tags', 'user_answer']),
  updateBody: payload => pick(payload, ['mastery_status', 'next_review_at', 'increment_review_count', 'recall_difficulty', 'knowledge_point', 'error_type', 'tags']),
  list: fetch => fetchAllPages<ServerEntity>('/api/wrong-questions', fetch),
  mapServer: server => ({
    ...pick(server, [
      ...editable,
      'chapter_title',
      'wrong_count',
      'review_count',
      'source_conversation_id',
      'evidence_message_ids',
      'retracted_at',
    ]),
    next_review_at: utcTimestamp(server.next_review_at), last_wrong_at: utcTimestamp(server.last_wrong_at),
    created_at: utcTimestamp(server.created_at),
  }),
})
