import { createRoot, type Root } from 'react-dom/client'
import { classifyVisualBlock, RichVisualBlock } from './RichVisualBlock'
import { isMindmapSource } from './MindmapCanvas'

/* ==========================================================================
   Obsidian Live-Preview Plugin for ToastUI / ProseMirror WYSIWYG
   - In-place visual rendering for Mermaid & Mindmap codeBlock nodes
     (hides raw source by default; reveals source ONLY when explicitly edited
     or newly created empty, and auto-renders on blur / selection exit)
   - Direct graphical MindmapCanvas editing writes straight back into the
     ProseMirror codeBlock node with full Undo/Redo support
   - Live Markdown input rules (# heading, > quote, - list, 1. list, --- hr,
     ```lang codeBlock, **bold**, *italic*, ~~strike~~, `code`)
   - Smart plain-text Markdown paste (fenced code/Mermaid blocks & GFM tables)
   - Live Callout blockquote decorations ([!NOTE], [!TIP], [!IMPORTANT], etc.)
   ========================================================================== */

interface ToastPluginContext {
  pmState: {
    Plugin: new (spec: Record<string, unknown>) => unknown
    TextSelection: {
      create: (doc: any, anchor: number, head?: number) => any
      near: ($pos: any, bias?: number) => any
    }
  }
  pmView: {
    Decoration: {
      node: (from: number, to: number, attrs: Record<string, string>) => unknown
    }
    DecorationSet: {
      create: (doc: any, decorations: unknown[]) => unknown
    }
  }
  pmRules: {
    InputRule: new (
      match: RegExp,
      handler: (state: any, match: RegExpMatchArray, start: number, end: number) => any,
    ) => unknown
    inputRules: (config: { rules: unknown[] }) => unknown
  }
}

export interface ObsidianLivePluginOptions {
  getResolveImageSrc?: () => ((src: string) => string) | undefined
}

