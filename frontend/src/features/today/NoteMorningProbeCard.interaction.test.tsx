import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { TooltipProvider } from '@radix-ui/react-tooltip'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { useAuthStore } from '../../stores/authStore'
import { apiFetch } from '../../services/apiClient'
import { NoteMorningProbeCard } from './NoteMorningProbeCard'

vi.mock('../../services/apiClient', async original => ({ ...(await original<object>()), apiFetch: vi.fn() }))

const probe = {
  id: 44, note_id: 2, note_title: '最短路', status: 'probe_ready',
  socratic_probe: '如果有负权边，第一次取出节点就一定得到了最短距离吗？',
  note_excerpt: '私人笔记内容', material_evidence: '资料答案原文',
}
let host: HTMLDivElement
let root: Root
let search: URLSearchParams

function Screen() {
  search = new URLSearchParams(useLocation().search)
  return <NoteMorningProbeCard probe={probe} />
}

beforeEach(async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  useAuthStore.setState({ user: { id: 1 } as never, isAuthenticated: true })
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
  vi.mocked(apiFetch).mockReset()
  await act(async () => root.render(
    <QueryClientProvider client={new QueryClient()}>
      <TooltipProvider><MemoryRouter><Screen /></MemoryRouter></TooltipProvider>
    </QueryClientProvider>,
  ))
})

afterEach(() => {
  act(() => root.unmount())
  host.remove()
})

it('uses only the selected candidate and opens an unanswered coach probe', async () => {
  expect(apiFetch).not.toHaveBeenCalled()
  vi.mocked(apiFetch).mockResolvedValue({ item: { ...probe, status: 'surfaced' } })
  const button = [...host.querySelectorAll('button')].find(el => el.textContent?.includes('和教练聊聊'))!
  await act(async () => button.click())
  expect(apiFetch).toHaveBeenCalledTimes(1)
  expect(apiFetch).toHaveBeenCalledWith('/api/notes/diagnosis-probes/44/surface', { method: 'POST' })
  expect(search.get('probe_hook_id')).toBe('chk:note_diag:44')
  expect(search.get('probe')).toBe(probe.socratic_probe)
  expect(search.has('ask')).toBe(false)
  expect(decodeURIComponent(search.toString())).not.toMatch(/私人笔记内容|资料答案原文/)
  expect(host.textContent).toBe('')
})

it('keeps the control available after a failed dismissal', async () => {
  vi.mocked(apiFetch).mockRejectedValue(new Error('offline'))
  const button = [...host.querySelectorAll('button')].find(el => el.textContent?.includes('先略过'))!
  await act(async () => button.click())
  expect(host.textContent).toContain(probe.socratic_probe)
  expect(button.disabled).toBe(false)
  expect(search.has('probe')).toBe(false)
})
