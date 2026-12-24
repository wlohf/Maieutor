import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { GuidedTour } from './GuidedTour'
import { useShell } from '../../app/shell/shellStore'

vi.mock('../../services/aiSettingsApi', () => ({
  getAllProviders: vi.fn().mockResolvedValue([]),
}))
vi.mock('../../services/systemApi', () => ({
  seedDemoWorkspace: vi.fn().mockResolvedValue({ already_seeded: false }),
}))
vi.mock('../../services/coachApi', () => ({
  completeProactivityOnboarding: vi.fn().mockResolvedValue({}),
}))

let host: HTMLDivElement
let root: Root
let client: QueryClient

function Location() {
  const loc = useLocation()
  return <output data-pathname>{loc.pathname}</output>
}

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  useShell.setState({
    onboardingOpen: true,
    onboardingMode: 'tour',
    settingsOpen: false,
    settingsSection: 'appearance',
  })
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})

afterEach(() => {
  act(() => root.unmount())
  host.remove()
  client.clear()
  useShell.setState({ onboardingOpen: false, onboardingMode: 'tour', settingsOpen: false })
})

const clickButton = async (label: string) =>
  act(async () => {
    const btn = Array.from(document.querySelectorAll('button')).find(b => b.textContent?.trim().includes(label))
    if (!btn) throw new Error(`Button not found: ${label}`)
    btn.click()
  })

async function renderTour() {
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/today']}>
          <GuidedTour />
          <Location />
        </MemoryRouter>
      </QueryClientProvider>,
    )
  })
}

it('walks through all 6 steps with Next/Prev buttons and lets user jump to AI settings on the final step', async () => {
  const coachApi = await import('../../services/coachApi')
  vi.mocked(coachApi.completeProactivityOnboarding).mockClear()

  await renderTour()

  expect(document.body.textContent).toContain('欢迎使用 · 1 / 6')
  expect(document.body.textContent).toContain('跳过引导')

  await clickButton('下一步')
  expect(document.body.textContent).toContain('每日起点 · 2 / 6')
  expect(document.body.textContent).toContain('「今天」驾驶舱')

  await clickButton('上一步')
  expect(document.body.textContent).toContain('欢迎使用 · 1 / 6')

  // Advance to step 6
  for (let i = 0; i < 5; i += 1) {
    await clickButton('下一步')
  }
  expect(document.body.textContent).toContain('准备起航 · 6 / 6')
  expect(document.body.textContent).toContain('去配置 AI 模型')
  expect(document.body.textContent).toContain('用示例数据体验')

  await clickButton('去配置 AI 模型')
  expect(useShell.getState().onboardingOpen).toBe(false)
  expect(useShell.getState().settingsOpen).toBe(true)
  expect(useShell.getState().settingsSection).toBe('ai')
  expect(coachApi.completeProactivityOnboarding).toHaveBeenCalledTimes(1)
})

it('immediately closes and records onboarding completion when user clicks 跳过引导', async () => {
  const coachApi = await import('../../services/coachApi')
  vi.mocked(coachApi.completeProactivityOnboarding).mockClear()

  await renderTour()
  expect(document.body.textContent).toContain('跳过引导')

  await clickButton('跳过引导')

  expect(useShell.getState().onboardingOpen).toBe(false)
  expect(document.querySelector('[data-tour-step]')).toBeNull()
  expect(coachApi.completeProactivityOnboarding).toHaveBeenCalledTimes(1)
})

it('supports Escape to skip and ArrowRight/ArrowLeft keyboard navigation', async () => {
  await renderTour()
  expect(document.body.textContent).toContain('1 / 6')

  await act(async () => {
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
  })
  expect(document.body.textContent).toContain('2 / 6')

  await act(async () => {
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true }))
  })
  expect(document.body.textContent).toContain('1 / 6')

  await act(async () => {
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
  })
  expect(useShell.getState().onboardingOpen).toBe(false)
})

it('allows seeding demo workspace directly from the final step without API key', async () => {
  const systemApi = await import('../../services/systemApi')
  vi.mocked(systemApi.seedDemoWorkspace).mockClear()

  await renderTour()
  for (let i = 0; i < 5; i += 1) {
    await clickButton('下一步')
  }

  await clickButton('用示例数据体验')
  await act(async () => {
    await new Promise(r => setTimeout(r, 10))
  })
  expect(systemApi.seedDemoWorkspace).toHaveBeenCalledTimes(1)
  expect(useShell.getState().onboardingOpen).toBe(false)
  expect(document.querySelector('[data-pathname]')?.textContent).toBe('/today')
})