const CALLOUT_PREFIX_RE = /^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\](?:\s|$)/i
const FENCE_OPEN_RE = /^```([a-zA-Z0-9_-]*)\s*$/
const FENCED_PASTE_RE = /^\s*(?:`{3,}|~{3,})([a-zA-Z0-9_-]*)[^\r\n]*\r?\n([\s\S]*?)\r?\n(?:`{3,}|~{3,})\s*$/
const HR_LINE_RE = /^(?:---|___|\*\*\*)$/

function parseGfmTablePaste(text: string): { headers: string[]; rows: string[][] } | null {
  const lines = text
    .trim()
    .split(/\r?\n/)
    .map(l => l.trim())
    .filter(Boolean)
  if (lines.length < 2) return null
  if (!lines[0].includes('|') || !lines[1].includes('|')) return null

  const splitRow = (line: string): string[] => {
    const trimmed = line.replace(/^\|/, '').replace(/\|$/, '')
    return trimmed.split('|').map(cell => cell.trim())
  }

  const sepCells = splitRow(lines[1])
  if (sepCells.length === 0 || !sepCells.every(c => /^:?-{3,}:?$/.test(c))) {
    return null
  }

  const headers = splitRow(lines[0])
  if (headers.length === 0) return null

  const rows: string[][] = []
  for (let i = 2; i < lines.length; i++) {
    if (!lines[i].includes('|')) return null
    const cells = splitRow(lines[i])
    while (cells.length < headers.length) cells.push('')
    rows.push(cells.slice(0, headers.length))
  }
  return { headers, rows }
}

function buildTableNode(schema: any, parsed: { headers: string[]; rows: string[][] }) {
  const { table, tableHead, tableBody, tableRow, tableHeadCell, tableBodyCell, paragraph } = schema.nodes
  if (!table || !tableHead || !tableBody || !tableRow || !tableHeadCell || !tableBodyCell || !paragraph) {
    return null
  }
  const makePara = (txt: string) => (txt ? paragraph.create(null, schema.text(txt)) : paragraph.create())
  const headRow = tableRow.create(
    null,
    parsed.headers.map(h => tableHeadCell.create(null, makePara(h))),
  )
  const bodyRows = (parsed.rows.length > 0 ? parsed.rows : [parsed.headers.map(() => '')]).map(row =>
    tableRow.create(
      null,
      row.map(cell => tableBodyCell.create(null, makePara(cell))),
    ),
  )
  return table.create(null, [
    tableHead.create(null, [headRow]),
    tableBody.create(null, bodyRows),
  ])
}

class VisualCodeBlockNodeView {
  dom: HTMLDivElement
  contentDOM: HTMLElement
  private node: any
  private view: any
  private getPos: () => number | undefined
  private pmState: ToastPluginContext['pmState']
  private getResolveImageSrc?: () => ((src: string) => string) | undefined
  private registry: Set<VisualCodeBlockNodeView>

  private visualHost: HTMLDivElement
  private sourceWrap: HTMLDivElement
  private headerBar: HTMLDivElement
  private langInput: HTMLInputElement
  private renderDoneBtn: HTMLButtonElement
  private copyBtn: HTMLButtonElement
  private reactRoot: Root | null = null
  private lastVisualKey = ''
  private editingSource = false
  private destroyed = false
  private copyTimer: number | null = null

  constructor(
    node: any,
    view: any,
    getPos: () => number | undefined,
    pmState: ToastPluginContext['pmState'],
    registry: Set<VisualCodeBlockNodeView>,
    getResolveImageSrc?: () => ((src: string) => string) | undefined,
  ) {
    this.node = node
    this.view = view
    this.getPos = getPos
    this.pmState = pmState
    this.registry = registry
    this.getResolveImageSrc = getResolveImageSrc

    // Outer container
    this.dom = document.createElement('div')
    this.dom.className = 'mx-live-code toastui-editor-ww-code-block'

    // Rendered visual widget host (isolated from ProseMirror)
    this.visualHost = document.createElement('div')
    this.visualHost.className = 'mx-live-visual-host'
    this.visualHost.setAttribute('contenteditable', 'false')

    // Source code wrapper (header + ProseMirror contentDOM)
    this.sourceWrap = document.createElement('div')
    this.sourceWrap.className = 'mx-live-source-wrap'

    this.headerBar = document.createElement('div')
    this.headerBar.className = 'mx-live-code-bar'
    this.headerBar.setAttribute('contenteditable', 'false')

    this.langInput = document.createElement('input')
    this.langInput.type = 'text'
    this.langInput.className = 'mx-live-code-lang'
    this.langInput.placeholder = 'code'
    this.langInput.setAttribute('aria-label', '代码块语言')
    this.langInput.spellcheck = false
    this.langInput.value = this.getLang()
    this.langInput.addEventListener('blur', this.commitLanguage)
    this.langInput.addEventListener('keydown', this.handleLangKeydown)

    const rightActions = document.createElement('div')
    rightActions.className = 'mx-live-code-actions'

    this.renderDoneBtn = document.createElement('button')
    this.renderDoneBtn.type = 'button'
    this.renderDoneBtn.className = 'mx-live-code-done'
    this.renderDoneBtn.textContent = '完成并渲染'
    this.renderDoneBtn.addEventListener('mousedown', e => {
      e.preventDefault()
      e.stopPropagation()
    })
    this.renderDoneBtn.addEventListener('click', e => {
      e.preventDefault()
      e.stopPropagation()
      this.finishSourceEditing(true)
    })

    this.copyBtn = document.createElement('button')
    this.copyBtn.type = 'button'
    this.copyBtn.className = 'mx-live-code-copy'
    this.copyBtn.textContent = '复制'
    this.copyBtn.addEventListener('mousedown', e => {
      e.preventDefault()
      e.stopPropagation()
    })
    this.copyBtn.addEventListener('click', e => {
      e.preventDefault()
      e.stopPropagation()
      void navigator.clipboard?.writeText(this.node.textContent || '').then(() => {
        if (this.destroyed) return
        this.copyBtn.textContent = '已复制'
        this.copyBtn.dataset.copied = 'true'
        if (this.copyTimer) window.clearTimeout(this.copyTimer)
        this.copyTimer = window.setTimeout(() => {
          if (this.destroyed) return
          this.copyBtn.textContent = '复制'
          delete this.copyBtn.dataset.copied
          this.copyTimer = null
        }, 1400)
      })
    })

    rightActions.appendChild(this.renderDoneBtn)
    rightActions.appendChild(this.copyBtn)
    this.headerBar.appendChild(this.langInput)
    this.headerBar.appendChild(rightActions)

    const pre = document.createElement('pre')
    const code = document.createElement('code')
    const lang = this.getLang()
    if (lang) code.setAttribute('data-language', lang)
    pre.appendChild(code)

    this.sourceWrap.appendChild(this.headerBar)
    this.sourceWrap.appendChild(pre)

    this.dom.appendChild(this.visualHost)
    this.dom.appendChild(this.sourceWrap)

    this.contentDOM = code

    // Start in source edit mode ONLY when the block is empty (e.g. just typed ```mermaid)
    const visual = this.classify()
    this.editingSource = Boolean(visual && !this.node.textContent.trim())

    this.registry.add(this)
    this.syncDisplay()
  }

  getNodePos(): number | undefined {
    return this.getPos()
  }

  private getLang(): string {
    return String(this.node.attrs?.language || '').trim().toLowerCase()
  }

  private classify() {
    const lang = this.getLang()
    const text = String(this.node.textContent || '')
    const hit = classifyVisualBlock(lang, text)
    if (hit && hit.kind === 'mermaid') return hit
    return null
  }

  private commitLanguage = () => {
    if (this.destroyed) return
    const nextLang = this.langInput.value.trim().toLowerCase()
    if (nextLang === this.getLang()) return
    const pos = this.getPos()
    if (typeof pos !== 'number') return
    const tr = this.view.state.tr.setNodeMarkup(pos, null, {
      ...this.node.attrs,
      language: nextLang || null,
    })
    this.view.dispatch(tr)
  }

  private handleLangKeydown = (e: KeyboardEvent) => {
    if (e.key === 'Enter') {
      e.preventDefault()
      this.langInput.blur()
      this.commitLanguage()
    }
  }

  enterSourceEditing = () => {
    if (this.destroyed) return
    this.editingSource = true
    this.syncDisplay()
    const pos = this.getPos()
    if (typeof pos === 'number') {
      try {
        const targetPos = Math.min(pos + 1 + this.node.content.size, this.view.state.doc.content.size)
        const tr = this.view.state.tr.setSelection(
          this.pmState.TextSelection.create(this.view.state.doc, targetPos),
        )
        this.view.dispatch(tr)
        this.view.focus()
      } catch {
        // Fallback focus
        this.view.focus()
      }
    }
  }

  finishSourceEditing = (moveCursorAfter = false) => {
    if (this.destroyed) return
    if (!this.classify() || !this.node.textContent.trim()) return
    this.editingSource = false
    this.syncDisplay()
    if (moveCursorAfter) {
      const pos = this.getPos()
      if (typeof pos === 'number') {
        try {
          const afterPos = pos + this.node.nodeSize
          const { state } = this.view
          if (afterPos >= state.doc.content.size && state.schema.nodes.paragraph) {
            const tr = state.tr.insert(afterPos, state.schema.nodes.paragraph.create())
            tr.setSelection(this.pmState.TextSelection.near(tr.doc.resolve(afterPos + 1)))
            this.view.dispatch(tr)
          } else {
            const tr = state.tr.setSelection(
              this.pmState.TextSelection.near(state.doc.resolve(Math.min(afterPos, state.doc.content.size)), 1),
            )
            this.view.dispatch(tr)
          }
          this.view.focus()
        } catch {
          // Ignore selection boundary errors
        }
      }
    }
  }

  syncSelectionOutside(selectionFrom: number, selectionTo: number) {
    if (this.destroyed || !this.editingSource) return
    if (!this.classify() || !this.node.textContent.trim()) return
    // Keep source editor open while the user is editing the language input
    if (document.activeElement === this.langInput) return
    const pos = this.getPos()
    if (typeof pos !== 'number') return
    const inside = selectionFrom >= pos && selectionTo <= pos + this.node.nodeSize
    if (!inside) {
      this.editingSource = false
      this.syncDisplay()
    }
  }

  collapseOnBlurIfOutside() {
    if (this.destroyed || !this.editingSource) return
    if (!this.classify() || !this.node.textContent.trim()) return
    const active = document.activeElement
    if (active && this.sourceWrap.contains(active)) return
    this.editingSource = false
    this.syncDisplay()
  }

  private replaceNodeText = (nextCode: string) => {
    if (this.destroyed) return
    const pos = this.getPos()
    if (typeof pos !== 'number') return
    const current = this.view.state.doc.nodeAt(pos)
    if (!current || current.type !== this.node.type) return
    if (current.textContent === nextCode) return
    const { tr, schema } = this.view.state
    const from = pos + 1
    const to = pos + 1 + current.content.size
    if (nextCode) {
      tr.replaceWith(from, to, schema.text(nextCode))
    } else {
      tr.delete(from, to)
    }
    this.view.dispatch(tr)
  }

  private syncDisplay() {
    if (this.destroyed) return
    const lang = this.getLang()
    const text = String(this.node.textContent || '')
    const visual = this.classify()

    const nextDomLang = lang || 'text'
    if (this.dom.getAttribute('data-language') !== nextDomLang) {
      this.dom.setAttribute('data-language', nextDomLang)
    }
    if (lang) {
      if (this.contentDOM.getAttribute('data-language') !== lang) {
        this.contentDOM.setAttribute('data-language', lang)
      }
    } else if (this.contentDOM.hasAttribute('data-language')) {
      this.contentDOM.removeAttribute('data-language')
    }

    if (document.activeElement !== this.langInput && this.langInput.value !== lang) {
      this.langInput.value = lang
    }

    const showRenderedVisual = Boolean(visual && !this.editingSource && text.trim().length > 0)
    this.dom.dataset.visual = visual ? 'true' : 'false'
    this.dom.dataset.visualRendered = showRenderedVisual ? 'true' : 'false'
    this.renderDoneBtn.style.display = visual && this.editingSource && text.trim().length > 0 ? 'inline-flex' : 'none'

    if (showRenderedVisual && visual) {
      this.sourceWrap.style.display = 'none'
      this.visualHost.style.display = 'block'
      this.renderVisualWidget(lang, text)
    } else {
      this.visualHost.style.display = 'none'
      this.sourceWrap.style.display = 'block'
    }
  }

  private renderVisualWidget(lang: string, code: string) {
    const key = `${lang}\0${code}`
    if (this.reactRoot && this.lastVisualKey === key) return
    this.lastVisualKey = key

    if (!this.reactRoot) {
      this.reactRoot = createRoot(this.visualHost)
    }

    const isMindmap = isMindmapSource(lang, code)
    const resolveImageSrc = this.getResolveImageSrc?.()

    this.reactRoot.render(
      <RichVisualBlock
        lang={lang || 'mermaid'}
        code={code}
        kind="mermaid"
        autoPreview
        embeddedInEditor
        externalEditing={isMindmap}
        resolveImageSrc={resolveImageSrc}
        onRequestSourceEdit={this.enterSourceEditing}
        onDraftCodeChange={this.replaceNodeText}
      >
        <pre>{code}</pre>
      </RichVisualBlock>,
    )
  }

  update(nextNode: any): boolean {
    if (nextNode.type !== this.node.type) return false
    const prevLang = this.getLang()
    this.node = nextNode
    const nextLang = this.getLang()
    // If user just changed a code block's language to mermaid/mindmap with non-empty text, render immediately
    if (prevLang !== nextLang && this.classify() && this.node.textContent.trim()) {
      this.editingSource = false
    }
    this.syncDisplay()
    return true
  }

  stopEvent(event: Event): boolean {
    const target = event.target as Node | null
    if (!target) return false
    if (this.visualHost.contains(target)) return true
    if (this.headerBar.contains(target)) return true
    return false
  }

  ignoreMutation(mutation: { target: Node; type?: string }): boolean {
    if (mutation.type === 'selection') return false
    if (mutation.type === 'attributes') return true
    if (!this.contentDOM.contains(mutation.target)) return true
    return false
  }

  destroy() {
    this.destroyed = true
    this.registry.delete(this)
    if (this.copyTimer) {
      window.clearTimeout(this.copyTimer)
      this.copyTimer = null
    }
    const rootToUnmount = this.reactRoot
    this.reactRoot = null
    if (rootToUnmount) {
      queueMicrotask(() => {
        try {
          rootToUnmount.unmount()
        } catch {
          // Ignore unmount race during teardown
        }
      })
    }
  }
}

