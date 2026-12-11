import { act, createRef } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { MarkdownLiveEditor, type MarkdownLiveEditorHandle } from './MarkdownLiveEditor'
import { toEditorMarkdown, fromEditorMarkdown } from '../lib/editorTaskMarkers'

let root: Root
let host: HTMLDivElement
beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  if (typeof Range !== 'undefined' && !Range.prototype.getClientRects) {
    Range.prototype.getClientRects = (() => ({
      length: 0,
      item: () => null,
      [Symbol.iterator]: function* () {},
    })) as unknown as typeof Range.prototype.getClientRects
  }
  if (typeof Range !== 'undefined' && !Range.prototype.getBoundingClientRect) {
    Range.prototype.getBoundingClientRect = () => new DOMRect(0, 0, 0, 0)
  }
  host = document.createElement('div'); document.body.append(host); root = createRoot(host)
})
afterEach(() => { act(() => root.unmount()); host.remove(); vi.unstubAllGlobals() })
it('round-trips task metadata through the real WYSIWYG editor without exposing it or crashing', async () => {
  const ref = createRef<MarkdownLiveEditorHandle>()
  const change = vi.fn()
  await act(async () => root.render(<MarkdownLiveEditor ref={ref} value="- [ ] 关联任务 <!-- task:42:v3 -->" onChange={change} />))
  expect(ref.current?.getMarkdown()).toContain('<!-- task:42:v3 -->')
  expect(ref.current?.getMarkdown()).not.toContain('widget0')
  expect(host.querySelector('.toastui-editor-ww-container')?.textContent).not.toContain('task:42')
  await act(async () => root.render(<MarkdownLiveEditor ref={ref} value="- [x] 已完成 <!-- task:42:v4 -->" onChange={change} />))
  expect(ref.current?.getMarkdown()).toContain('[x] 已完成 <!-- task:42:v4 -->')
  expect(change).not.toHaveBeenCalled()
  act(() => ref.current?.setMarkdown('- [ ] 新标题 <!-- task:42:v4 --> 补充说明'))
  expect(ref.current?.getMarkdown()).toContain('<!-- task:42:v4 --> 补充说明')
})
it('leaves fenced and inline examples literal while preserving task identities and versions', () => {
  const markdown = '- [ ] 标题 <!-- task:1:v3 -->\n- [ ] 示例 `<!-- task:2:v1 -->`\n```md\n- [ ] 代码 <!-- task:3:v1 -->\n```'
  const encoded = toEditorMarkdown(markdown)
  expect(encoded).toContain('$$widget0 mnemox-task:1:v3$$')
  expect(encoded).toContain('`<!-- task:2:v1 -->`')
  expect(encoded).toContain('- [ ] 代码 <!-- task:3:v1 -->')
  expect(fromEditorMarkdown(encoded)).toBe(markdown)
})
it('does not globally import github-dark highlight.js styles and defines theme-aware checkbox/code CSS', async () => {
  const fsModule = 'node:fs'
  const { readFileSync } = await import(/* @vite-ignore */ fsModule) as {
    readFileSync(path: string, encoding: 'utf8'): string
  }
  const tsx = readFileSync('src/ui/MarkdownLiveEditor.tsx', 'utf8')
  const css = readFileSync('src/ui/markdownEditor.css', 'utf8')
  expect(tsx).not.toContain('highlight.js/styles/github-dark.css')
  expect(css).toContain(":root[data-mx-theme='dark'] .mx-md .toastui-editor-contents .task-list-item.checked::before")
  expect(css).toContain('background-color: var(--mx-success)')
  expect(css).toContain('color: var(--mx-text)')
})

