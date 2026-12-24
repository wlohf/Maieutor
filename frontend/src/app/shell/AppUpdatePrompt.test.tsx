import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { TooltipProvider } from '../../ui'
import type { DesktopUpdateState } from '../../services/desktopUpdater'
import { AppUpdatePrompt } from './AppUpdatePrompt'
import { useUpdateCheck } from './globalBehaviours'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const systemApi = vi.hoisted(() => ({
  checkSystemUpdate: vi.fn(),
  getOnboardingStatus: vi.fn(),
  dismissOnboarding: vi.fn(),
}))

const desktopApi = vi.hoisted(() => ({
  available: true,
  state: { phase: 'idle', currentVersion: '2.5.0' } as DesktopUpdateState,
  listeners: new Set<(state: DesktopUpdateState) => void>(),
  getDesktopUpdateState: vi.fn(),
  checkForDesktopUpdate: vi.fn(),
  downloadDesktopUpdate: vi.fn(),
  quitAndInstallDesktopUpdate: vi.fn(),
  subscribeDesktopUpdateState: vi.fn(),
}))

vi.mock('../../services/systemApi', () => systemApi)
vi.mock('../../services/desktopUpdater', () => ({
  isDesktopUpdaterAvailable: () => desktopApi.available,
  getDesktopUpdateState: (...args: unknown[]) => desktopApi.getDesktopUpdateState(...args),
  checkForDesktopUpdate: (...args: unknown[]) => desktopApi.checkForDesktopUpdate(...args),
  downloadDesktopUpdate: (...args: unknown[]) => desktopApi.downloadDesktopUpdate(...args),
  quitAndInstallDesktopUpdate: (...args: unknown[]) => desktopApi.quitAndInstallDesktopUpdate(...args),
  subscribeDesktopUpdateState: (cb: (state: DesktopUpdateState) => void) => desktopApi.subscribeDesktopUpdateState(cb),
}))

let host: HTMLDivElement | null = null
let root: Root | null = null

function emitDesktopState(next: DesktopUpdateState) {
  desktopApi.state = next
  for (const listener of desktopApi.listeners) {
    listener(next)
  }
}

async function mount(node: React.ReactNode) {
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
  await act(async () => {
    root!.render(<TooltipProvider>{node}</TooltipProvider>)
  })
}

async function settle() {
  await act(async () => {
    await Promise.resolve()
    await Promise.resolve()
  })
}

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  desktopApi.available = true
  desktopApi.state = { phase: 'idle', currentVersion: '2.5.0' }
  desktopApi.listeners.clear()
  systemApi.checkSystemUpdate.mockReset()
  systemApi.checkSystemUpdate.mockResolvedValue({
    has_update: false,
    current_version: '2.5.0',
    latest_version: '2.5.0',
    checked_at: '2026-12-24T08:00:00Z',
  })
  desktopApi.getDesktopUpdateState.mockReset()
  desktopApi.getDesktopUpdateState.mockImplementation(async () => desktopApi.state)
  desktopApi.checkForDesktopUpdate.mockReset()
  desktopApi.checkForDesktopUpdate.mockImplementation(async () => desktopApi.state)
  desktopApi.downloadDesktopUpdate.mockReset()
  desktopApi.downloadDesktopUpdate.mockImplementation(async () => desktopApi.state)
  desktopApi.quitAndInstallDesktopUpdate.mockReset()
  desktopApi.quitAndInstallDesktopUpdate.mockResolvedValue(undefined)
  desktopApi.subscribeDesktopUpdateState.mockReset()
  desktopApi.subscribeDesktopUpdateState.mockImplementation((cb: (state: DesktopUpdateState) => void) => {
    desktopApi.listeners.add(cb)
    return () => {
      desktopApi.listeners.delete(cb)
    }
  })
})

afterEach(async () => {
  if (root) {
    await act(async () => {
      root!.unmount()
    })
  }
  root = null
  host?.remove()
  host = null
})

