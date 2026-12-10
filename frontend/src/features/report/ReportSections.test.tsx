import { act, type ReactNode } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { UnderstandingSection, EpisodeRecall } from './UnderstandingSection'
import { ProfileSection } from './ProfileSection'
import { TooltipProvider } from '../../ui'
import { setApiSessionUser } from '../../services/sessionScope'
import type { UserProfile } from '../../services/profileApi'
import type { Overview } from '../../services/understandingApi'

let root: Root
let host: HTMLDivElement
let client: QueryClient
const hypothesis = { id: 'h1', version: 3, status: 'contested', review_status: 'unreviewed', statement: '近期画图可能对矩阵乘法有帮助',
  details: { context: '矩阵乘法', support: [{ id: 'e1', version: 'v1', quote: '先画图' }], unknowns: ['其他任务未知'], next_signal: '观察后续独立做题' },
  assessment: { support_groups: 1, counter_groups: 1, unknown_groups: 2 } }
const overview: Overview = { preferences: { analysis_enabled: true, graph_enabled: false, consume_enabled: false },
  capabilities: { graphiti_episodes: false }, evidence_count: 4, hypotheses: [hypothesis], jobs: [] }
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } })
async function settle() { await act(async () => { await new Promise(r => setTimeout(r, 10)) }) }
async function render(node: ReactNode) {
  await act(async () => root.render(<QueryClientProvider client={client}><MemoryRouter><TooltipProvider>{node}</TooltipProvider></MemoryRouter></QueryClientProvider>))
  await settle()
}
async function click(label: string) {
  const button = [...host.querySelectorAll('button')].find(b => b.textContent?.trim() === label)
  expect(button, label).toBeTruthy()
  await act(async () => button!.click()); await settle()
}
beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  setApiSessionUser(1)
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  host = document.createElement('div'); document.body.append(host); root = createRoot(host)
})
afterEach(() => { act(() => root.unmount()); host.remove(); client.clear(); vi.unstubAllGlobals(); setApiSessionUser(null) })
it('shows record evidence, unknown duration, timezone and exclusions instead of trait scores', async () => {
  const profile = { data_insufficient: true, optimal_hours: '20:00-21:00', focus_score: 99, consistency_score: 99,
    evidence_summary: { time_zone: 'Asia/Shanghai', metrics: { finished_count: 4, completed_count: 3, completion_rate: 0.75,
      actual_minutes: null, actual_duration_count: 0, unknown_actual_duration_count: 4 },
      coverage: { observed_days: 2, excluded_record_count: 3, unlinked_task_count: 1, truncated: true }, limitations: ['descriptive_observations_not_traits', 'limited_task_context_coverage'] } } as unknown as UserProfile
  await render(<ProfileSection profile={profile} loading={false} />)
  expect(host.textContent).toContain('75%')
  expect(host.textContent).toContain('近期实际时长未知')
  expect(host.textContent).toContain('Asia/Shanghai')
  expect(host.textContent).toContain('实际时长缺失 4 条')
  expect(host.textContent).not.toContain('记录最多的时段不代表效率最高')
  expect(host.textContent).toContain('不把这些观察当作固定特质')
  expect(host.textContent).not.toContain('任务情境覆盖较少')
  expect(host.textContent).not.toContain('descriptive_observations_not_traits')
  expect(host.textContent).not.toContain('limited_task_context_coverage')
  expect(host.textContent).not.toContain('99')
  expect(host.textContent).not.toContain('高效窗口')
})
it('opens evidence and submits a correction with the current hypothesis version', async () => {
  const fetch = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    if (String(url).endsWith('/evidence/e1')) return json({ id: 'e1', version: 'v1', source: 'reflection', kind: 'reflection', text: '这次先画图，再做题' })
    return json(init?.method === 'POST' ? { ok: true } : overview)
  })
  vi.stubGlobal('fetch', fetch)
  await render(<UnderstandingSection />)
  expect(host.querySelector('[aria-label="Graphiti 经历增强"]')).toBeNull()
  expect(fetch).toHaveBeenCalledTimes(1)
  await click('查看依据：先画图')
  expect(host.textContent).toContain('这次先画图，再做题')
  const input = host.querySelector('[aria-label="纠正 h1"]') as HTMLInputElement
  act(() => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, '只对这次作业有效')
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
  await click('提交纠正')
  const call = fetch.mock.calls.find(([url]) => String(url).endsWith('/h1/review'))!
  expect(JSON.parse(String(call[1]?.body))).toEqual({ version: 3, action: 'correct', correction: '只对这次作业有效' })
})
it('shows model usage without a price estimate and describes PostgreSQL-native records', async () => {
  const usage = { model_calls: 2, usage_missing_calls: 0, reported_tokens: 1200, actual_tokens: 1200, reserved_tokens: 0, configured_cost_usd: 0.0042 }
  vi.stubGlobal('fetch', vi.fn(async () => json({ ...overview, daily_usage: { ...usage, date_utc: '2026-10-07', call_limit: 40 },
    jobs: [{ id: 'j1', status: 'succeeded', task: 'analyze', usage, calls: [] }] })))
  await render(<UnderstandingSection />)
  expect(host.textContent).toContain('模型调用 2 次；1200 Token')
  expect(host.textContent).not.toContain('$')
  expect(host.textContent).not.toContain('估算')
  expect(host.textContent).toContain('PostgreSQL 规范记录计算')
})
it('retrieves episodes and exposes original evidence in the new panel', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: RequestInfo | URL) => String(url).includes('/memory?') ? json({ backend: 'sql', reason: 'graphiti_unavailable',
    experiences: [{ id: 'e1', version: 'v1', source: 'reflection', kind: 'reflection', text: '上次卡在证明中' }], timeline: [{ id: 'e1' }], connections: [] }) : json(overview)))
  await render(<UnderstandingSection />)
  await click('回看经历')
  expect(host.textContent).toContain('图服务暂不可用，已回退到原始记录')
  expect(host.textContent).toContain('上次卡在证明中')
  expect(host.textContent).toContain('查看原始依据')
})
it('uses the server timeline rather than retrieval rank, dropping missing sources', async () => {
  await render(<EpisodeRecall onEvidence={() => {}} result={{ backend: 'graphiti_episode', reason: '', graph_scope_truncated: true,
    experiences: [{ id: 'later', version: 'v2', source: 'reflection', kind: 'reflection', text: '后来的记录' }, { id: 'early', version: 'v1', source: 'reflection', kind: 'reflection', text: '最早的记录' }],
    timeline: [{ id: 'early' }, { id: 'missing' }, { id: 'later' }], connections: [] }} />)
  expect([...host.querySelectorAll('ol li')].map(li => li.textContent)).toEqual([expect.stringContaining('最早的记录'), expect.stringContaining('后来的记录')])
  expect(host.textContent).toContain('并非全部历史')
})
