import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { TooltipProvider } from '@radix-ui/react-tooltip'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { MaterialItem } from '../../services/materialApi'
import { useShell } from '../../app/shell/shellStore'

const data = vi.hoisted(() => ({ materials: new Map<number, MaterialItem>(), lesson: null as unknown }))
vi.mock('./useMaterials', () => ({
  useMaterialDetail: (id: number) => ({
    detail: { data: data.materials.get(id), isLoading: false, isError: false },
    chapters: { data: [], isLoading: false },
  }),
}))
vi.mock('@tanstack/react-query', async original => ({
  ...(await original<object>()), useQuery: ({ queryKey }: { queryKey: string[] }) => ({
    data: queryKey[0] === 'material-first-lesson' ? data.lesson : null,
  }),
}))
vi.mock('./PdfCanvasViewer', () => ({
  PdfCanvasViewer: ({ materialId, embedded }: { materialId: number; embedded?: boolean }) =>
    <div data-testid="pdf" data-embedded={embedded}>{materialId}</div>,
}))
vi.mock('../learning/PlanProposalSheet', () => ({ PlanProposalSheet: () => null }))
vi.mock('../learning/ChapterQuizDialog', () => ({ ChapterQuizDialog: () => null }))
vi.mock('../../ui/MarkdownLiveEditor', () => ({
  MarkdownLiveEditor: ({ value, onChange, placeholder }: { value: string; onChange: (v: string) => void; placeholder?: string }) => (
    <textarea
      data-testid="md-editor"
      value={value}
      placeholder={placeholder}
      onChange={e => onChange(e.target.value)}
    />
  ),
}))
import { MaterialReader } from './MaterialReader'

let root: Root
let host: HTMLDivElement
let scrolled: ReturnType<typeof vi.fn>
const callbacks = {
  onBack: vi.fn(), onRemove: vi.fn(), onRetryIndex: vi.fn(),
  onSetProjects: vi.fn(), onStartLearning: vi.fn(),
}
function material(id: number, file_type = 'pdf', content = ''): MaterialItem {
  return { id, title: `资料 ${id}`, file_type, content, content_status: content ? 'ready' : 'failed', created_at: '2026-11-01', updated_at: '2026-11-01' }
}
function CurrentRoute() {
  const location = useLocation()
  return <span data-route={location.pathname + location.search} />
}
async function show(
  item: MaterialItem,
  route = '/materials',
  extra?: Partial<Parameters<typeof MaterialReader>[0]>,
) {
  data.materials.set(item.id, item)
  await act(async () => root.render(
    <MemoryRouter initialEntries={[route]}>
      <CurrentRoute />
      <TooltipProvider>
        <MaterialReader material={item} projects={[]} semanticAvailable={false} {...callbacks} {...extra} />
      </TooltipProvider>
    </MemoryRouter>,
  ))
}
function click(text: string) {
  const button = [...host.querySelectorAll('button')].find(el => el.textContent?.trim() === text)
  expect(button).toBeTruthy()
  button!.click()
}
beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  data.materials.clear()
  data.lesson = null
  scrolled = vi.fn()
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => { callback(0); return 1 })
  vi.stubGlobal('cancelAnimationFrame', vi.fn())
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: scrolled })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})
afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  vi.unstubAllGlobals()
})

it('opens scanned PDFs as originals without first presenting an empty-text error', async () => {
  await show(material(1))
  expect(host.querySelector('[data-testid="pdf"]')?.textContent).toBe('1')
  expect(host.querySelector('[data-testid="pdf"]')?.getAttribute('data-embedded')).toBe('true')
  expect(host.textContent).not.toContain('这份资料没有可显示的文字')
  expect(host.textContent).toContain('提取文本')
})

it('scopes explicit view choices to each material and restores text for text-bearing PDFs', async () => {
  await show(material(1))
  await act(async () => click('提取文本'))
  expect(host.textContent).toContain('这份资料没有可显示的文字')
  await show(material(2))
  expect(host.querySelector('[data-testid="pdf"]')?.textContent).toBe('2')
  await show(material(3, 'pdf', '可读的提取正文'))
  expect(host.querySelector('[data-testid="pdf"]')).toBeNull()
  expect(host.textContent).toContain('可读的提取正文')
  await act(async () => click('原件 PDF'))
  await show(material(4, 'pdf', '另一份正文'))
  expect(host.querySelector('[data-testid="pdf"]')).toBeNull()
})

