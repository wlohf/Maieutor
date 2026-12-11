import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Toaster, toast } from './toast'
import { TooltipProvider } from './index'

let host: HTMLDivElement
let root: Root

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.useFakeTimers()
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})

afterEach(() => {
  act(() => {
    toast.dismiss()
    vi.advanceTimersByTime(300)
    root.unmount()
  })
  host.remove()
  vi.useRealTimers()
})

describe('toast deduplication', () => {
  it('collapses repeated identical error notifications into a single latest toast', () => {
    act(() => {
      root.render(
        <TooltipProvider>
          <Toaster />
        </TooltipProvider>,
      )
    })

    act(() => {
      toast.error('网关响应异常，请稍后重试 (502)')
      toast.error('网关响应异常，请稍后重试 (502)')
      toast.error('网关响应异常，请稍后重试 (502)')
    })

    const rendered = host.querySelectorAll('[data-tone="danger"]')
    expect(rendered).toHaveLength(1)
    expect(rendered[0].textContent).toContain('网关响应异常，请稍后重试 (502)')
  })

  it('replaces an older duplicate with the latest instance while keeping distinct errors separate', () => {
    act(() => {
      root.render(
        <TooltipProvider>
          <Toaster />
        </TooltipProvider>,
      )
    })

    let firstId = ''
    let secondId = ''
    act(() => {
      firstId = toast.error('服务暂时不可用 (503)')
      toast.error('另一个不同的错误')
    })

    act(() => {
      vi.advanceTimersByTime(1000)
      secondId = toast.error('服务暂时不可用 (503)')
    })

    expect(secondId).not.toBe(firstId)
    const rendered = Array.from(host.querySelectorAll('[data-tone="danger"]'))
    expect(rendered).toHaveLength(2)
    expect(rendered[0].textContent).toContain('另一个不同的错误')
    expect(rendered[1].textContent).toContain('服务暂时不可用 (503)')
  })

  it('removes each dismissed toast on its own timer without truncating another exiting toast', () => {
    const setTimeoutSpy = vi.spyOn(window, 'setTimeout')
    const clearTimeoutSpy = vi.spyOn(window, 'clearTimeout')
    const removalTimers = () =>
      setTimeoutSpy.mock.calls
        .map((call, idx) => ({ delay: call[1], handle: setTimeoutSpy.mock.results[idx]?.value }))
        .filter(entry => entry.delay === 260)

    act(() => {
      root.render(
        <TooltipProvider>
          <Toaster />
        </TooltipProvider>,
      )
    })

    let firstId = ''
    let secondId = ''
    act(() => {
      firstId = toast.info('第一条通知', { duration: 0 })
      secondId = toast.success('第二条通知', { duration: 0 })
    })
    expect(removalTimers()).toHaveLength(0)

    act(() => {
      toast.dismiss(firstId)
    })
    expect(removalTimers()).toHaveLength(1)

    act(() => {
      vi.advanceTimersByTime(150)
      toast.dismiss(secondId)
    })
    const timers = removalTimers()
    expect(timers).toHaveLength(2)
    const secondTimerHandle = timers[1].handle

    act(() => {
      vi.advanceTimersByTime(120)
    })

    // At t=270ms, firstId's timer has fired without clearing or truncating secondId's timer.
    expect(clearTimeoutSpy).not.toHaveBeenCalledWith(secondTimerHandle)

    // Re-opening secondId before t=410ms cancels its pending removal timer.
    act(() => {
      toast.success('第二条重新弹出', { id: secondId, duration: 0 })
    })
    expect(clearTimeoutSpy).toHaveBeenCalledWith(secondTimerHandle)

    act(() => {
      vi.advanceTimersByTime(200)
    })
    const rendered = host.querySelectorAll('[data-tone="success"]')
    expect(rendered).toHaveLength(1)
    expect(rendered[0].textContent).toContain('第二条重新弹出')
    setTimeoutSpy.mockRestore()
    clearTimeoutSpy.mockRestore()
  })

  it('cancels a pending removal timer when a toast with the same id is re-pushed', () => {
    act(() => {
      root.render(
        <TooltipProvider>
          <Toaster />
        </TooltipProvider>,
      )
    })

    act(() => {
      toast.info('旧进度', { id: 'sync-job' })
      toast.dismiss('sync-job')
    })
    act(() => {
      vi.advanceTimersByTime(120)
      toast.success('新进度', { id: 'sync-job' })
    })
    act(() => {
      vi.advanceTimersByTime(200)
    })

    const rendered = host.querySelectorAll('[data-tone="success"]')
    expect(rendered).toHaveLength(1)
    expect(rendered[0].textContent).toContain('新进度')
  })

  it('auto-dismisses standard success toasts within 2.5s without lingering', () => {
    act(() => {
      root.render(
        <TooltipProvider>
          <Toaster />
        </TooltipProvider>,
      )
    })

    act(() => {
      toast.success('已删除')
      toast.success('已确认')
    })
    expect(host.querySelectorAll('[data-tone="success"]')).toHaveLength(2)

    act(() => {
      vi.advanceTimersByTime(2400)
    })
    expect(host.querySelectorAll('[data-tone="success"]')).toHaveLength(2)

    act(() => {
      vi.advanceTimersByTime(400)
    })
    expect(host.querySelectorAll('[data-tone="success"]')).toHaveLength(0)
  })
})
