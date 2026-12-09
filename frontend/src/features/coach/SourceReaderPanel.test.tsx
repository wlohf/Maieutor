import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { TooltipProvider } from '../../ui'

const api = vi.hoisted(() => ({
  listMaterials: vi.fn(),
  getMaterial: vi.fn(),
  materialFileUrl: vi.fn((id: number) => `/api/materials/${id}/file`),
}))
vi.mock('../../services/materialApi', () => api)

import { SourceReaderPanel } from './SourceReaderPanel'

const fsModule = 'node:fs'
const { readFileSync } = await import(/* @vite-ignore */ fsModule) as {
  readFileSync(path: string, encoding: 'utf8'): string
}
const sourceReaderCss = readFileSync('src/features/coach/sourceReader.module.css', 'utf8')

const mdMaterial = {
  id: 11,
  title: 'Transformer 笔记.md',
  file_type: 'md',
  content: '# Attention\n\n缩放点积注意力通过除以根号 dk 来稳定梯度。',
  created_at: '2026-11-24T00:00:00Z',
  updated_at: '2026-11-24T00:00:00Z',
}

let host: HTMLDivElement
let root: Root
let client: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  api.listMaterials.mockReset().mockResolvedValue([mdMaterial])
  api.getMaterial.mockReset().mockResolvedValue(mdMaterial)
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})

afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  client.clear()
})

it('renders selected markdown material and triggers quick deepread/mindmap actions', async () => {
  const onQuickSkill = vi.fn()
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <TooltipProvider>
          <SourceReaderPanel
            materialId={11}
            onSelectMaterial={vi.fn()}
            onClose={vi.fn()}
            onOpenInLibrary={vi.fn()}
            onAskSelection={vi.fn()}
            onDeepReadSelection={vi.fn()}
            onQuoteSelection={vi.fn()}
            onQuickSkill={onQuickSkill}
          />
        </TooltipProvider>
      </QueryClientProvider>,
    )
  })
  await act(async () => { await new Promise(r => setTimeout(r, 40)) })

  expect(host.textContent).toContain('Transformer 笔记')
  expect(host.textContent).toContain('缩放点积注意力')
  expect(host.textContent).not.toContain('精读这份资料')

  const mindmapBtn = [...host.querySelectorAll<HTMLButtonElement>('button')]
    .find(b => b.textContent?.includes('思维导图'))
  expect(mindmapBtn).toBeTruthy()
  await act(async () => mindmapBtn!.click())
  expect(onQuickSkill).toHaveBeenCalledWith('mindmap', expect.objectContaining({ id: 11 }))
})

it('renders standalone image materials directly in SourceReaderPanel without PDF empty fallback', async () => {
  const imgMaterial = {
    id: 22,
    title: '系统架构图.png',
    file_type: 'png',
    content: null,
    content_status: 'image',
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
  }
  api.listMaterials.mockReset().mockResolvedValue([imgMaterial])
  api.getMaterial.mockReset().mockResolvedValue(imgMaterial)

  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <TooltipProvider>
          <SourceReaderPanel
            materialId={22}
            onSelectMaterial={vi.fn()}
            onClose={vi.fn()}
            onOpenInLibrary={vi.fn()}
            onAskSelection={vi.fn()}
            onDeepReadSelection={vi.fn()}
            onQuoteSelection={vi.fn()}
            onQuickSkill={vi.fn()}
          />
        </TooltipProvider>
      </QueryClientProvider>,
    )
  })
  await act(async () => { await new Promise(r => setTimeout(r, 40)) })

  const img = host.querySelector<HTMLImageElement>('img[src="/api/materials/22/file"]')
  expect(img).toBeTruthy()
  expect(host.textContent).not.toContain('没有可显示的文本内容')
})

it('renders a non-shrinking scrollable TOC for multi-heading materials and jumps on click', async () => {
  const headings = Array.from({ length: 16 }, (_, i) => {
    const level = i === 0 ? '#' : i % 4 === 0 ? '##' : '###'
    return `${level} 第 ${i + 1} 节 上下文工程要点\n\n正文段落 ${i + 1}。`
  }).join('\n\n')
  const multiHeadingMaterial = { ...mdMaterial, id: 33, title: '02-第02章-上下文工程.md', content: headings }
  api.listMaterials.mockResolvedValue([multiHeadingMaterial])
  api.getMaterial.mockResolvedValue(multiHeadingMaterial)

  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <TooltipProvider>
          <SourceReaderPanel
            materialId={33}
            onSelectMaterial={vi.fn()}
            onClose={vi.fn()}
            onOpenInLibrary={vi.fn()}
            onAskSelection={vi.fn()}
            onDeepReadSelection={vi.fn()}
            onQuoteSelection={vi.fn()}
            onQuickSkill={vi.fn()}
          />
        </TooltipProvider>
      </QueryClientProvider>,
    )
  })
  await act(async () => { await new Promise(r => setTimeout(r, 40)) })

  const tocToggle = [...host.querySelectorAll<HTMLButtonElement>('button')]
    .find(b => b.textContent?.includes('章节目录'))
  expect(tocToggle).toBeTruthy()
  expect(tocToggle!.getAttribute('aria-expanded')).toBe('false')

  await act(async () => tocToggle!.click())
  expect(tocToggle!.getAttribute('aria-expanded')).toBe('true')

  const nav = host.querySelector('nav[aria-label="文档目录"]')
  expect(nav).toBeTruthy()
  const items = [...nav!.querySelectorAll<HTMLButtonElement>('button')]
  expect(items.length).toBe(16)
  expect(items[0].getAttribute('title')).toBe('第 1 节 上下文工程要点')
  expect(items[0].getAttribute('data-level')).toBe('1')
  expect(items[4].getAttribute('data-level')).toBe('2')

  // Guard against Flexbox vertical squishing regression in sourceReader.module.css.
  expect(sourceReaderCss).toMatch(/\.outline\s*\{[^}]*flex:\s*none/)
  expect(sourceReaderCss).toMatch(/\.outlineItem\s*\{[^}]*flex:\s*none/)

  await act(async () => items[5].click())
  expect(host.querySelector('nav[aria-label="文档目录"]')).toBeNull()
  expect(tocToggle!.getAttribute('aria-expanded')).toBe('false')
})