it('reveals a long markdown outline target before scrolling and resets its chunk on source switch', async () => {
  const long = '# 第一章\n\n' + '正文内容。'.repeat(13_000) + '\n\n## 最后章节\n\n末尾独有正文'
  await show(material(1, 'md', long))
  expect(host.querySelector('h2')).toBeNull()
  await act(async () => click('最后章节'))
  expect(host.querySelector('h2')?.textContent).toBe('最后章节')
  expect(host.textContent).toContain('末尾独有正文')
  expect(scrolled).toHaveBeenCalled()
  await show(material(2, 'md', long))
  expect(host.querySelector('h2')).toBeNull()
  expect(host.textContent).toContain('继续显示')
})

it('keeps the full long title available while the heading is visually clamped', async () => {
  const item = { ...material(1), title: '很长的资料标题'.repeat(80) }
  await show(item)
  expect(host.querySelector('h1')?.getAttribute('title')).toBe(item.title)
})

it('switches markdown documents into edit mode and silently autosaves updated title and content without a manual Save button', async () => {
  const onSave = vi.fn().mockImplementation(async (m: MaterialItem, patch: { title?: string; content?: string }) => ({
    ...m,
    ...patch,
  }))
  const item = { ...material(10, 'md', '# 原标题\n\n初始正文'), title: '学习笔记' }
  await show(item, '/materials', { onSave })

  expect(host.textContent).toContain('阅读')
  expect(host.textContent).toContain('编辑')

  await act(async () => {
    click('编辑')
    await new Promise(r => setTimeout(r, 0))
  })

  // No manual Save or Discard button in silent autosave mode.
  expect([...host.querySelectorAll('button')].some(b => b.textContent?.trim() === '保存')).toBe(false)
  expect(host.querySelector('button[aria-label="放弃未保存的修改"]')).toBeNull()

  const titleInput = host.querySelector('input[aria-label="文档标题"]') as HTMLInputElement
  const editor = host.querySelector('[data-testid="md-editor"]') as HTMLTextAreaElement
  expect(titleInput).toBeTruthy()
  expect(editor).toBeTruthy()

  vi.useFakeTimers()
  await act(async () => {
    const setInputValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!
    setInputValue.call(titleInput, '更新后的笔记')
    titleInput.dispatchEvent(new Event('input', { bubbles: true }))
    const setTextareaValue = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!
    setTextareaValue.call(editor, '# 更新后的笔记\n\n新的正文内容')
    editor.dispatchEvent(new Event('input', { bubbles: true }))
  })

  expect(host.textContent).toContain('正在保存…')
  expect([...host.querySelectorAll('button')].some(b => b.textContent?.trim() === '保存')).toBe(false)

  await act(async () => {
    await vi.advanceTimersByTimeAsync(750)
  })
  vi.useRealTimers()

  expect(onSave).toHaveBeenCalledTimes(1)
  expect(onSave).toHaveBeenCalledWith(item, {
    title: '更新后的笔记',
    content: '# 更新后的笔记\n\n新的正文内容',
  })
  expect(host.textContent).toContain('已保存')

  // Subsequent edit flushes immediately via Ctrl+S without waiting 700ms.
  vi.useFakeTimers()
  await act(async () => {
    const setTextareaValue = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!
    setTextareaValue.call(editor, '# 更新后的笔记\n\n快捷键立刻保存')
    editor.dispatchEvent(new Event('input', { bubbles: true }))
  })
  await act(async () => {
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 's', ctrlKey: true, bubbles: true }))
  })
  vi.useRealTimers()

  expect(onSave).toHaveBeenCalledTimes(2)
  expect(onSave).toHaveBeenLastCalledWith(item, {
    content: '# 更新后的笔记\n\n快捷键立刻保存',
  })

  // Switching to another material flushes trailing edit to the previous material and never overwrites the new material.
  vi.useFakeTimers()
  await act(async () => {
    const setTextareaValue = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!
    setTextareaValue.call(editor, '# 更新后的笔记\n\n切文档前未满700ms的编辑')
    editor.dispatchEvent(new Event('input', { bubbles: true }))
  })
  const nextItem = { ...material(20, 'md', '# 第二篇文档\n\n原文二'), title: '第二篇文档' }
  await show(nextItem, '/materials', { onSave })
  vi.useRealTimers()

  expect(onSave).toHaveBeenCalledTimes(3)
  expect(onSave).toHaveBeenLastCalledWith(item, {
    content: '# 更新后的笔记\n\n切文档前未满700ms的编辑',
  })
  expect(host.textContent).toContain('第二篇文档')
  expect(host.textContent).not.toContain('切文档前未满700ms的编辑')
})

