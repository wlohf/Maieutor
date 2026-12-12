import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { StudySession } from '../cards/StudySession'
import { reviewAnkiCard } from '../../services/ankiApi'
import { nextReviewLabel, reviewCounts } from './reviewFeedback'

vi.mock('../../services/ankiApi', () => ({ beginAnkiReview: vi.fn(), reviewAnkiCard: vi.fn() }))
vi.mock('../../ui', () => ({
  Badge: ({children}: any) => <span>{children}</span>,
  Button: ({children, ...props}: any) => <button {...props}>{children}</button>,
  IconButton: ({children, label, ...props}: any) => <button aria-label={label} {...props}>{children}</button>,
  Kbd: ({children}: any) => <span>{children}</span>,
  ProgressBar: () => null,
  toast: {error: vi.fn()},
}))

let root: Root
let host: HTMLDivElement
beforeEach(() => { Object.assign(globalThis, {IS_REACT_ACT_ENVIRONMENT: true}); host = document.createElement('div'); document.body.append(host); root = createRoot(host) })
afterEach(() => { act(() => root.unmount()); host.remove(); vi.useRealTimers(); vi.clearAllMocks() })
const key = (value: string) => window.dispatchEvent(new KeyboardEvent('keydown', {key: value, bubbles: true}))

describe('F4 review feedback', () => {
  it('counts hard as remembered and keeps effort separate', () => {
    expect(reviewCounts([1, 3, 4, 5])).toEqual({remembered: 3, effort: 1, missed: 1})
  })

  it('automatically advances after saving and retains announced due feedback without resubmitting', async () => {
    let save!: (value: any) => void
    const due = '2027-01-01T12:00:00Z'
    vi.mocked(reviewAnkiCard).mockImplementationOnce(() => new Promise(resolve => { save = resolve }))
    vi.mocked(reviewAnkiCard).mockResolvedValue({id: 2, due_at: due} as any)
    await act(async () => { root.render(<StudySession queue={[
      {id: 1, front: 'Question', back: 'Answer', source: 'manual', due_at: '2026-12-01T12:00:00Z'} as any,
      {id: 2, front: 'Next question', back: 'Next answer', source: 'manual'} as any,
    ]} onExit={() => {}} />) })
    const status = host.querySelector('[role="status"]')
    expect(status?.textContent).toBe('')
    await act(async () => { key(' ') })
    await act(async () => { key('2'); key('3') })
    expect(reviewAnkiCard).toHaveBeenCalledTimes(1)
    expect(status?.textContent).toBe('')
    expect(host.textContent).not.toContain('这一轮做完了')
    await act(async () => { save({id: 1, due_at: due}) })
    expect(host.querySelector('[role="status"]')).toBe(status)
    expect(status?.textContent).toContain(`已保存 · Question · 下次：${nextReviewLabel(due)}`)
    expect(host.querySelector('article')?.textContent).toContain('Next question')
    expect(host.querySelector('article')?.textContent).not.toContain('Next answer')
    expect(host.querySelector('[aria-label="这张卡记得多少"]')).toBeNull()
    // A trailing grade key cannot grade the next card until it has been revealed.
    await act(async () => { key('3') })
    expect(reviewAnkiCard).toHaveBeenCalledTimes(1)
    await act(async () => { key(' ') })
    await act(async () => { key('3') })
    expect(host.textContent).toContain('这一轮做完了')
    expect(host.querySelector('[role="status"]')).toBe(status)
    expect(status?.textContent).toContain(`已保存 · Next question · 下次：${nextReviewLabel(due)}`)
    expect(host.querySelector('[data-feedback="result"]')?.textContent).toContain('自评：2 项中想起了 2 项')
    expect(host.textContent).not.toMatch(/答对了|明天再来/)
    await act(async () => { key('3'); key('1') })
    expect(vi.mocked(reviewAnkiCard).mock.calls).toEqual([[1, 3, '2026-12-01T12:00:00Z'], [2, 4, undefined]])
  })
})
