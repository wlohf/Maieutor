import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it } from 'vitest'
import { TooltipProvider } from '../../ui'
import { CoachTurn } from './Turns'
import type { TurnContext } from './useChatController'

let root: Root
let host: HTMLDivElement

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})

afterEach(() => {
  act(() => root.unmount())
  host.remove()
})

it('renders interleaved thinking, intermediate text, tools, and final answer in exact chronological order without AI badge', async () => {
  const context: TurnContext = {
    memories: [],
    notes: [],
    web: [],
    materials: [],
    drafts: [],
    process: [
      { call_id: 'c1', tool: 'web_search', label: '查网页', status: 'ok', summary: '找到 6 条结果', duration_ms: 420 },
    ],
    timeline: [
      { type: 'thinking', id: 'th-1', text: '先判断需不需要联网查理财入门书单。', status: 'done' },
      { type: 'text', id: 'tx-1', text: '我先帮你联网查一下同类型的经典理财入门书。' },
      {
        type: 'tools',
        id: 'tl-1',
        steps: [
          { call_id: 'c1', tool: 'web_search', label: '查网页', status: 'ok', summary: '找到 6 条结果', duration_ms: 420 },
        ],
      },
      { type: 'text', id: 'tx-2', text: '如果只挑两本，我更建议《金钱心理学》+《好好赚钱》。' },
    ],
  }

  await act(async () => {
    root.render(
      <MemoryRouter>
        <TooltipProvider>
          <CoachTurn content="我先帮你联网查一下同类型的经典理财入门书。\n\n如果只挑两本，我更建议《金钱心理学》+《好好赚钱》。" context={context} />
        </TooltipProvider>
      </MemoryRouter>,
    )
  })

  const text = host.textContent || ''
  expect(text).not.toContain('AI')
  const thinkingPos = text.indexOf('思考')
  const introPos = text.indexOf('我先帮你联网查一下')
  const toolPos = text.indexOf('Agent 执行记录')
  const finalPos = text.indexOf('如果只挑两本')
  expect(thinkingPos).toBeGreaterThanOrEqual(0)
  expect(introPos).toBeGreaterThan(thinkingPos)
  expect(toolPos).toBeGreaterThan(introPos)
  expect(finalPos).toBeGreaterThan(toolPos)
})

it('places legacy tool execution before final answer text when no explicit timeline exists', async () => {
  const context: TurnContext = {
    memories: [],
    notes: [],
    web: [],
    materials: [],
    drafts: [],
    process: [
      { call_id: 'c1', tool: 'web_search', label: '查网页', status: 'ok', summary: '网页 6 条', duration_ms: 900 },
    ],
  }

  await act(async () => {
    root.render(
      <MemoryRouter>
        <TooltipProvider>
          <CoachTurn content="我联网查了一轮，推荐《金钱心理学》。" context={context} />
        </TooltipProvider>
      </MemoryRouter>,
    )
  })

  const text = host.textContent || ''
  const toolPos = text.indexOf('Agent 执行记录')
  const answerPos = text.indexOf('我联网查了一轮')
  expect(toolPos).toBeGreaterThanOrEqual(0)
  expect(answerPos).toBeGreaterThan(toolPos)
})

