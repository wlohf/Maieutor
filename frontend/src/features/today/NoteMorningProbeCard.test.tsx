import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { TooltipProvider } from '@radix-ui/react-tooltip'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useAuthStore } from '../../stores/authStore'

const noteMocks = vi.hoisted(() => ({
  listNoteDiagnosisProbes: vi.fn(),
  dismissNoteDiagnosisProbe: vi.fn(),
  resolveNoteDiagnosisProbe: vi.fn(),
}))

vi.mock('../../services/noteApi', async original => ({
  ...(await original<object>()),
  listNoteDiagnosisProbes: noteMocks.listNoteDiagnosisProbes,
  dismissNoteDiagnosisProbe: noteMocks.dismissNoteDiagnosisProbe,
  resolveNoteDiagnosisProbe: noteMocks.resolveNoteDiagnosisProbe,
}))

import { NoteMorningProbeCard } from './NoteMorningProbeCard'

let host: HTMLDivElement
let root: Root

async function renderCard() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  await act(async () => {
    root.render(
      <QueryClientProvider client={qc}>
        <TooltipProvider>
          <MemoryRouter>
            <NoteMorningProbeCard />
          </MemoryRouter>
        </TooltipProvider>
      </QueryClientProvider>,
    )
  })
  await act(async () => {
    await new Promise(r => setTimeout(r, 40))
  })
}

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  useAuthStore.setState({
    user: { id: 1, username: 'demo', email: 'demo@example.com' } as never,
    isAuthenticated: true,
  })
  noteMocks.listNoteDiagnosisProbes.mockReset()
  noteMocks.dismissNoteDiagnosisProbe.mockReset().mockResolvedValue(true)
  noteMocks.resolveNoteDiagnosisProbe.mockReset().mockResolvedValue(true)
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
})

afterEach(() => {
  act(() => root.unmount())
  host.remove()
})

describe('NoteMorningProbeCard', () => {
  it('stays completely hidden when there are no active note diagnosis probes', async () => {
    noteMocks.listNoteDiagnosisProbes.mockResolvedValue([])
    await renderCard()
    expect(host.textContent).toBe('')
  })

  it('renders Socratic counterexample probe and allows dismissing quietly', async () => {
    noteMocks.listNoteDiagnosisProbes.mockResolvedValue([
      {
        id: 42,
        note_id: 9,
        note_title: 'KV Cache 复盘',
        issue_type: 'missing_boundary',
        status: 'probe_ready',
        note_excerpt: '持久追加永远比替换更省。',
        material_id: 10,
        material_title: '上下文工程第2章',
        material_evidence: '仅当 αSN/2 < (1-α)R 时追加更省。',
        socratic_probe: '如果缓存命中率 α 接近 0，持久追加还会比就地替换更省吗？',
        created_at: '2026-12-10T15:00:00Z',
      },
    ])

    await renderCard()

    expect(host.textContent).toContain('来自昨日笔记的思考')
    expect(host.textContent).toContain('如果缓存命中率 α 接近 0')

    const dismissBtn = Array.from(host.querySelectorAll('button')).find(b => b.textContent?.includes('先略过'))
    expect(dismissBtn).toBeTruthy()
    await act(async () => {
      dismissBtn!.click()
      await new Promise(r => setTimeout(r, 30))
    })

    expect(noteMocks.dismissNoteDiagnosisProbe).toHaveBeenCalledWith(42)
    expect(host.textContent).toBe('')
  })
})