it('shows an empty-document prompt with start editing action for blank markdown docs', async () => {
  const onSave = vi.fn().mockResolvedValue(undefined)
  const item: MaterialItem = {
    id: 11,
    title: '空白笔记',
    file_type: 'md',
    content: '',
    content_status: 'extracted',
    created_at: '2026-11-01',
    updated_at: '2026-11-01',
  }
  await show(item, '/materials', { onSave })

  expect(host.textContent).toContain('这篇文档还是空的')
  await act(async () => {
    click('开始编辑')
    await new Promise(r => setTimeout(r, 0))
  })

  expect(host.querySelector('[data-testid="md-editor"]')).toBeTruthy()
})

it('streamlines visible material actions to core learning, quiz, and close-read buttons', async () => {
  await show(material(12, 'md', '# 第一节\n\n内容'))

  const labels = [...host.querySelectorAll('button')].map(el => el.textContent?.trim() ?? '')
  expect(labels).toContain('开始学这份资料')
  expect(labels).toContain('从资料出题')
  expect(labels).toContain('对话精读')
  expect(labels).not.toContain('问教练')
  expect(labels).not.toContain('排学习计划')
  expect(labels).not.toContain('出题考我')
  expect(host.querySelector('button[aria-label="更多学习方式"]')).toBeTruthy()
})

it('starts the located lesson with its source, without creating a proposal or sending a question', async () => {
  data.lesson = {
    chapter_id: 19, chapter_title: '复制与日志', source_position: { page_start: 6 },
    excerpt: '状态机按相同顺序执行操作。', action: { kind: 'start_first_lesson', prompt_preview: '为什么顺序重要？' },
  }
  await show(material(12, 'md', '# 前言\n\n致谢'))
  expect(host.textContent).toContain('复制与日志 · 第 6 页')
  expect(host.textContent).toContain('状态机按相同顺序执行操作。')
  await act(async () => click('开始学这份资料'))
  expect(host.querySelector('[data-route]')?.getAttribute('data-route')).toBe('/?material_id=12&chapter_id=19')
  expect(callbacks.onStartLearning).not.toHaveBeenCalled()
})

it('uses a segmented control for PDF reading mode toggle', async () => {
  await show(material(13, 'pdf', '可读文本'))

  const group = host.querySelector('[aria-label="PDF 阅读模式"]')
  expect(group).toBeTruthy()
  const buttons = [...group!.querySelectorAll('button')].map(el => el.textContent?.trim())
  expect(buttons).toEqual(['原件 PDF', '提取文本'])

  await act(async () => click('原件 PDF'))
  expect(host.querySelector('[data-testid="pdf"]')?.textContent).toBe('13')
})

it('hides the routine ready status banner in favor of a quiet kicker dot, while showing ActionStrip for indexing and failed states', async () => {
  const readyItem: MaterialItem = {
    ...material(14, 'md', '# 标题\n\n正文内容'),
    retrieval_projection: {
      source_type: 'material',
      source_id: 14,
      backend: 'chroma',
      status: 'ready',
      operation: 'ingest',
      source_version: 1,
      indexed_version: 1,
      chunk_count: 8,
      vector_chunk_count: 8,
      attempt_count: 1,
    },
  }
  await show(readyItem, '/materials', { semanticAvailable: true })

  expect(host.querySelector('[role="status"]')).toBeNull()
  expect(host.textContent).not.toContain('8 个片段可按意思检索')
  const quietDot = host.querySelector('[aria-label*="已建立语义索引"]')
  expect(quietDot).toBeTruthy()

  const indexingItem: MaterialItem = {
    ...readyItem,
    id: 15,
    retrieval_projection: {
      source_type: 'material',
      source_id: 15,
      backend: 'chroma',
      status: 'indexing',
      operation: 'ingest',
      source_version: 1,
      indexed_version: null,
      chunk_count: 10,
      vector_chunk_count: 4,
      attempt_count: 1,
    },
  }
  await show(indexingItem, '/materials', { semanticAvailable: true })

  expect(host.querySelector('[role="status"]')).toBeTruthy()
  expect(host.textContent).toContain('正在建立索引 40%')
  expect(host.querySelector('[role="progressbar"][aria-label="语义索引进度"]')?.getAttribute('aria-valuenow')).toBe('40')

  const failedItem: MaterialItem = {
    ...readyItem,
    id: 16,
    retrieval_projection: {
      source_type: 'material',
      source_id: 16,
      backend: 'chroma',
      status: 'failed',
      operation: 'ingest',
      source_version: 1,
      indexed_version: null,
      chunk_count: 10,
      vector_chunk_count: 0,
      attempt_count: 2,
      last_error: '向量服务超时',
    },
  }
  await show(failedItem, '/materials', { semanticAvailable: true })

  expect(host.querySelector('[role="status"]')).toBeTruthy()
  expect(host.textContent).toContain('索引失败')
  expect(host.textContent).toContain('向量服务超时')
  expect([...host.querySelectorAll('button')].some(b => b.textContent?.trim() === '重试')).toBe(true)
})