function createMarkdownInputRulesPlugin(context: ToastPluginContext) {
  const { InputRule, inputRules } = context.pmRules
  const { TextSelection } = context.pmState
  const rules: unknown[] = []

  // 1. Headings: `# ` .. `###### `
  rules.push(
    new InputRule(/^(#{1,6})\s$/, (state: any, match: RegExpMatchArray, start: number, end: number) => {
      const { schema } = state
      const headingType = schema.nodes.heading
      if (!headingType) return null
      const $start = state.doc.resolve(start)
      if ($start.parent.type.name !== 'paragraph') return null
      const level = match[1].length
      return state.tr
        .delete(start, end)
        .setBlockType(start, start, headingType, { level })
    }),
  )

  // 2. Blockquote: `> `
  rules.push(
    new InputRule(/^>\s$/, (state: any, _match: RegExpMatchArray, start: number, end: number) => {
      const { schema } = state
      const bqType = schema.nodes.blockQuote
      if (!bqType) return null
      const $start = state.doc.resolve(start)
      if ($start.parent.type.name !== 'paragraph') return null
      const tr = state.tr.delete(start, end)
      const range = tr.doc.resolve(start).blockRange()
      if (!range) return null
      try {
        return tr.wrap(range, [{ type: bqType }])
      } catch {
        return null
      }
    }),
  )

  // 3. Bullet list: `- ` / `* ` / `+ `
  rules.push(
    new InputRule(/^([-*+])\s$/, (state: any, _match: RegExpMatchArray, start: number, end: number) => {
      const { schema } = state
      const listType = schema.nodes.bulletList
      const itemType = schema.nodes.listItem
      if (!listType || !itemType) return null
      const $start = state.doc.resolve(start)
      if ($start.parent.type.name !== 'paragraph') return null
      const tr = state.tr.delete(start, end)
      const range = tr.doc.resolve(start).blockRange()
      if (!range) return null
      try {
        return tr.wrap(range, [{ type: listType }, { type: itemType }])
      } catch {
        return null
      }
    }),
  )

  // 4. Ordered list: `1. `
  rules.push(
    new InputRule(/^(\d+)\.\s$/, (state: any, match: RegExpMatchArray, start: number, end: number) => {
      const { schema } = state
      const listType = schema.nodes.orderedList
      const itemType = schema.nodes.listItem
      if (!listType || !itemType) return null
      const $start = state.doc.resolve(start)
      if ($start.parent.type.name !== 'paragraph') return null
      const tr = state.tr.delete(start, end)
      const range = tr.doc.resolve(start).blockRange()
      if (!range) return null
      const startNum = Number(match[1]) || 1
      try {
        return tr.wrap(range, [{ type: listType, attrs: { start: startNum } }, { type: itemType }])
      } catch {
        return null
      }
    }),
  )

  // 5. Horizontal rule: `--- ` / `*** ` / `___ `
  rules.push(
    new InputRule(/^(?:---|___|\*\*\*)\s$/, (state: any, _match: RegExpMatchArray, start: number, _end: number) => {
      const { schema } = state
      const hrType = schema.nodes.thematicBreak
      const pType = schema.nodes.paragraph
      if (!hrType || !pType) return null
      const $start = state.doc.resolve(start)
      if ($start.parent.type.name !== 'paragraph') return null
      const from = $start.before()
      const to = $start.after()
      const tr = state.tr.replaceWith(from, to, [hrType.create(), pType.create()])
      tr.setSelection(TextSelection.near(tr.doc.resolve(from + 2)))
      return tr
    }),
  )

  // 6. Code / Mermaid / Mindmap block: ```lang + Space
  rules.push(
    new InputRule(/^```([a-zA-Z0-9_-]*)\s$/, (state: any, match: RegExpMatchArray, start: number, end: number) => {
      const { schema } = state
      const cbType = schema.nodes.codeBlock
      if (!cbType) return null
      const $start = state.doc.resolve(start)
      if ($start.parent.type.name !== 'paragraph') return null
      const language = (match[1] || '').trim().toLowerCase() || null
      return state.tr
        .delete(start, end)
        .setBlockType(start, start, cbType, { language })
    }),
  )

  // Inline mark helper
  const addInlineMarkRule = (regex: RegExp, markName: string, prefixGroup = false) => {
    rules.push(
      new InputRule(regex, (state: any, match: RegExpMatchArray, start: number, end: number) => {
        const { schema } = state
        const markType = schema.marks[markName]
        if (!markType) return null
        const $start = state.doc.resolve(start)
        if ($start.parent.type.spec.code) return null
        const prefix = prefixGroup ? (match[1] || '') : ''
        const inner = prefixGroup ? match[2] : match[1]
        if (!inner || !inner.trim()) return null
        const markStart = start + prefix.length
        const tr = state.tr.replaceWith(markStart, end, schema.text(inner, [markType.create()]))
        tr.removeStoredMark(markType)
        return tr
      }),
    )
  }

  addInlineMarkRule(/\*\*([^*\n]+)\*\*$/, 'strong')
  addInlineMarkRule(/~~([^~\n]+)~~$/, 'strike')
  addInlineMarkRule(/`([^`\n]+)`$/, 'code')
  addInlineMarkRule(/(^|[^*])\*([^*\n]+)\*$/, 'emph', true)

  return inputRules({ rules })
}

export function createObsidianLivePlugin(options: ObsidianLivePluginOptions = {}) {
  return (context: ToastPluginContext) => {
    const activeViews = new Set<VisualCodeBlockNodeView>()
    const { Plugin, TextSelection } = context.pmState
    const { Decoration, DecorationSet } = context.pmView

    const liveBehaviorPlugin = new Plugin({
      view() {
        return {
          update(view: any) {
            const { from, to } = view.state.selection
            activeViews.forEach(nv => nv.syncSelectionOutside(from, to))
          },
        }
      },
      props: {
        // Live GitHub / Apple Callout styling for `> [!NOTE]`, `[!TIP]`, etc.
        decorations(state: any) {
          const decos: unknown[] = []
          state.doc.descendants((node: any, pos: number) => {
            if (node.type.name === 'blockQuote' && node.firstChild) {
              const firstText = String(node.firstChild.textContent || '').trimStart()
              const match = CALLOUT_PREFIX_RE.exec(firstText)
              if (match) {
                decos.push(
                  Decoration.node(pos, pos + node.nodeSize, {
                    'data-callout': match[1].toLowerCase(),
                  }),
                )
              }
            }
          })
          return decos.length ? DecorationSet.create(state.doc, decos) : null
        },

        // Enter key triggers for ```mermaid / ```mindmap / --- and Mod+Enter to render diagram
        handleKeyDown(view: any, event: KeyboardEvent) {
          if (event.isComposing) return false

          if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) {
            const { $from } = view.state.selection
            if ($from.parent.type.name === 'codeBlock') {
              const blockPos = $from.before()
              for (const nv of activeViews) {
                if (nv.getNodePos() === blockPos) {
                  event.preventDefault()
                  nv.finishSourceEditing(true)
                  return true
                }
              }
            }
            return false
          }

          if (event.key !== 'Enter' || event.shiftKey || event.metaKey || event.ctrlKey || event.altKey) {
            return false
          }

          const { state } = view
          const { $from, empty } = state.selection
          if (!empty || $from.parent.type.name !== 'paragraph') return false

          const lineText = $from.parent.textContent
          const fenceMatch = FENCE_OPEN_RE.exec(lineText)
          if (fenceMatch && state.schema.nodes.codeBlock) {
            event.preventDefault()
            const language = (fenceMatch[1] || '').trim().toLowerCase() || null
            const from = $from.before()
            const to = $from.after()
            const tr = state.tr.replaceWith(from, to, state.schema.nodes.codeBlock.create({ language }))
            tr.setSelection(TextSelection.create(tr.doc, from + 1))
            view.dispatch(tr)
            return true
          }

          if (HR_LINE_RE.test(lineText.trim()) && state.schema.nodes.thematicBreak && state.schema.nodes.paragraph) {
            event.preventDefault()
            const from = $from.before()
            const to = $from.after()
            const tr = state.tr.replaceWith(from, to, [
              state.schema.nodes.thematicBreak.create(),
              state.schema.nodes.paragraph.create(),
            ])
            tr.setSelection(TextSelection.near(tr.doc.resolve(from + 2)))
            view.dispatch(tr)
            return true
          }

          return false
        },

        handleDOMEvents: {
          blur() {
            window.setTimeout(() => {
              activeViews.forEach(nv => nv.collapseOnBlurIfOutside())
            }, 120)
            return false
          },
        },

        // Smart plain-text Markdown paste: fenced code/Mermaid blocks & GFM tables render immediately
        handlePaste(view: any, event: ClipboardEvent) {
          const clip = event.clipboardData
          if (!clip) return false
          if (clip.files && clip.files.length > 0) return false
          const html = clip.getData('text/html')
          if (html && html.trim()) return false
          const text = clip.getData('text/plain')
          if (!text || !text.trim()) return false

          const { state } = view
          const { $from } = state.selection
          if ($from.parent.type.name === 'codeBlock') return false

          // 1. Pasted fenced code / Mermaid / Mindmap block
          const fenced = FENCED_PASTE_RE.exec(text)
          if (fenced && state.schema.nodes.codeBlock) {
            const language = (fenced[1] || '').trim().toLowerCase() || null
            const body = fenced[2].replace(/\r\n/g, '\n')
            const cb = state.schema.nodes.codeBlock.create(
              { language },
              body ? state.schema.text(body) : undefined,
            )
            const tr = state.tr.replaceSelectionWith(cb, false)
            if (state.schema.nodes.paragraph && tr.selection.to >= tr.doc.content.size - 1) {
              const after = Math.min(tr.selection.to, tr.doc.content.size)
              tr.insert(after, state.schema.nodes.paragraph.create())
              try {
                tr.setSelection(TextSelection.near(tr.doc.resolve(Math.min(after + 1, tr.doc.content.size))))
              } catch {
                // Keep default selection
              }
            }
            view.dispatch(tr.scrollIntoView())
            return true
          }

          // 2. Pasted GFM Markdown table
          const parsedTable = parseGfmTablePaste(text)
          if (parsedTable) {
            const tableNode = buildTableNode(state.schema, parsedTable)
            if (tableNode) {
              const tr = state.tr.replaceSelectionWith(tableNode, false)
              view.dispatch(tr.scrollIntoView())
              return true
            }
          }

          return false
        },
      },
    })

    return {
      wysiwygPlugins: [
        () => createMarkdownInputRulesPlugin(context),
        () => liveBehaviorPlugin,
      ],
      wysiwygNodeViews: {
        codeBlock: (node: any, view: any, getPos: () => number) =>
          new VisualCodeBlockNodeView(
            node,
            view,
            getPos,
            context.pmState,
            activeViews,
            options.getResolveImageSrc,
          ),
      },
    }
  }
}
