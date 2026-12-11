import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { usePlanDoc, type PlanDocTarget, type ServerPlanDoc } from './usePlanDoc'
import {
  readPlanDraft,
  readScopedPlanDraft,
  writePlanDraft,
  writeScopedPlanDraft,
  type PeriodOverviewResponse,
  type PlanItem,
} from '../../services/planApi'
import { setApiSessionUser } from '../../services/sessionScope'

let root: Root
let host: HTMLDivElement
let client: QueryClient
let doc: ReturnType<typeof usePlanDoc>

const day = '2026-09-29'
const rangeKey = ['plans', 'test'] as const

function Harness({
  target = { scope: 'day', key: day },
  plan = { content: '原文', version: 3 },
}: {
  target?: PlanDocTarget
  plan?: ServerPlanDoc
}) {
  doc = usePlanDoc(target, plan, true, rangeKey)
  return <p>{doc.content}</p>
}

function render(
  target: PlanDocTarget = { scope: 'day', key: day },
  plan: ServerPlanDoc = { content: '原文', version: 3 },
) {
  act(() => {
    root.render(
      <QueryClientProvider client={client}>
        <Harness target={target} plan={plan} />
      </QueryClientProvider>,
    )
  })
}

const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } })

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  localStorage.clear()
  setApiSessionUser(11)
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
})

afterEach(() => {
  setApiSessionUser(null)
  act(() => root.unmount())
  host.remove()
  client.clear()
  vi.unstubAllGlobals()
})

it('restores a day draft with its base version and keeps the acknowledged version in cache', async () => {
  writePlanDraft(day, { content: '未保存草稿', version: 3 })
  const fetch = vi.fn(async (_url: RequestInfo | URL, _init?: RequestInit) =>
    json({ date: day, content: '未保存草稿', version: 4 }),
  )
  vi.stubGlobal('fetch', fetch)
  render()
  expect(doc.content).toBe('未保存草稿')
  expect(doc.restored).toBe(true)
  await act(async () => {
    expect(await doc.flush()).toBe(true)
  })
  expect(JSON.parse(String(fetch.mock.calls[0][1]!.body))).toMatchObject({
    content: '未保存草稿',
    expected_version: 3,
  })
  expect(client.getQueryData<PlanItem[]>(rangeKey)?.[0].version).toBe(4)
  expect(readPlanDraft(day)).toBeNull()
})

it('saves week and month plans to PUT /api/plans/periods/{type}/{key} and patches overview cache immediately', async () => {
  const overview: PeriodOverviewResponse = {
    month: '2026-12',
    month_plan: {
      period_type: 'month',
      period_key: '2026-12',
      label: '2026年12月',
      start_date: '2026-12-01',
      end_date: '2026-12-31',
      content: '',
      preview: '',
      checklist_total: 0,
      checklist_done: 0,
      version: 0,
    },
    recent_months: [],
    weeks: [
      {
        period_type: 'week',
        period_key: '2026-W50',
        week_number: 50,
        label: '2026年第50周 (12/07-12/13)',
        start_date: '2026-12-07',
        end_date: '2026-12-13',
        is_current_week: true,
        content: '',
        preview: '',
        checklist_total: 0,
        checklist_done: 0,
        version: 1,
      },
    ],
    days: [],
  }
  client.setQueryData(['plans', 'overview', '2026-12'], overview)

  const fetch = vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
    const body = JSON.parse(String(init?.body))
    return json({
      period_type: 'week',
      period_key: '2026-W50',
      label: '2026年第50周 (12/07-12/13)',
      start_date: '2026-12-07',
      end_date: '2026-12-13',
      content: body.content,
      version: 2,
    })
  })
  vi.stubGlobal('fetch', fetch)

  render({ scope: 'week', key: '2026-W50' }, { content: '', version: 1 })
  act(() => doc.setContent('- [x] 完成接口联调\n- [ ] 补充测试', 'ai_apply'))
  expect(readScopedPlanDraft('week', '2026-W50')?.content).toContain('完成接口联调')

  await act(async () => {
    expect(await doc.flush()).toBe(true)
  })
  expect(String(fetch.mock.calls[0][0])).toBe('/api/plans/periods/week/2026-W50')
  expect(fetch.mock.calls[0][1]?.method).toBe('PUT')
  expect(JSON.parse(String(fetch.mock.calls[0][1]?.body))).toMatchObject({
    content: '- [x] 完成接口联调\n- [ ] 补充测试',
    expected_version: 1,
    source: 'ai_apply',
  })

  const patched = client.getQueryData<PeriodOverviewResponse>(['plans', 'overview', '2026-12'])
  expect(patched?.weeks[0].version).toBe(2)
  expect(patched?.weeks[0].checklist_total).toBe(2)
  expect(patched?.weeks[0].checklist_done).toBe(1)
  expect(patched?.weeks[0].preview).toBe('完成接口联调')
  expect(readScopedPlanDraft('week', '2026-W50')).toBeNull()
})

