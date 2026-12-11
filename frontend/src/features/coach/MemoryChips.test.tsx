import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { ApiRequestError } from '../../services/apiClient'
import type { MemoryEvent } from '../../services/chatApi'

const api = vi.hoisted(() => ({
  apiFetch: vi.fn(),
}))

vi.mock('../../services/apiClient', async original => ({
  ...(await original<object>()),
  apiFetch: api.apiFetch,
}))

import { MemoryChips } from './MemoryChips'

let host: HTMLDivElement
let root: Root
let client: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  api.apiFetch.mockReset()
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
})

afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  client.clear()
})

const renderChips = async (events: MemoryEvent[]) => {
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <MemoryChips events={events} />
      </QueryClientProvider>,
    )
  })
}

it('hides auto_remembered events and already confirmed, ignored, inaccurate, or superseded candidates', async () => {
  await renderChips([
    { id: 0, memory_id: 100, action: 'auto_remembered', value: '后台静默记住的记忆', status: 'active', review_status: 'confirmed' },
    { id: 1, memory_id: 101, action: 'needs_confirmation', value: '已确认记忆', status: 'active', review_status: 'confirmed' },
    { id: 2, memory_id: 102, action: 'needs_confirmation', value: '被替换记忆', status: 'superseded', review_status: 'superseded' },
    { id: 3, memory_id: 103, action: 'needs_confirmation', value: '不准确记忆', status: 'ignored', review_status: 'inaccurate' },
    { id: 4, memory_id: 104, action: 'needs_confirmation', value: '真正待确认记忆', status: 'staged', review_status: 'staged' },
  ])

  expect(host.textContent).not.toContain('后台静默记住的记忆')
  expect(host.textContent).not.toContain('已确认记忆')
  expect(host.textContent).not.toContain('被替换记忆')
  expect(host.textContent).not.toContain('不准确记忆')
  expect(host.textContent).toContain('真正待确认记忆')
})

it('confirms staged candidate and auto-dismisses stale chip on 404', async () => {
  api.apiFetch.mockResolvedValueOnce({ id: 201, review_status: 'confirmed' })
  await renderChips([
    { id: 10, memory_id: 201, action: 'needs_confirmation', value: '倾向通过思维导图梳理', status: 'staged', review_status: 'staged' },
    { id: 11, memory_id: 202, action: 'needs_confirmation', value: '已在别处处理过的记忆', status: 'staged', review_status: 'staged' },
  ])

  const buttons = [...host.querySelectorAll<HTMLButtonElement>('button')]
  await act(async () => {
    buttons[0].click()
    await Promise.resolve()
    await Promise.resolve()
  })
  expect(api.apiFetch).toHaveBeenCalledWith('/api/agent/memory/candidates/201/confirm', {
    method: 'POST',
    body: JSON.stringify({ lock: false }),
  })
  expect(host.textContent).not.toContain('倾向通过思维导图梳理')
  expect(host.textContent).toContain('已在别处处理过的记忆')

  // Simulate 404 when memory was modified elsewhere
  api.apiFetch.mockRejectedValueOnce(new ApiRequestError('待确认记忆不存在或状态已变化', { status: 404 }))
  const remainingConfirm = [...host.querySelectorAll<HTMLButtonElement>('button')]
    .find(b => b.textContent?.includes('确认'))!
  await act(async () => {
    remainingConfirm.click()
    await Promise.resolve()
    await Promise.resolve()
  })
  expect(host.textContent).not.toContain('已在别处处理过的记忆')
})
