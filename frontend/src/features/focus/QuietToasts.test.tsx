import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { toast, TooltipProvider } from '../../ui'
import { usePomodoroStore } from '../../stores/pomodoroStore'
import { useAuthStore } from '../../stores/authStore'
import { PomodoroTicker } from './PomodoroTicker'
import { FocusPage } from './FocusPage'
import { StudyBar } from '../materials/StudyBar'

const feedbackMocks = vi.hoisted(() => ({
  prepareFocusSound: vi.fn(),
  signalFocusCompletion: vi.fn().mockResolvedValue(undefined),
}))

const studySessionApi = vi.hoisted(() => ({
  startStudySession: vi.fn(),
  getCurrentStudySession: vi.fn(),
  heartbeatStudySession: vi.fn(),
  completeStudySession: vi.fn(),
}))

vi.mock('./focusFeedback', () => feedbackMocks)
vi.mock('../../services/studySessionApi', () => studySessionApi)
vi.mock('../../services/goalApi', () => ({
  getGoalTask: async (id: number) => ({ id, title: '章节任务', status: 'pending', task_type: 'learn' }),
  listDailyTasks: async () => [],
}))
vi.mock('../../services/motivationApi', () => ({ getCurrentQuote: async () => null }))
vi.mock('../../sync/adoptServerTask', () => ({ adoptServerTask: vi.fn().mockResolvedValue(true) }))
vi.mock('../../sync/SyncEngine', () => ({ syncEngine: { syncAll: vi.fn() } }))
vi.mock('../learning/ChapterQuizDialog', () => ({ ChapterQuizDialog: () => null }))
vi.mock('../learning/EvalDialog', () => ({ EvalDialog: () => null }))

let root: Root
let host: HTMLDivElement
let client: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.clearAllMocks()
  localStorage.clear()
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  useAuthStore.setState({ user: { id: 9, username: 'tester' } as never })
  usePomodoroStore.setState({
    isRunning: false,
    isPaused: false,
    timerMode: 'focus',
    currentTask: '',
    duration: 25,
    remainingTime: 1500,
    pendingCompletion: null,
    needsOvertimeConfirm: false,
    records: [],
    lastSyncError: null,
    loadBackgroundImagePreference: vi.fn(async () => {}),
  })
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})

afterEach(async () => {
  await act(async () => { root.unmount() })
  client.clear()
  host.remove()
  vi.restoreAllMocks()
})

describe('Quiet bottom-left toast discipline', () => {
  it('PomodoroTicker signals completion sound/desktop feedback without showing a bottom-left toast', async () => {
    const successSpy = vi.spyOn(toast, 'success')
    const infoSpy = vi.spyOn(toast, 'info')
    usePomodoroStore.setState({
      pendingCompletion: {
        id: 'done-1',
        taskName: '离散数学',
        duration: 25,
        completed: true,
        completedAt: '2026-11-12T10:00:00Z',
        date: '2026-11-12',
      },
      soundEnabled: true,
    })

    await act(async () => {
      root.render(
        <MemoryRouter initialEntries={['/today']}>
          <PomodoroTicker />
        </MemoryRouter>,
      )
    })
    await act(async () => { await Promise.resolve() })

    expect(feedbackMocks.signalFocusCompletion).toHaveBeenCalledTimes(1)
    expect(successSpy).not.toHaveBeenCalled()
    expect(infoSpy).not.toHaveBeenCalled()
  })

  it('FocusPage ends break silently without routine bottom-left toast', async () => {
    const successSpy = vi.spyOn(toast, 'success')
    const infoSpy = vi.spyOn(toast, 'info')
    usePomodoroStore.setState({
      isRunning: true,
      isPaused: false,
      timerMode: 'break',
      currentTask: '休息',
      duration: 5,
      remainingTime: 240,
    })

    await act(async () => {
      root.render(
        <MemoryRouter initialEntries={['/pomodoro']}>
          <QueryClientProvider client={client}>
            <TooltipProvider>
              <FocusPage />
            </TooltipProvider>
          </QueryClientProvider>
        </MemoryRouter>,
      )
    })

    const endBreakBtn = Array.from(host.querySelectorAll('button')).find(b => b.textContent?.includes('结束休息'))!
    await act(async () => { endBreakBtn.click() })

    expect(successSpy).not.toHaveBeenCalled()
    expect(infoSpy).not.toHaveBeenCalled()
  })

  it('StudyBar switches tasks and pauses silently without routine bottom-left info toasts', async () => {
    const infoSpy = vi.spyOn(toast, 'info')
    const nowIso = new Date().toISOString()
    studySessionApi.startStudySession.mockResolvedValue({
      session: { id: 12, task_id: 5, chapter_id: 2, started_at: nowIso },
      ended_session: { id: 11, task_title: '上一节任务' },
      task: { id: 5, title: '新任务', chapter_id: 2, chapter_title: '第 2 章' },
    })
    studySessionApi.getCurrentStudySession.mockResolvedValue({
      session: { id: 12, task_id: 5, chapter_id: 2, started_at: nowIso },
      task: { id: 5, title: '新任务', chapter_id: 2, chapter_title: '第 2 章' },
    })
    studySessionApi.completeStudySession.mockResolvedValue({
      ok: true,
      recap: { minutes: 14, chat_turns: 2 },
    })

    await act(async () => {
      root.render(
        <MemoryRouter>
          <QueryClientProvider client={client}>
            <TooltipProvider>
              <StudyBar taskId={5} materialId={3} chapterId={2} />
            </TooltipProvider>
          </QueryClientProvider>
        </MemoryRouter>,
      )
    })
    await act(async () => { await new Promise(r => setTimeout(r, 25)) })

    const pauseBtn = Array.from(host.querySelectorAll('button')).find(b => b.textContent?.includes('先放一放'))!
    await act(async () => { pauseBtn.click() })
    await act(async () => { await new Promise(r => setTimeout(r, 25)) })

    expect(studySessionApi.completeStudySession).toHaveBeenCalledWith(12, { reason: 'paused' })
    expect(infoSpy).not.toHaveBeenCalled()
  })
})