it('uses inline 409 detail.current on period plans and merges cleanly via keepBoth', async () => {
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(
      json(
        {
          detail: {
            message: '计划已变化',
            version: 6,
            current: {
              period_type: 'month',
              period_key: '2026-12',
              label: '2026年12月',
              start_date: '2026-12-01',
              end_date: '2026-12-31',
              content: '- [x] 服务器本月主线',
              version: 6,
            },
          },
        },
        409,
      ),
    )
    .mockImplementation(async (_url, init) => {
      const body = JSON.parse(String(init?.body))
      return json({
        period_type: 'month',
        period_key: '2026-12',
        label: '2026年12月',
        start_date: '2026-12-01',
        end_date: '2026-12-31',
        content: body.content,
        version: 7,
      })
    })
  vi.stubGlobal('fetch', fetch)

  render({ scope: 'month', key: '2026-12' }, { content: '旧版本', version: 2 })
  act(() => doc.setContent('- [ ] 本地月计划草稿'))
  await act(async () => {
    expect(await doc.flush()).toBe(false)
  })
  expect(doc.state).toBe('conflict')
  expect(doc.conflict).toEqual({ content: '- [x] 服务器本月主线', version: 6 })
  // Did NOT need an extra GET because detail.current was returned inline
  expect(fetch).toHaveBeenCalledTimes(1)

  act(() => doc.keepBoth())
  expect(doc.content).toContain('- [x] 服务器本月主线')
  expect(doc.content).toContain('- [ ] 本地月计划草稿')

  await act(async () => {
    expect(await doc.flush()).toBe(true)
  })
  expect(JSON.parse(String(fetch.mock.calls[1][1]?.body)).expected_version).toBe(6)
  expect(doc.state).toBe('saved')
})

it('keeps the draft on day 409, reads the server copy and merges without stale task associations', async () => {
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(json({ detail: '计划已更新' }, 409))
    .mockResolvedValueOnce(json({ date: day, content: '- [x] 服务器 <!-- task:2:v9 -->', version: 9 }))
    .mockImplementation(async (_url, init) =>
      json({ date: day, content: JSON.parse(String(init?.body)).content, version: 10 }),
    )
  vi.stubGlobal('fetch', fetch)
  render()
  act(() => doc.setContent('- [ ] 本机 <!-- task:2:v3 -->'))
  await act(async () => {
    expect(await doc.flush()).toBe(false)
  })
  expect(doc.state).toBe('conflict')
  expect(readPlanDraft(day)?.content).toContain('本机')
  await act(async () => {
    expect(await doc.flush()).toBe(false)
  })
  expect(fetch).toHaveBeenCalledTimes(2)
  act(() => doc.keepBoth())
  expect(doc.content).toContain('服务器 <!-- task:2:v9 -->')
  expect(doc.content).toContain('本机')
  expect(doc.content).not.toContain('task:2:v3')
  await act(async () => {
    await doc.flush()
  })
  expect(JSON.parse(String(fetch.mock.calls[2][1]?.body)).expected_version).toBe(9)
})

it('serializes saves and preserves edits typed while the first request is pending', async () => {
  let resolve!: (r: Response) => void
  const fetch = vi
    .fn()
    .mockImplementationOnce(() => new Promise(r => { resolve = r }))
    .mockImplementation(async (_url, init) =>
      json({ date: day, content: JSON.parse(String(init?.body)).content, version: 5 }),
    )
  vi.stubGlobal('fetch', fetch)
  render()
  act(() => doc.setContent('第一版'))
  let flight!: Promise<boolean>
  act(() => {
    flight = doc.flush()
    void doc.flush()
  })
  expect(fetch).toHaveBeenCalledTimes(1)
  act(() => doc.setContent('继续输入后的第二版'))
  expect(readPlanDraft(day)?.content).toBe('继续输入后的第二版')
  await act(async () => {
    resolve(json({ date: day, content: '第一版', version: 4 }))
    await flight
  })
  expect(fetch).toHaveBeenCalledTimes(2)
  expect(JSON.parse(String(fetch.mock.calls[1][1]?.body))).toMatchObject({
    expected_version: 4,
    content: '继续输入后的第二版',
  })
  expect(doc.content).toBe('继续输入后的第二版')
  expect(doc.state).toBe('saved')
})

it('does not overwrite another target when an earlier save finishes', async () => {
  let resolve!: (r: Response) => void
  vi.stubGlobal('fetch', vi.fn(() => new Promise(r => { resolve = r })))
  render()
  act(() => doc.setContent('旧日期的修改'))
  let flight!: Promise<boolean>
  act(() => {
    flight = doc.flush()
  })
  render({ scope: 'week', key: '2026-W40' }, { content: '新周计划内容', version: 1 })
  await act(async () => {
    resolve(json({ date: day, content: '旧日期的修改', version: 4 }))
    await flight
  })
  expect(doc.content).toBe('新周计划内容')
  expect(doc.state).toBe('saved')
})

it('keeps failed saves durable and isolates scoped drafts across accounts', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => json({ detail: '离线' }, 503)))
  render()
  act(() => doc.setContent('账号一的草稿'))
  await act(async () => {
    await doc.flush()
  })
  expect(doc.state).toBe('error')
  expect(readPlanDraft(day)?.content).toBe('账号一的草稿')

  writeScopedPlanDraft('week', '2026-W50', { content: '账号一周草稿', version: 1 })
  setApiSessionUser(22)
  render()
  expect(doc.content).toBe('原文')
  expect(readPlanDraft(day)).toBeNull()
  expect(readScopedPlanDraft('week', '2026-W50')).toBeNull()
  setApiSessionUser(11)
  expect(readPlanDraft(day)?.content).toBe('账号一的草稿')
  expect(readScopedPlanDraft('week', '2026-W50')?.content).toBe('账号一周草稿')
})