it('shows floating SelectionPopover on passage selection (without bottom selectionBar) and supports searchable material switching', async () => {
  const secondMaterial = {
    id: 19,
    title: '强化学习讲义.pdf',
    file_type: 'pdf',
    content: '策略梯度定理与方差缩减。',
    created_at: '2026-11-25T00:00:00Z',
    updated_at: '2026-11-25T00:00:00Z',
  }
  api.listMaterials.mockReset().mockResolvedValue([mdMaterial, secondMaterial])
  api.getMaterial.mockReset().mockResolvedValue(mdMaterial)

  const onSelectMaterial = vi.fn()
  const onDeepReadSelection = vi.fn()
  const onAskSelection = vi.fn()
  const onSideAskSelection = vi.fn()
  const onQuoteSelection = vi.fn()

  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <TooltipProvider>
          <SourceReaderPanel
            materialId={11}
            onSelectMaterial={onSelectMaterial}
            onClose={vi.fn()}
            onOpenInLibrary={vi.fn()}
            onAskSelection={onAskSelection}
            onDeepReadSelection={onDeepReadSelection}
            onQuoteSelection={onQuoteSelection}
            onSideAskSelection={onSideAskSelection}
            onQuickSkill={vi.fn()}
          />
        </TooltipProvider>
      </QueryClientProvider>,
    )
  })
  await act(async () => { await new Promise(r => setTimeout(r, 40)) })

  // Native <select> replaced with searchable Popover combobox button
  expect(host.querySelector('select')).toBeNull()
  const trigger = host.querySelector<HTMLButtonElement>('button[aria-label="选择精读资料"]')!
  expect(trigger).not.toBeNull()
  expect(trigger.textContent).toContain('Transformer 笔记')
  expect(trigger.textContent).toContain('MD')

  await act(async () => { trigger.click() })
  const searchInput = document.body.querySelector<HTMLInputElement>('input[aria-label="搜索精读资料"]')!
  expect(searchInput).not.toBeNull()
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set
  await act(async () => {
    setter?.call(searchInput, '强化学习')
    searchInput.dispatchEvent(new Event('input', { bubbles: true }))
  })
  const options = [...document.body.querySelectorAll<HTMLButtonElement>('[role="option"]')]
  expect(options).toHaveLength(1)
  expect(options[0].textContent).toContain('强化学习讲义')
  expect(options[0].textContent).toContain('PDF')
  await act(async () => { options[0].click() })
  expect(onSelectMaterial).toHaveBeenCalledWith(19)

  // Selecting text inside reader body reveals floating SelectionPopover (no bottom selectionBar)
  const textNode = host.querySelector('p')?.firstChild
  expect(textNode).toBeTruthy()
  const fakeRange = {
    getBoundingClientRect: () => ({ top: 180, bottom: 200, left: 420, right: 560, width: 140, height: 20 } as DOMRect),
    getClientRects: () => [] as unknown as DOMRectList,
  } as unknown as Range
  const selSpy = vi.spyOn(window, 'getSelection').mockReturnValue({
    isCollapsed: false,
    anchorNode: textNode!,
    rangeCount: 1,
    getRangeAt: () => fakeRange,
    toString: () => '缩放点积注意力',
    removeAllRanges: vi.fn(),
  } as unknown as Selection)

  try {
    const scrollEl = host.querySelector('p')!.parentElement!
    await act(async () => {
      scrollEl.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }))
    })
    expect(host.querySelector('[role="region"][aria-label="划词操作"]')).toBeNull()
    const popover = document.body.querySelector<HTMLElement>('[data-side-pick-popover="true"]')!
    expect(popover).not.toBeNull()
    const actionButtons = [...popover.querySelectorAll<HTMLButtonElement>('button')]
    expect(actionButtons.map(b => b.textContent?.trim())).toEqual(['精读这段', '问教练', '临时小窗', '摘录笔记'])

    await act(async () => { actionButtons[0].click() })
    expect(onDeepReadSelection).toHaveBeenCalledWith(
      expect.objectContaining({ text: '缩放点积注意力', material: expect.objectContaining({ id: 11 }) }),
    )
  } finally {
    selSpy.mockRestore()
  }
})