it('supports inline click-to-rename on editable Markdown documents and preserves folder and .md suffix', async () => {
  const onSave = vi.fn().mockImplementation(async (item: MaterialItem, patch: { title?: string }) => ({
    ...item,
    title: patch.title ?? item.title,
  }))
  const item: MaterialItem = {
    ...material(17, 'md', '# 原始笔记\n\n正文内容'),
    title: 'Projects / 原始笔记.md',
  }
  await show(item, '/materials', { onSave })

  const renameTrigger = host.querySelector('button[aria-label="文档标题"]') as HTMLButtonElement | null
  expect(renameTrigger).toBeTruthy()
  expect(renameTrigger?.textContent?.trim()).toBe('原始笔记')

  await act(async () => {
    renameTrigger!.click()
  })

  const input = host.querySelector('input[aria-label="文档标题"]') as HTMLInputElement | null
  expect(input).toBeTruthy()

  await act(async () => {
    const setVal = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!
    setVal.call(input, '重命名后的笔记')
    input!.dispatchEvent(new Event('input', { bubbles: true }))
  })
  await act(async () => {
    input!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    await new Promise(r => setTimeout(r, 0))
  })

  expect(onSave).toHaveBeenCalledTimes(1)
  expect(onSave).toHaveBeenCalledWith(item, { title: 'Projects / 重命名后的笔记.md' })
})

it('shows a quiet saved pill in edit mode until the draft becomes dirty and registers right-rail obstruction for TOC', async () => {
  const onSave = vi.fn().mockResolvedValue(undefined)
  const item = material(18, 'md', '## 第一节\n\n内容一\n\n## 第二节\n\n内容二')
  await show(item, '/materials', { onSave })

  expect(useShell.getState().rightRailCount).toBe(1)

  await act(async () => {
    click('编辑')
    await new Promise(r => setTimeout(r, 0))
  })

  expect(useShell.getState().rightRailCount).toBe(0)
  expect(host.textContent).toContain('已保存')
  expect([...host.querySelectorAll('button')].some(b => b.textContent?.trim() === '保存')).toBe(false)
})

it('renders Mermaid mindmap natively in MD document read mode and switches cleanly to inline live editor', async () => {
  const onSave = vi.fn().mockResolvedValue(undefined)
  const md = [
    '# 第 2 章 上下文工程',
    '',
    '## 知识框架',
    '',
    '```mermaid',
    'mindmap',
    '  root((上下文工程))',
    '    KV Cache',
    '    上下文压缩',
    '```',
    '',
    '## 小结',
    '',
    '> [!TIP] 学习建议',
    '> 先看导图再精读正文。',
  ].join('\n')
  await show(material(19, 'md', md), '/materials', { onSave })

  expect(host.querySelector('[data-variant="document"]')).toBeTruthy()
  expect(host.textContent).toContain('上下文工程')
  expect(host.textContent).toContain('KV Cache')
  expect(host.textContent).toContain('上下文压缩')
  expect(host.querySelector('aside[data-callout="tip"]')).toBeTruthy()
  expect(host.textContent).not.toContain('[!TIP]')

  // Switch to edit mode -> no duplicate preview tray above the live editor
  await act(async () => {
    click('编辑')
    await new Promise(r => setTimeout(r, 0))
  })
  expect(host.querySelector('[data-testid="md-editor"]')).toBeTruthy()
  expect(host.textContent).not.toContain('文档内图表与思维导图实时预览')
})
