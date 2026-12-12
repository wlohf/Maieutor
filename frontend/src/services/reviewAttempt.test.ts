import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { setApiSessionUser } from './sessionScope'
import { beginReviewAttempt, pendingReviewAttempt, submitReviewAttempt } from './reviewAttempt'
import { completeReviewTask } from './reviewApi'
import { reviewWrongQuestion } from './wrongQuestionApi'

beforeEach(() => { localStorage.clear(); setApiSessionUser(7) })
afterEach(() => { vi.unstubAllGlobals(); setApiSessionUser(null) })

it('retains the attempt across lost responses and blocks changed scores until reconciled', async () => {
  const fetch = vi.fn().mockRejectedValueOnce(new TypeError('response lost'))
    .mockResolvedValue(new Response(JSON.stringify({ score: 85 }), { headers: { 'Content-Type': 'application/json' } }))
  vi.stubGlobal('fetch', fetch)
  const path = '/api/review/tasks/1/complete'
  await expect(submitReviewAttempt(path, { quality: 5, coach_action_attempt_id: 'coach-original' })).rejects.toThrow()
  const id = pendingReviewAttempt(path)!.id
  beginReviewAttempt(path)
  expect(pendingReviewAttempt(path)!.id).toBe(id)
  await expect(submitReviewAttempt(path, { quality: 1 })).rejects.toThrow('相同评分')
  await submitReviewAttempt(path, { quality: 5 })
  expect(JSON.parse(fetch.mock.calls[1][1].body).attempt_id).toBe(id)
  expect(JSON.parse(fetch.mock.calls[1][1].body).coach_action_attempt_id).toBe('coach-original')
  expect(pendingReviewAttempt(path)!.done).toBe(true)
  beginReviewAttempt(path)
  expect(pendingReviewAttempt(path)).toBeNull()
})

it('never restores another account attempt', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('offline')))
  await expect(submitReviewAttempt('/review', { quality: 5 })).rejects.toThrow()
  setApiSessionUser(8)
  expect(pendingReviewAttempt('/review')).toBeNull()
})

it('retries the displayed opportunity after the queue has moved forward', async () => {
  const fetch = vi.fn().mockRejectedValueOnce(new TypeError('response lost')).mockResolvedValue(Response.json({}))
  vi.stubGlobal('fetch', fetch)
  await expect(completeReviewTask(1, 4, null, 'A', { expected_due_at: '2026-12-01T12:00:00Z' })).rejects.toThrow()
  await completeReviewTask(1, 4, null, 'A', { expected_due_at: '2026-12-08T12:00:00Z' })
  const original = JSON.parse(fetch.mock.calls[0][1].body)
  expect(original.expected_due_at).toBe('2026-12-01T12:00:00Z')
  expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual(original)
})

it('keeps explicit false, null and unknown help distinct across both review APIs', async () => {
  const fetch = vi.fn(async (_path: string, _init: RequestInit) => Response.json({}))
  vi.stubGlobal('fetch', fetch)
  const facts = { used_hint: false, answer_revealed_before_attempt: false }
  await completeReviewTask(1, 4, null, 'A', facts)
  await reviewWrongQuestion(2, 4, 'hard', { user_answer: 'A', ...facts })
  await completeReviewTask(3, 4, null, '', { used_hint: null, answer_revealed_before_attempt: true })
  await completeReviewTask(4, 4)
  const bodies = fetch.mock.calls.map(([, init]) => JSON.parse(String(init.body)))
  for (const body of bodies.slice(0, 2)) expect(body).toMatchObject({ user_answer: 'A', ...facts })
  expect(bodies[2]).toMatchObject({ used_hint: null, answer_revealed_before_attempt: true })
  expect(bodies[3]).not.toHaveProperty('used_hint')
  expect(bodies[3]).not.toHaveProperty('answer_revealed_before_attempt')
})

it('replays a pre-upgrade attempt without retroactively claiming no help or a pre-reveal answer', async () => {
  const fetch = vi.fn().mockRejectedValueOnce(new TypeError('response lost')).mockResolvedValue(Response.json({}))
  vi.stubGlobal('fetch', fetch)
  await expect(completeReviewTask(1, 4, null, 'A')).rejects.toThrow()
  await completeReviewTask(1, 4, null, 'A', { used_hint: false, answer_revealed_before_attempt: false })
  expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual(JSON.parse(fetch.mock.calls[0][1].body))
})
