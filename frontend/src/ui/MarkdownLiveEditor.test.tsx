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
  if (typeof document !== 'undefined' && !('elementFromPoint' in document)) {
    Object.defineProperty(document, 'elementFromPoint', {
      configurable: true,
      value: () => null,
    })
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

/**
 * Simulate real user typing into ProseMirror's contenteditable DOM:
 * inserts characters into the active paragraph text node so ProseMirror's
 * MutationObserver -> readDOMChange -> handleTextInput -> InputRule pipeline runs.
 */
async function typeIntoCurrentParagraph(container: HTMLElement, text: string) {
  for (const ch of text) {
    await act(async () => {
      const pm = container.querySelector<HTMLElement>('.toastui-editor-ww-container .ProseMirror')!
      const paragraphs = pm.querySelectorAll('p')
      const targetP = paragraphs[paragraphs.length - 1]
      expect(targetP).toBeTruthy()
      // Remove ProseMirror's trailing <br> if empty paragraph, then append text
      const existingText = Array.from(targetP.childNodes).find(n => n.nodeType === Node.TEXT_NODE) as Text | undefined
      let textNode: Text
      if (existingText) {
        existingText.appendData(ch)
        textNode = existingText
      } else {
        targetP.innerHTML = ''
        textNode = document.createTextNode(ch)
        targetP.appendChild(textNode)
      }
      const sel = window.getSelection()
      if (sel) {
        const range = document.createRange()
        range.setStart(textNode, textNode.data.length)
        range.collapse(true)
        sel.removeAllRanges()
        sel.addRange(range)
      }
      await new Promise(r => setTimeout(r, 15))
    })
  }
}

it('converts `- ` followed by `[ ] ` and `[x] ` into live task checkboxes with clean `- [ ]`/`- [x]` Markdown', async () => {
  const ref = createRef<MarkdownLiveEditorHandle>()
  const onChange = vi.fn()

  await act(async () => {
    root.render(<MarkdownLiveEditor ref={ref} value="" onChange={onChange} />)
    await new Promise(r => setTimeout(r, 20))
  })

  const pm = host.querySelector<HTMLElement>('.toastui-editor-ww-container .ProseMirror')!

  // Path A1: type `- ` -> bullet list item, then `[ ] ` -> unchecked task item, then text
  await typeIntoCurrentParagraph(host, '- ')
  expect(pm.querySelector('ul > li')).toBeTruthy()
  expect(pm.querySelector('li.task-list-item')).toBeNull()

  await typeIntoCurrentParagraph(host, '[ ] ')
  const uncheckedLi = pm.querySelector('li.task-list-item')
  expect(uncheckedLi).toBeTruthy()
  expect(uncheckedLi?.classList.contains('checked')).toBe(false)

  await typeIntoCurrentParagraph(host, '完成第二章复习')
  expect(ref.current?.getMarkdown().trim()).toBe('- [ ] 完成第二章复习')
  expect(onChange).toHaveBeenLastCalledWith('- [ ] 完成第二章复习')

  // Path A2: fresh editor, type `- ` then `[x] ` -> checked task item
  onChange.mockClear()
  await act(async () => {
    ref.current?.setMarkdown('')
    await new Promise(r => setTimeout(r, 20))
  })
  await typeIntoCurrentParagraph(host, '- [x] ')
  const checkedLi = pm.querySelector('li.task-list-item')
  expect(checkedLi).toBeTruthy()
  expect(checkedLi?.classList.contains('checked')).toBe(true)

  await typeIntoCurrentParagraph(host, '已完成复盘')
  expect(ref.current?.getMarkdown().trim()).toBe('- [x] 已完成复盘')

  // Path A3: `[] ` empty brackets shorthand inside bullet item
  await act(async () => {
    ref.current?.setMarkdown('')
    await new Promise(r => setTimeout(r, 20))
  })
  await typeIntoCurrentParagraph(host, '- [] 快速待办')
  expect(pm.querySelector('li.task-list-item:not(.checked)')).toBeTruthy()
  expect(ref.current?.getMarkdown().trim()).toBe('- [ ] 快速待办')
})

it('supports direct `- [ ] ` conversion from a plain paragraph (Path B) and pasting task list lines', async () => {
  const ref = createRef<MarkdownLiveEditorHandle>()
  const onChange = vi.fn()

  await act(async () => {
    root.render(<MarkdownLiveEditor ref={ref} value="- [ ]" onChange={onChange} />)
    await new Promise(r => setTimeout(r, 20))
  })

  const pm = host.querySelector<HTMLElement>('.toastui-editor-ww-container .ProseMirror')!
  // Initial `- [ ]` without trailing space rendered as plain paragraph text; typing Space triggers Path B
  await typeIntoCurrentParagraph(host, ' 补全任务')
  expect(pm.querySelector('li.task-list-item:not(.checked)')).toBeTruthy()
  expect(ref.current?.getMarkdown().trim()).toBe('- [ ] 补全任务')

  // Plain-text paste of multi-line GFM tasks
  await act(async () => {
    ref.current?.setMarkdown('')
    await new Promise(r => setTimeout(r, 20))
  })
  await act(async () => {
    const pasteEvent = new Event('paste', { bubbles: true, cancelable: true }) as ClipboardEvent
    Object.defineProperty(pasteEvent, 'clipboardData', {
      value: {
        files: [],
        getData: (type: string) => (type === 'text/plain' ? '- [ ] 粘贴项一\n- [x] 粘贴项二' : ''),
      },
    })
    pm.dispatchEvent(pasteEvent)
    await new Promise(r => setTimeout(r, 20))
  })
  const items = pm.querySelectorAll('li.task-list-item')
  expect(items.length).toBe(2)
  expect(items[0].classList.contains('checked')).toBe(false)
  expect(items[1].classList.contains('checked')).toBe(true)
  expect(ref.current?.getMarkdown().trim()).toBe('- [ ] 粘贴项一\n- [x] 粘贴项二')
})

it('toggles task checkbox state on click and syncs `- [ ]` <-> `- [x]` via onChange', async () => {
  const ref = createRef<MarkdownLiveEditorHandle>()
  const onChange = vi.fn()

  await act(async () => {
    root.render(<MarkdownLiveEditor ref={ref} value="- [ ] 待勾选任务" onChange={onChange} />)
    await new Promise(r => setTimeout(r, 20))
  })

  const pm = host.querySelector<HTMLElement>('.toastui-editor-ww-container .ProseMirror')!
  const li = pm.querySelector<HTMLLIElement>('li.task-list-item')!
  expect(li).toBeTruthy()
  expect(li.classList.contains('checked')).toBe(false)

  // Click in checkbox zone (left gutter of li.task-list-item)
  await act(async () => {
    const ev = new MouseEvent('mousedown', { bubbles: true, cancelable: true, button: 0, clientX: 8, clientY: 12 })
    Object.defineProperty(ev, 'offsetX', { value: 8 })
    Object.defineProperty(ev, 'offsetY', { value: 12 })
    li.dispatchEvent(ev)
    await new Promise(r => setTimeout(r, 20))
  })

  expect(pm.querySelector('li.task-list-item')?.classList.contains('checked')).toBe(true)
  expect(ref.current?.getMarkdown().trim()).toBe('- [x] 待勾选任务')
  expect(onChange).toHaveBeenCalledWith('- [x] 待勾选任务')

  // Click again to uncheck
  await act(async () => {
    const updatedLi = pm.querySelector<HTMLLIElement>('li.task-list-item')!
    const ev = new MouseEvent('mousedown', { bubbles: true, cancelable: true, button: 0, clientX: 8, clientY: 12 })
    Object.defineProperty(ev, 'offsetX', { value: 8 })
    Object.defineProperty(ev, 'offsetY', { value: 12 })
    updatedLi.dispatchEvent(ev)
    await new Promise(r => setTimeout(r, 20))
  })

  expect(pm.querySelector('li.task-list-item')?.classList.contains('checked')).toBe(false)
  expect(ref.current?.getMarkdown().trim()).toBe('- [ ] 待勾选任务')
  expect(onChange).toHaveBeenLastCalledWith('- [ ] 待勾选任务')
})

it('continues with a clean unchecked task on Enter from a checked task, and exits smoothly on empty Enter / start Backspace', async () => {
  const ref = createRef<MarkdownLiveEditorHandle>()

  await act(async () => {
    root.render(<MarkdownLiveEditor ref={ref} value="" onChange={() => {}} />)
    await new Promise(r => setTimeout(r, 20))
  })

  const pm = host.querySelector<HTMLElement>('.toastui-editor-ww-container .ProseMirror')!
  // Type a checked task item so ProseMirror's cursor sits naturally at the end of the text
  await typeIntoCurrentParagraph(host, '- [x] 已完成事项')
  expect(pm.querySelectorAll('li.task-list-item').length).toBe(1)
  expect(pm.querySelector('li.task-list-item')?.classList.contains('checked')).toBe(true)

  // Press Enter at end of checked task -> creates a NEW UNCHECKED task item!
  await act(async () => {
    pm.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', keyCode: 13, bubbles: true, cancelable: true }))
    await new Promise(r => setTimeout(r, 20))
  })

  const itemsAfterEnter = pm.querySelectorAll('li.task-list-item')
  expect(itemsAfterEnter.length).toBe(2)
  expect(itemsAfterEnter[0].classList.contains('checked')).toBe(true)
  expect(itemsAfterEnter[1].classList.contains('checked')).toBe(false)

  // Press Enter on the empty second task item -> exits task list cleanly into a plain paragraph
  await act(async () => {
    pm.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', keyCode: 13, bubbles: true, cancelable: true }))
    await new Promise(r => setTimeout(r, 20))
  })

  expect(pm.querySelectorAll('li.task-list-item').length).toBe(1)
  expect(pm.lastElementChild?.tagName.toLowerCase()).toBe('p')
  expect(ref.current?.getMarkdown().trim()).toBe('- [x] 已完成事项')

  // Backspace at the start of an empty task item exits cleanly to a plain paragraph (never gets stuck)
  await act(async () => {
    ref.current?.setMarkdown('')
    await new Promise(r => setTimeout(r, 20))
  })
  await typeIntoCurrentParagraph(host, '- [ ] ')
  expect(pm.querySelector('li.task-list-item')).toBeTruthy()
  await act(async () => {
    pm.dispatchEvent(new KeyboardEvent('keydown', { key: 'Backspace', keyCode: 8, bubbles: true, cancelable: true }))
    await new Promise(r => setTimeout(r, 20))
  })
  expect(pm.querySelector('li.task-list-item')).toBeNull()
  expect(pm.firstElementChild?.tagName.toLowerCase()).toBe('p')

  // Backspace at offset 0 of a non-empty task item exits cleanly to a plain paragraph while keeping text
  await typeIntoCurrentParagraph(host, '- [ ] 退格测试')
  expect(pm.querySelector('li.task-list-item')?.textContent).toBe('退格测试')
  await act(async () => {
    pm.tabIndex = 0
    pm.focus()
    // ProseMirror suppresses selectionchange updates for 50ms after focus
    await new Promise(r => setTimeout(r, 60))
    const p = pm.querySelector('li.task-list-item p')!
    const textNode = p.firstChild as Text
    const sel = window.getSelection()!
    const range = document.createRange()
    range.setStart(textNode, 0)
    range.collapse(true)
    sel.removeAllRanges()
    sel.addRange(range)
    document.dispatchEvent(new Event('selectionchange'))
    await new Promise(r => setTimeout(r, 20))
  })
  await act(async () => {
    pm.dispatchEvent(new KeyboardEvent('keydown', { key: 'Backspace', keyCode: 8, bubbles: true, cancelable: true }))
    await new Promise(r => setTimeout(r, 20))
  })

  expect(pm.querySelector('li.task-list-item')).toBeNull()
  expect(pm.querySelector('p')?.textContent).toBe('退格测试')
  expect(ref.current?.getMarkdown().trim()).toBe('退格测试')
})