it('does not show running or waiting status once tool steps in a streaming turn have finished', async () => {
  const context: TurnContext = {
    memories: [],
    notes: [],
    web: [],
    materials: [],
    drafts: [],
    process: [
      { call_id: 'c1', tool: 'web_search', label: '查网页', status: 'ok', summary: '网页 6 条', duration_ms: 500 },
      { call_id: 'c2', tool: 'web_search', label: '查网页', status: 'ok', summary: '网页 5 条', duration_ms: 600 },
    ],
    timeline: [
      {
        type: 'tools',
        id: 'tl-1',
        steps: [
          { call_id: 'c1', tool: 'web_search', label: '查网页', status: 'ok', summary: '网页 6 条', duration_ms: 500 },
          { call_id: 'c2', tool: 'web_search', label: '查网页', status: 'ok', summary: '网页 5 条', duration_ms: 600 },
        ],
      },
      { type: 'text', id: 'tx-1', text: '我联网查了一轮。' },
    ],
    execution: { runId: 'r1', lastSeq: 8, status: 'running', phase: 'tool_execution', needsConfirmation: false },
  }

  await act(async () => {
    root.render(
      <MemoryRouter>
        <TooltipProvider>
          <CoachTurn content="我联网查了一轮。" streaming context={context} />
        </TooltipProvider>
      </MemoryRouter>,
    )
  })

  const text = host.textContent || ''
  expect(text).toContain('2/2 步完成')
  expect(text).toContain('Agent 执行记录')
  expect(text).not.toContain('Agent 工具执行中')
  expect(text).not.toContain('等待真实工具事件')
})

it('shows at most 3 consulted sources by default and toggles the rest via the ellipsis button', async () => {
  const context: TurnContext = {
    materials: [
      { id: 1, title: '生产级 AI Agent 架构与评测实战' },
    ],
    notes: [
      { id: 11, title: '睡眠架构与记忆重放', excerpt: '摘要 1' },
      { id: 12, title: '心智模型与知识迁移', excerpt: '摘要 2' },
    ],
    memories: [
      { id: 21, category: 'preference', value: '希望将20张英语卡片导入' },
      { id: 22, category: 'preference', value: '希望尝试通过非官方渠道查找' },
    ],
    web: [],
    process: [],
    drafts: [],
  }

  await act(async () => {
    root.render(
      <MemoryRouter>
        <TooltipProvider>
          <CoachTurn content="正文回复" context={context} />
        </TooltipProvider>
      </MemoryRouter>,
    )
  })

  expect(host.textContent).toContain('参考了')
  expect(host.textContent).toContain('生产级 AI Agent 架构与评测实战')
  expect(host.textContent).toContain('睡眠架构与记忆重放')
  expect(host.textContent).toContain('心智模型与知识迁移')
  expect(host.textContent).not.toContain('希望将20张英语卡片导入')
  expect(host.textContent).not.toContain('希望尝试通过非官方渠道查找')

  const moreBtn = host.querySelector<HTMLButtonElement>('button[aria-label="展开其余 2 项参考"]')!
  expect(moreBtn).toBeTruthy()
  expect(moreBtn.getAttribute('aria-expanded')).toBe('false')

  await act(async () => {
    moreBtn.click()
  })

  expect(host.textContent).toContain('希望将20张英语卡片导入')
  expect(host.textContent).toContain('希望尝试通过非官方渠道查找')
  const collapseBtn = host.querySelector<HTMLButtonElement>('button[aria-label="收起部分参考"]')!
  expect(collapseBtn).toBeTruthy()
  expect(collapseBtn.getAttribute('aria-expanded')).toBe('true')

  await act(async () => {
    collapseBtn.click()
  })

  expect(host.textContent).not.toContain('希望将20张英语卡片导入')
})

it('renders interleaved agent steps and prose without horizontal segmentDivider lines', async () => {
  const context: TurnContext = {
    memories: [],
    notes: [],
    web: [],
    materials: [],
    process: [],
    drafts: [],
    timeline: [
      { id: 't1', type: 'text', text: '先查看目录结构。' },
      { id: 'tools1', type: 'tools', steps: [{ call_id: 'c1', tool: 'read_material', label: '读取资料', status: 'done' }] },
      { id: 't2', type: 'text', text: '继续往下翻。' },
    ],
  }

  await act(async () => {
    root.render(
      <MemoryRouter>
        <TooltipProvider>
          <CoachTurn content="先查看目录结构。\n\n继续往下翻。" context={context} />
        </TooltipProvider>
      </MemoryRouter>,
    )
  })

  expect(host.textContent).toContain('先查看目录结构。')
  expect(host.textContent).toContain('继续往下翻。')
  expect(host.querySelector('[class*="segmentDivider"]')).toBeNull()
})