it('useUpdateCheck runs quietly so background 502 failures do not trigger error toasts', async () => {
  systemApi.checkSystemUpdate.mockRejectedValueOnce(new Error('更新源访问失败 (502)'))
  function Harness() {
    useUpdateCheck(true, 1)
    return null
  }
  await mount(<Harness />)
  await settle()

  expect(systemApi.checkSystemUpdate).toHaveBeenCalledWith({ quiet: true })
  expect(desktopApi.checkForDesktopUpdate).toHaveBeenCalledTimes(1)
})

it('shows bottom-right update card, runs one-click download with progress, and supports restart install', async () => {
  desktopApi.state = {
    phase: 'available',
    currentVersion: '2.5.0',
    version: '2.5.1',
    releaseNotes: '修复 Windows 启动编码崩溃并更新 Maieutor 图标',
  }
  desktopApi.downloadDesktopUpdate.mockImplementation(async () => {
    emitDesktopState({
      phase: 'downloading',
      currentVersion: '2.5.0',
      version: '2.5.1',
      progressPercent: 48,
      bytesPerSecond: 2 * 1024 * 1024,
    })
    return desktopApi.state
  })

  await mount(<AppUpdatePrompt authenticated />)
  await settle()

  expect(host!.textContent).toContain('发现新版本')
  expect(host!.textContent).toContain('v2.5.1')
  expect(host!.textContent).toContain('修复 Windows 启动编码崩溃')

  const updateBtn = Array.from(host!.querySelectorAll('button')).find(b => b.textContent?.includes('一键更新'))
  expect(updateBtn).toBeDefined()

  await act(async () => {
    updateBtn!.click()
  })
  await settle()

  expect(desktopApi.downloadDesktopUpdate).toHaveBeenCalledTimes(1)
  expect(host!.textContent).toContain('下载进度 48%')
  expect(host!.textContent).toContain('2.0 MB/s')

  await act(async () => {
    emitDesktopState({
      phase: 'downloaded',
      currentVersion: '2.5.0',
      version: '2.5.1',
      progressPercent: 100,
    })
  })
  await settle()

  const restartBtn = Array.from(host!.querySelectorAll('button')).find(b => b.textContent?.includes('立即重启安装'))
  expect(restartBtn).toBeDefined()
  await act(async () => {
    restartBtn!.click()
  })
  expect(desktopApi.quitAndInstallDesktopUpdate).toHaveBeenCalledTimes(1)
})

it('dismisses update card for the current session when user clicks 稍后提醒', async () => {
  desktopApi.state = {
    phase: 'available',
    currentVersion: '2.5.0',
    version: '2.5.1',
  }

  await mount(<AppUpdatePrompt authenticated />)
  await settle()

  const laterBtn = Array.from(host!.querySelectorAll('button')).find(b => b.textContent?.includes('稍后提醒'))
  expect(laterBtn).toBeDefined()
  await act(async () => {
    laterBtn!.click()
  })
  await settle()

  expect(host!.textContent).toBe('')
})

it('keeps retry UI visible when user-initiated desktop update fails without system manifest', async () => {
  desktopApi.state = {
    phase: 'available',
    currentVersion: '2.5.0',
    version: '2.5.1',
  }
  desktopApi.downloadDesktopUpdate.mockImplementation(async () => {
    emitDesktopState({
      phase: 'error',
      currentVersion: '2.5.0',
      version: '2.5.1',
      message: '下载中断',
      error: 'network reset',
    })
    return desktopApi.state
  })

  await mount(<AppUpdatePrompt authenticated />)
  await settle()

  const updateBtn = Array.from(host!.querySelectorAll('button')).find(b => b.textContent?.includes('一键更新'))
  await act(async () => {
    updateBtn!.click()
  })
  await settle()

  expect(host!.textContent).toContain('更新未能完成')
  expect(host!.textContent).toContain('v2.5.1')
  expect(host!.textContent).toContain('重试更新')
})