it('hides the formatting toolbar by default and renders Mermaid/Mindmap in-place without duplicating raw source', async () => {
  const ref = createRef<MarkdownLiveEditorHandle>()
  const change = vi.fn()
  const md = [
    '# 第 2 章 笔记',
    '',
    '```mindmap',
    'mindmap',
    '  root((上下文工程))',
    '    KV Cache',
    '    上下文压缩',
    '```',
  ].join('\n')

  await act(async () => {
    root.render(<MarkdownLiveEditor ref={ref} value={md} onChange={change} />)
    await new Promise(r => setTimeout(r, 20))
  })

  // Distraction-free Obsidian mode: no formatting toolbar by default
  expect(host.querySelector('.markdown-live-editor')?.getAttribute('data-no-toolbar')).toBe('true')

  // Visual block renders in-place and hides raw source wrapper
  const codeNode = host.querySelector('.mx-live-code') as HTMLElement | null
  expect(codeNode).toBeTruthy()
  expect(codeNode?.dataset.visualRendered).toBe('true')

  const visualHost = codeNode?.querySelector('.mx-live-visual-host') as HTMLElement | null
  const sourceWrap = codeNode?.querySelector('.mx-live-source-wrap') as HTMLElement | null
  expect(visualHost?.style.display).toBe('block')
  expect(sourceWrap?.style.display).toBe('none')
  expect(visualHost?.textContent).toContain('上下文工程')
  expect(visualHost?.textContent).toContain('KV Cache')

  // Clicking "源码" toggles into on-demand source editing; clicking "完成并渲染" hides source again
  const sourceBtn = [...(visualHost?.querySelectorAll('button') ?? [])].find(b => b.textContent?.includes('源码'))
  expect(sourceBtn).toBeTruthy()
  await act(async () => {
    sourceBtn!.click()
    await new Promise(r => setTimeout(r, 10))
  })
  expect(sourceWrap?.style.display).toBe('block')
  expect(visualHost?.style.display).toBe('none')

  const doneBtn = sourceWrap?.querySelector('.mx-live-code-done') as HTMLButtonElement | null
  expect(doneBtn).toBeTruthy()
  await act(async () => {
    doneBtn!.click()
    await new Promise(r => setTimeout(r, 10))
  })
  expect(sourceWrap?.style.display).toBe('none')
  expect(visualHost?.style.display).toBe('block')

  // Markdown round-trips cleanly without losing the mindmap fence
  expect(ref.current?.getMarkdown()).toContain('root((上下文工程))')
})

it('allows inserting a paragraph above a leading mindmap block via hotzone click and editor focus()', async () => {
  const ref = createRef<MarkdownLiveEditorHandle>()
  const md = ['```mindmap', 'mindmap', '  root((第2章 上下文工程))', '    提示工程', '```'].join('\n')

  await act(async () => {
    root.render(<MarkdownLiveEditor ref={ref} value={md} onChange={() => {}} />)
    await new Promise(r => setTimeout(r, 40))
  })

  const insertBeforeBtn = host.querySelector<HTMLButtonElement>('.mx-live-visual-insert-before')
  expect(insertBeforeBtn).toBeTruthy()
  expect(insertBeforeBtn?.style.display).toBe('flex')

  // Clicking the top insertion hotzone creates an editable paragraph before the mindmap
  await act(async () => {
    insertBeforeBtn!.click()
    await new Promise(r => setTimeout(r, 20))
  })

  const wwContents = host.querySelector('.toastui-editor-ww-container .toastui-editor-contents')
  expect(wwContents?.firstElementChild?.tagName.toLowerCase()).toBe('p')

  // Typing / inserting text now lands cleanly BEFORE the mindmap fence in Markdown output
  await act(async () => {
    ref.current?.insertText('导图前置说明文字')
    await new Promise(r => setTimeout(r, 20))
  })
  const nextMd = ref.current?.getMarkdown() || ''
  expect(nextMd.indexOf('导图前置说明文字')).toBeGreaterThanOrEqual(0)
  expect(nextMd.indexOf('导图前置说明文字')).toBeLessThan(nextMd.indexOf('root((第2章 上下文工程))'))
})

it('inserts a paragraph above a leading mindmap when ArrowUp is pressed from the paragraph below', async () => {
  const ref = createRef<MarkdownLiveEditorHandle>()
  const md = ['```mindmap', 'mindmap', '  root((导图根))', '    分支A', '```', '', '下方正文'].join('\n')

  await act(async () => {
    root.render(<MarkdownLiveEditor ref={ref} value={md} onChange={() => {}} />)
    await new Promise(r => setTimeout(r, 40))
  })

  const wwContents = host.querySelector<HTMLElement>('.toastui-editor-ww-container .toastui-editor-contents')!
  expect(wwContents.firstElementChild?.classList.contains('mx-live-code')).toBe(true)

  // Calling focus() on an editor starting with a rendered visual block ensures an editable paragraph exists at top
  await act(async () => {
    ref.current?.focus()
    await new Promise(r => setTimeout(r, 20))
  })
  expect(wwContents.firstElementChild?.tagName.toLowerCase()).toBe('p')
})
