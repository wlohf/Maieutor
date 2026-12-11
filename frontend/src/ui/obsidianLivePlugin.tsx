import { createRoot, type Root } from 'react-dom/client'
import { tr } from '../i18n'
import { clearChatBlockDragState, readChatBlockDragData, type ChatDraggableBlock } from '../lib/chatBlockDrag'
import { FigureExplainBlock } from './FigureExplainBlock'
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

export interface ObsidianLiveHelpers {
  ensureEditableFocus: () => boolean
  insertMarkdownBlock: (markdown: string, coords?: { left: number; top: number }) => boolean
}

export interface ObsidianLivePluginOptions {
  getResolveImageSrc?: () => ((src: string) => string) | undefined
  onRegisterHelpers?: (helpers: ObsidianLiveHelpers | null) => void
  onBlockDropped?: (block: ChatDraggableBlock) => void
}

const FIGURE_EXPLAIN_LANGS = new Set(['figure-explain', 'image-breakdown'])
const CALLOUT_PREFIX_RE = /^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\](?:\s|$)/i
const FENCE_OPEN_RE = /^```([a-zA-Z0-9_-]*)\s*$/
const FENCED_PASTE_RE = /^\s*(?:`{3,}|~{3,})([a-zA-Z0-9_-]*)[^\r\n]*\r?\n([\s\S]*?)\r?\n(?:`{3,}|~{3,})\s*$/
const IMAGE_LINE_RE = /^!\[([^\]]*)\]\(([^)\s]+)(?:\s+"[^"]*")?\)\s*$/
const HEADING_LINE_RE = /^(#{1,6})\s+(.+)$/
const BULLET_LINE_RE = /^[-*+]\s+(.*)$/
const ORDERED_LINE_RE = /^\d+[.)]\s+(.*)$/
const HR_LINE_RE = /^(?:---|___|\*\*\*)$/
const TASK_LIST_PASTE_LINE_RE = /^[-*+]\s+\[([ xX]?)\]\s*(.*)$/

function findEnclosingListItem($pos: any): { depth: number; pos: number; node: any } | null {
  for (let d = $pos.depth; d >= 1; d--) {
    const node = $pos.node(d)
    if (node.type.name === 'listItem') {
      return { depth: d, pos: $pos.before(d), node }
    }
  }
  return null
}

function getBulletListItemContext($pos: any) {
  if ($pos.depth < 3) return null
  if ($pos.parent.type.name !== 'paragraph') return null
  if ($pos.index(-1) !== 0) return null
  const listItem = $pos.node(-1)
  const list = $pos.node(-2)
  if (listItem.type.name !== 'listItem' || list.type.name !== 'bulletList') return null
  return {
    listItem,
    listItemPos: $pos.before(-1),
    list,
    listPos: $pos.before(-2),
  }
}

function parseTaskListPaste(text: string): Array<{ checked: boolean; text: string }> | null {
  if (text.includes('<!--')) return null
  const lines = text
    .replace(/\r\n/g, '\n')
    .split('\n')
    .map(l => l.trim())
    .filter(Boolean)
  if (lines.length === 0) return null
  const items: Array<{ checked: boolean; text: string }> = []
  for (const line of lines) {
    const m = TASK_LIST_PASTE_LINE_RE.exec(line)
    if (!m) return null
    items.push({
      checked: (m[1] || '').toLowerCase() === 'x',
      text: m[2] || '',
    })
  }
  return items
}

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

  private insertBeforeBar: HTMLButtonElement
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

    // Quiet top insertion hotzone so users can always place a cursor above rendered visual blocks
    this.insertBeforeBar = document.createElement('button')
    this.insertBeforeBar.type = 'button'
    this.insertBeforeBar.className = 'mx-live-visual-insert-before'
    this.insertBeforeBar.setAttribute('contenteditable', 'false')
    this.insertBeforeBar.setAttribute('aria-label', tr('在导图上方插入文字'))
    this.insertBeforeBar.title = tr('在上方输入文字')
    const leftLine = document.createElement('span')
    leftLine.className = 'mx-live-visual-insert-line'
    leftLine.setAttribute('aria-hidden', 'true')
    const insertLabel = document.createElement('span')
    insertLabel.className = 'mx-live-visual-insert-label'
    insertLabel.textContent = tr('+ 在上方输入文字')
    const rightLine = document.createElement('span')
    rightLine.className = 'mx-live-visual-insert-line'
    rightLine.setAttribute('aria-hidden', 'true')
    this.insertBeforeBar.appendChild(leftLine)
    this.insertBeforeBar.appendChild(insertLabel)
    this.insertBeforeBar.appendChild(rightLine)
    this.insertBeforeBar.addEventListener('mousedown', e => {
      e.preventDefault()
      e.stopPropagation()
      const pos = this.getPos()
      if (typeof pos === 'number') {
        focusOrInsertParagraphBefore(this.view, this.pmState, pos, this.registry)
      }
    })
    this.insertBeforeBar.addEventListener('click', e => {
      e.preventDefault()
      e.stopPropagation()
      const pos = this.getPos()
      if (typeof pos === 'number') {
        focusOrInsertParagraphBefore(this.view, this.pmState, pos, this.registry)
      }
    })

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

    this.dom.appendChild(this.insertBeforeBar)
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

  isVisualRendered(): boolean {
    return Boolean(this.classify() && !this.editingSource && String(this.node.textContent || '').trim().length > 0)
  }

  private getLang(): string {
    return String(this.node.attrs?.language || '').trim().toLowerCase()
  }

  private classify(): { kind: 'mermaid' | 'html' | 'figure-explain'; autoPreview: boolean } | null {
    const lang = this.getLang()
    const text = String(this.node.textContent || '')
    if (FIGURE_EXPLAIN_LANGS.has(lang) && text.trim()) {
      return { kind: 'figure-explain', autoPreview: true }
    }
    const hit = classifyVisualBlock(lang, text)
    if (hit) return hit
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
      this.insertBeforeBar.style.display = 'flex'
      this.sourceWrap.style.display = 'none'
      this.visualHost.style.display = 'block'
      this.renderVisualWidget(lang, text)
    } else {
      this.insertBeforeBar.style.display = 'none'
      this.visualHost.style.display = 'none'
      this.sourceWrap.style.display = 'block'
    }
  }

  private renderVisualWidget(lang: string, code: string) {
    const visual = this.classify()
    if (!visual) return
    const key = `${visual.kind}\0${lang}\0${code}`
    if (this.reactRoot && this.lastVisualKey === key) return
    this.lastVisualKey = key

    if (!this.reactRoot) {
      this.reactRoot = createRoot(this.visualHost)
    }

    const resolveImageSrc = this.getResolveImageSrc?.()
    if (visual.kind === 'figure-explain') {
      this.reactRoot.render(
        <div className="mx-live-figure-wrap">
          <div className="mx-live-figure-bar">
            <span>{tr('图片拆解')}</span>
            <button type="button" className="mx-live-figure-edit" onClick={this.enterSourceEditing}>
              {tr('源码')}
            </button>
          </div>
          <FigureExplainBlock code={code} embeddedInEditor resolveImageSrc={resolveImageSrc} />
        </div>,
      )
      return
    }

    const isMindmap = visual.kind === 'mermaid' && isMindmapSource(lang, code)

    this.reactRoot.render(
      <RichVisualBlock
        lang={lang || (visual.kind === 'html' ? 'visual-html' : 'mermaid')}
        code={code}
        kind={visual.kind}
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
    if (this.insertBeforeBar.contains(target)) return true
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

  // 3a. Task list inside an existing bullet list item: `[ ] ` / `[x] ` / `[X] ` / `[] `
  //     (Primary live-typing flow: user types `- ` which turns into bulletList > listItem, then types `[ ] `)
  rules.push(
    new InputRule(/^\[([ xX]?)\]\s$/, (state: any, match: RegExpMatchArray, start: number, end: number) => {
      const $start = state.doc.resolve(start)
      if ($start.parentOffset !== 0) return null
      const ctx = getBulletListItemContext($start)
      if (!ctx || ctx.listItem.attrs?.task) return null
      const checked = (match[1] || '').toLowerCase() === 'x'
      return state.tr
        .delete(start, end)
        .setNodeMarkup(ctx.listItemPos, null, {
          ...ctx.listItem.attrs,
          task: true,
          checked,
        })
    }),
  )

  // 3b. Direct task list in a paragraph (or pasted prefix): `- [ ] ` / `- [x] ` / `* [X] ` / `+ [] `
  rules.push(
    new InputRule(/^([-*+])\s+\[([ xX]?)\]\s$/, (state: any, match: RegExpMatchArray, start: number, end: number) => {
      const { schema } = state
      const listType = schema.nodes.bulletList
      const itemType = schema.nodes.listItem
      if (!listType || !itemType) return null
      const $start = state.doc.resolve(start)
      if ($start.parent.type.name !== 'paragraph' || $start.parentOffset !== 0) return null
      const checked = (match[2] || '').toLowerCase() === 'x'

      // If already inside a non-task bullet list item, upgrade in-place instead of nesting
      const ctx = getBulletListItemContext($start)
      if (ctx) {
        if (ctx.listItem.attrs?.task) return null
        return state.tr
          .delete(start, end)
          .setNodeMarkup(ctx.listItemPos, null, {
            ...ctx.listItem.attrs,
            task: true,
            checked,
          })
      }

      const tr = state.tr.delete(start, end)
      const range = tr.doc.resolve(start).blockRange()
      if (!range) return null
      try {
        return tr.wrap(range, [
          { type: listType },
          { type: itemType, attrs: { task: true, checked } },
        ])
      } catch {
        return null
      }
    }),
  )

  // 3c. Bullet list: `- ` / `* ` / `+ `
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
        return tr.wrap(range, [{ type: listType, attrs: { order: startNum } }, { type: itemType }])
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

function findRenderedViewAtPos(
  registry: Set<VisualCodeBlockNodeView>,
  blockPos: number,
): VisualCodeBlockNodeView | null {
  for (const nv of registry) {
    if (nv.getNodePos() === blockPos && nv.isVisualRendered()) {
      return nv
    }
  }
  return null
}

function isRenderedVisualBlock(
  node: any,
  blockPos: number,
  registry: Set<VisualCodeBlockNodeView>,
): boolean {
  if (!node || node.type?.name !== 'codeBlock') return false
  if (findRenderedViewAtPos(registry, blockPos)) return true
  const lang = String(node.attrs?.language || '').trim().toLowerCase()
  const text = String(node.textContent || '')
  const hit = classifyVisualBlock(lang, text)
  return Boolean(hit && hit.kind === 'mermaid' && text.trim().length > 0)
}

function focusOrInsertParagraphBefore(
  view: any,
  pmState: ToastPluginContext['pmState'],
  blockPos: number,
  registry: Set<VisualCodeBlockNodeView>,
): boolean {
  const { state } = view
  const pType = state.schema.nodes.paragraph
  if (!pType) return false
  const $pos = state.doc.resolve(blockPos)
  const prevNode = $pos.nodeBefore
  const prevPos = prevNode ? blockPos - prevNode.nodeSize : -1
  if (
    prevNode
    && prevNode.type.name !== 'thematicBreak'
    && !isRenderedVisualBlock(prevNode, prevPos, registry)
  ) {
    try {
      const targetPos = Math.max(0, blockPos - 1)
      const tr = state.tr.setSelection(pmState.TextSelection.near(state.doc.resolve(targetPos), -1))
      view.dispatch(tr)
      view.focus()
      return true
    } catch {
      // Fall through to inserting a fresh paragraph
    }
  }
  const tr = state.tr.insert(blockPos, pType.create())
  tr.setSelection(pmState.TextSelection.create(tr.doc, blockPos + 1))
  view.dispatch(tr)
  view.focus()
  return true
}

function focusOrInsertParagraphAfter(
  view: any,
  pmState: ToastPluginContext['pmState'],
  blockPos: number,
  nodeSize: number,
  registry: Set<VisualCodeBlockNodeView>,
): boolean {
  const { state } = view
  const pType = state.schema.nodes.paragraph
  const afterPos = Math.min(blockPos + nodeSize, state.doc.content.size)
  const $after = state.doc.resolve(afterPos)
  const nextNode = $after.nodeAfter
  if (
    nextNode
    && nextNode.type.name !== 'thematicBreak'
    && !isRenderedVisualBlock(nextNode, afterPos, registry)
  ) {
    try {
      const tr = state.tr.setSelection(pmState.TextSelection.near(state.doc.resolve(afterPos), 1))
      view.dispatch(tr)
      view.focus()
      return true
    } catch {
      // Fall through to inserting a fresh paragraph
    }
  }
  if (!pType) return false
  const tr = state.tr.insert(afterPos, pType.create())
  tr.setSelection(pmState.TextSelection.create(tr.doc, afterPos + 1))
  view.dispatch(tr)
  view.focus()
  return true
}

function createImageNode(schema: any, alt: string, url: string) {
  const { image, paragraph } = schema.nodes
  if (!image || !paragraph) return null
  const specAttrs = image.spec?.attrs ?? {}
  const attrs: Record<string, string> = {}
  if ('imageUrl' in specAttrs) {
    attrs.imageUrl = url
    if ('altText' in specAttrs) attrs.altText = alt
  } else {
    attrs.src = url
    if ('alt' in specAttrs) attrs.alt = alt
  }
  try {
    return paragraph.create(null, image.create(attrs))
  } catch {
    return paragraph.create(null, schema.text(`![${alt}](${url})`))
  }
}

function buildNodesFromMarkdown(schema: any, markdown: string): any[] {
  const { paragraph, codeBlock, blockQuote, heading, bulletList, orderedList, listItem, thematicBreak } = schema.nodes
  if (!paragraph) return []

  const trimmed = (markdown || '').trim()
  if (!trimmed) return []

  // Fast path: single fenced block (mindmap / mermaid / visual-html / figure-explain / code)
  const singleFence = FENCED_PASTE_RE.exec(trimmed)
  if (singleFence && codeBlock) {
    const lang = (singleFence[1] || '').trim().toLowerCase()
    const body = singleFence[2] || ''
    return [codeBlock.create({ language: lang || null }, body ? schema.text(body) : null)]
  }

  // Fast path: single GFM pipe table
  const singleTable = parseGfmTablePaste(trimmed)
  if (singleTable) {
    const tNode = buildTableNode(schema, singleTable)
    if (tNode) return [tNode]
  }

  // Multi-block structured Markdown parser (preserves headings, code fences, tables,
  // images, callout blockquotes, task/bullet/ordered lists, and paragraphs).
  const lines = trimmed.split(/\r?\n/)
  const nodes: any[] = []
  let i = 0

  while (i < lines.length) {
    const line = lines[i]
    const stripped = line.trim()
    if (!stripped) {
      i += 1
      continue
    }

    // 1. Fenced code block
    const fenceOpen = /^(?:`{3,}|~{3,})([a-zA-Z0-9_-]*)/.exec(stripped)
    if (fenceOpen && codeBlock) {
      const marker = stripped.startsWith('~') ? '~' : '`'
      const lang = (fenceOpen[1] || '').trim().toLowerCase()
      const bodyLines: string[] = []
      i += 1
      while (i < lines.length && !lines[i].trim().startsWith(marker.repeat(3))) {
        bodyLines.push(lines[i])
        i += 1
      }
      if (i < lines.length) i += 1
      const body = bodyLines.join('\n')
      nodes.push(codeBlock.create({ language: lang || null }, body ? schema.text(body) : null))
      continue
    }

    // 2. GFM Table
    if (stripped.includes('|') && i + 1 < lines.length && lines[i + 1].trim().includes('|')) {
      let j = i
      while (j < lines.length && lines[j].trim().includes('|')) j += 1
      const tableSlice = lines.slice(i, j).join('\n')
      const parsedTable = parseGfmTablePaste(tableSlice)
      if (parsedTable) {
        const tNode = buildTableNode(schema, parsedTable)
        if (tNode) {
          nodes.push(tNode)
          i = j
          continue
        }
      }
    }

    // 3. Standalone Image line
    const imgMatch = IMAGE_LINE_RE.exec(stripped)
    if (imgMatch) {
      const imgNode = createImageNode(schema, imgMatch[1] || '', imgMatch[2])
      if (imgNode) nodes.push(imgNode)
      i += 1
      continue
    }

    // 4. Horizontal rule
    if (HR_LINE_RE.test(stripped) && thematicBreak) {
      nodes.push(thematicBreak.create())
      i += 1
      continue
    }

    // 5. Heading
    const headMatch = HEADING_LINE_RE.exec(stripped)
    if (headMatch && heading) {
      const level = Math.min(6, Math.max(1, headMatch[1].length))
      nodes.push(heading.create({ level }, schema.text(headMatch[2].trim())))
      i += 1
      continue
    }

    // 6. Blockquote / Callout
    if (stripped.startsWith('>') && blockQuote) {
      const quoteParas: any[] = []
      while (i < lines.length && lines[i].trim().startsWith('>')) {
        const inner = lines[i].trim().replace(/^>\s?/, '')
        quoteParas.push(inner ? paragraph.create(null, schema.text(inner)) : paragraph.create())
        i += 1
      }
      nodes.push(blockQuote.create(null, quoteParas.length ? quoteParas : [paragraph.create()]))
      continue
    }

    // 7. Task / Bullet list
    if ((TASK_LIST_PASTE_LINE_RE.test(stripped) || BULLET_LINE_RE.test(stripped)) && bulletList && listItem) {
      const items: any[] = []
      while (i < lines.length) {
        const cur = lines[i].trim()
        const taskM = TASK_LIST_PASTE_LINE_RE.exec(cur)
        if (taskM) {
          const txt = taskM[2].trim()
          items.push(
            listItem.create(
              { task: true, checked: taskM[1].toLowerCase() === 'x' },
              txt ? paragraph.create(null, schema.text(txt)) : paragraph.create(),
            ),
          )
          i += 1
          continue
        }
        const bulletM = BULLET_LINE_RE.exec(cur)
        if (bulletM) {
          const txt = bulletM[1].trim()
          items.push(listItem.create(null, txt ? paragraph.create(null, schema.text(txt)) : paragraph.create()))
          i += 1
          continue
        }
        break
      }
      if (items.length) {
        nodes.push(bulletList.create(null, items))
        continue
      }
    }

    // 8. Ordered list
    if (ORDERED_LINE_RE.test(stripped) && orderedList && listItem) {
      const items: any[] = []
      while (i < lines.length) {
        const cur = lines[i].trim()
        const ordM = ORDERED_LINE_RE.exec(cur)
        if (ordM) {
          const txt = ordM[1].trim()
          items.push(listItem.create(null, txt ? paragraph.create(null, schema.text(txt)) : paragraph.create()))
          i += 1
          continue
        }
        // Nested sub-bullet under ordered question item (e.g. QuestionSet options)
        const subBullet = BULLET_LINE_RE.exec(cur)
        if (subBullet && items.length > 0 && /^\s{2,}[-*+]\s+/.test(lines[i])) {
          const prev = items[items.length - 1]
          const extra = paragraph.create(null, schema.text(`  • ${subBullet[1].trim()}`))
          const prevChildren: any[] = []
          prev.forEach((child: any) => prevChildren.push(child))
          items[items.length - 1] = listItem.create(prev.attrs, [...prevChildren, extra])
          i += 1
          continue
        }
        break
      }
      if (items.length) {
        nodes.push(orderedList.create(null, items))
        continue
      }
    }

    // 9. Plain paragraph (merge consecutive plain lines)
    const paraLines: string[] = [stripped]
    i += 1
    while (i < lines.length) {
      const next = lines[i].trim()
      if (
        !next
        || next.startsWith('```')
        || next.startsWith('~~~')
        || next.startsWith('>')
        || HEADING_LINE_RE.test(next)
        || IMAGE_LINE_RE.test(next)
        || HR_LINE_RE.test(next)
        || TASK_LIST_PASTE_LINE_RE.test(next)
        || BULLET_LINE_RE.test(next)
        || ORDERED_LINE_RE.test(next)
      ) {
        break
      }
      paraLines.push(next)
      i += 1
    }
    nodes.push(paragraph.create(null, schema.text(paraLines.join(' '))))
  }

  return nodes
}

function insertMarkdownBlockIntoView(
  view: any,
  pmState: ToastPluginContext['pmState'],
  markdown: string,
  coords?: { left: number; top: number },
): boolean {
  const { state } = view
  const nodes = buildNodesFromMarkdown(state.schema, markdown)
  if (!nodes.length) return false

  const pType = state.schema.nodes.paragraph
  const doc = state.doc
  let insertPos = doc.content.size

  if (coords && typeof view.posAtCoords === 'function') {
    const hit = view.posAtCoords(coords)
    if (hit && typeof hit.pos === 'number') {
      const $pos = doc.resolve(Math.max(0, Math.min(hit.pos, doc.content.size)))
      insertPos = $pos.depth > 0 ? $pos.after(1) : $pos.pos
    }
  } else if (
    doc.childCount === 1
    && doc.firstChild?.type.name === 'paragraph'
    && doc.firstChild.content.size === 0
  ) {
    // Replace sole empty paragraph so we don't leave a blank leading line
    const toInsert =
      pType && nodes[nodes.length - 1]?.type.name === 'codeBlock'
        ? [...nodes, pType.create()]
        : nodes
    const tr = state.tr.replaceWith(0, doc.content.size, toInsert)
    const endPos = Math.max(1, tr.doc.content.size - 1)
    try {
      tr.setSelection(pmState.TextSelection.near(tr.doc.resolve(endPos), -1))
    } catch {
      // Keep default selection
    }
    view.dispatch(tr.scrollIntoView())
    view.focus()
    return true
  }

  const toInsert =
    pType && nodes[nodes.length - 1]?.type.name === 'codeBlock'
      ? [...nodes, pType.create()]
      : nodes
  const tr = state.tr.insert(insertPos, toInsert)
  const insertedSize = toInsert.reduce((sum, n) => sum + (n.nodeSize || 0), 0)
  const targetCursor = Math.min(insertPos + insertedSize - 1, tr.doc.content.size)
  try {
    tr.setSelection(pmState.TextSelection.near(tr.doc.resolve(Math.max(0, targetCursor)), -1))
  } catch {
    // Keep default selection
  }
  view.dispatch(tr.scrollIntoView())
  view.focus()
  return true
}

export function createObsidianLivePlugin(options: ObsidianLivePluginOptions = {}) {
  return (context: ToastPluginContext) => {
    const activeViews = new Set<VisualCodeBlockNodeView>()
    const { Plugin, TextSelection } = context.pmState
    const { Decoration, DecorationSet } = context.pmView

    const liveBehaviorPlugin = new Plugin({
      view(editorView: any) {
        const helpers: ObsidianLiveHelpers = {
          ensureEditableFocus: () => {
            const first = editorView.state.doc.firstChild
            if (first && isRenderedVisualBlock(first, 0, activeViews)) {
              const { from, to } = editorView.state.selection
              const insideFirst = from >= 0 && to <= first.nodeSize
              if (insideFirst || !editorView.hasFocus?.()) {
                return focusOrInsertParagraphBefore(editorView, context.pmState, 0, activeViews)
              }
            }
            return false
          },
          insertMarkdownBlock: (markdown: string, coords?: { left: number; top: number }) =>
            insertMarkdownBlockIntoView(editorView, context.pmState, markdown, coords),
        }
        options.onRegisterHelpers?.(helpers)
        return {
          update(view: any) {
            const { from, to } = view.state.selection
            activeViews.forEach(nv => nv.syncSelectionOutside(from, to))
          },
          destroy() {
            options.onRegisterHelpers?.(null)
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

        // Enter key triggers for ```mermaid / ```mindmap / ---, Mod+Enter to render diagram,
        // and ArrowUp/ArrowLeft/ArrowDown/ArrowRight traversal around rendered visual blocks
        handleKeyDown(view: any, event: KeyboardEvent) {
          if (event.isComposing) return false

          const { state } = view
          const { $from, $to, empty } = state.selection

          if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) {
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

          // Guard against cursor trapped inside hidden contentDOM of a rendered visual block
          if ($from.parent.type.name === 'codeBlock' && $from.depth >= 1) {
            const blockPos = $from.before(1)
            const rendered = findRenderedViewAtPos(activeViews, blockPos)
            if (rendered) {
              if (event.key === 'ArrowUp' || event.key === 'ArrowLeft' || (event.key === 'Enter' && !event.shiftKey)) {
                event.preventDefault()
                return focusOrInsertParagraphBefore(view, context.pmState, blockPos, activeViews)
              }
              if (event.key === 'ArrowDown' || event.key === 'ArrowRight') {
                event.preventDefault()
                return focusOrInsertParagraphAfter(view, context.pmState, blockPos, $from.parent.nodeSize, activeViews)
              }
            }
          }

          // Navigate upward / left across a preceding rendered visual block (auto-inserts paragraph if at doc start)
          if (
            empty
            && !event.shiftKey
            && !event.metaKey
            && !event.ctrlKey
            && !event.altKey
            && (event.key === 'ArrowUp' || event.key === 'ArrowLeft')
            && $from.depth >= 1
          ) {
            const atStartOfBlock =
              $from.parentOffset === 0
              || (event.key === 'ArrowUp' && typeof view.endOfTextblock === 'function' && view.endOfTextblock('up'))
            if (atStartOfBlock) {
              const topBlockStart = $from.before(1)
              const prevSibling = topBlockStart > 0 ? state.doc.resolve(topBlockStart).nodeBefore : null
              if (prevSibling) {
                const prevPos = topBlockStart - prevSibling.nodeSize
                if (findRenderedViewAtPos(activeViews, prevPos)) {
                  event.preventDefault()
                  return focusOrInsertParagraphBefore(view, context.pmState, prevPos, activeViews)
                }
              }
            }
          }

          // Navigate downward / right across a following rendered visual block
          if (
            empty
            && !event.shiftKey
            && !event.metaKey
            && !event.ctrlKey
            && !event.altKey
            && (event.key === 'ArrowDown' || event.key === 'ArrowRight')
            && $from.depth >= 1
          ) {
            const atEndOfBlock =
              $from.parentOffset === $from.parent.content.size
              || (event.key === 'ArrowDown' && typeof view.endOfTextblock === 'function' && view.endOfTextblock('down'))
            if (atEndOfBlock) {
              const topBlockEnd = $from.after(1)
              const nextSibling = topBlockEnd < state.doc.content.size ? state.doc.resolve(topBlockEnd).nodeAfter : null
              if (nextSibling && findRenderedViewAtPos(activeViews, topBlockEnd)) {
                event.preventDefault()
                return focusOrInsertParagraphAfter(view, context.pmState, topBlockEnd, nextSibling.nodeSize, activeViews)
              }
            }
          }

          // Apple Notes / Bear feel for Task List items (Enter & Backspace)
          if (
            !event.shiftKey
            && !event.metaKey
            && !event.ctrlKey
            && !event.altKey
            && (event.key === 'Backspace' || event.key === 'Enter')
            && $from.depth >= 3
            && $from.sameParent($to)
            && $from.parent.type.name === 'paragraph'
            && $from.node(-1).type.name === 'listItem'
            && $from.node(-1).attrs?.task === true
          ) {
            const listItemNode = $from.node(-1)
            const listItemPos = $from.before(-1)
            const isNested = $from.depth >= 5 && $from.node(-3).type.name === 'listItem'

            // Backspace at start of task item: outdent if nested, otherwise exit to plain paragraph
            if (event.key === 'Backspace' && empty && $from.parentOffset === 0 && $from.index(-1) === 0) {
              event.preventDefault()
              if (isNested && $from.index(-2) === $from.node(-2).childCount - 1) {
                const outerListDepth = $from.depth - 4
                const itemRange = $from.blockRange(
                  $from,
                  (n: any) => n.type.name === 'bulletList' || n.type.name === 'orderedList',
                )
                if (itemRange) {
                  try {
                    view.dispatch(state.tr.lift(itemRange, outerListDepth).scrollIntoView())
                    return true
                  } catch {
                    // Fall through to lifting to paragraph or un-tasking
                  }
                }
              }
              if (listItemNode.childCount === 1) {
                const range = $from.blockRange()
                const targetDepth = $from.depth - 3
                if (range && targetDepth >= 0) {
                  try {
                    view.dispatch(state.tr.lift(range, targetDepth).scrollIntoView())
                    return true
                  } catch {
                    // Fall through to un-tasking
                  }
                }
              }
              const tr = state.tr.setNodeMarkup(listItemPos, null, {
                ...listItemNode.attrs,
                task: false,
                checked: false,
              })
              view.dispatch(tr.scrollIntoView())
              return true
            }

            if (event.key === 'Enter') {
              // Empty task item -> outdent if nested, else cleanly exit task list to plain paragraph
              if (empty && $from.parent.content.size === 0 && $from.index(-1) === 0 && listItemNode.childCount === 1) {
                event.preventDefault()
                if (isNested && $from.index(-2) === $from.node(-2).childCount - 1) {
                  const outerListDepth = $from.depth - 4
                  const outerItem = $from.node(-3)
                  try {
                    const tr = state.tr.setNodeMarkup(listItemPos, null, {
                      ...listItemNode.attrs,
                      task: Boolean(outerItem.attrs?.task),
                      checked: false,
                    })
                    const mappedRange = tr.doc.resolve(tr.mapping.map($from.pos)).blockRange(
                      undefined,
                      (n: any) => n.type.name === 'bulletList' || n.type.name === 'orderedList',
                    )
                    if (mappedRange) {
                      tr.lift(mappedRange, outerListDepth)
                      view.dispatch(tr.scrollIntoView())
                      return true
                    }
                  } catch {
                    // Fall through to lifting to paragraph
                  }
                }
                const range = $from.blockRange()
                const targetDepth = $from.depth - 3
                if (range && targetDepth >= 0) {
                  try {
                    view.dispatch(state.tr.lift(range, targetDepth).scrollIntoView())
                    return true
                  } catch {
                    // Fall through to un-tasking
                  }
                }
                const tr = state.tr.setNodeMarkup(listItemPos, null, {
                  ...listItemNode.attrs,
                  task: false,
                  checked: false,
                })
                view.dispatch(tr.scrollIntoView())
                return true
              }

              // Non-empty task item -> split into a fresh UNCHECKED task item (never inherit checked: true)
              if ($from.parent.content.size > 0) {
                const pType = state.schema.nodes.paragraph
                if (pType) {
                  try {
                    const tr = state.tr
                    if (!empty) {
                      tr.delete($from.pos, $to.pos)
                    }
                    const splitPos = tr.selection.from
                    if (empty && $from.parentOffset === 0 && $from.index(-1) === 0) {
                      // Cursor at start of non-empty task item: insert unchecked empty task above, keep original below
                      tr.split(splitPos, 2)
                      tr.setNodeMarkup(listItemPos, null, {
                        ...listItemNode.attrs,
                        task: true,
                        checked: false,
                      })
                    } else {
                      // Cursor at end or middle: original item keeps its checked state, new item below is always unchecked
                      tr.split(splitPos, 2, [
                        {
                          type: listItemNode.type,
                          attrs: { ...listItemNode.attrs, task: true, checked: false },
                        },
                        { type: pType },
                      ])
                    }
                    event.preventDefault()
                    view.dispatch(tr.scrollIntoView())
                    return true
                  } catch {
                    // Fall back to ToastUI default Enter handler
                  }
                }
              }
            }
          }

          if (event.key !== 'Enter' || event.shiftKey || event.metaKey || event.ctrlKey || event.altKey) {
            return false
          }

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
          mousedown(view: any, event: MouseEvent) {
            if (event.defaultPrevented || event.button !== 0) return false

            // Fallback task checkbox toggle if ToastUI's tight ::before hit-test missed
            // (edge clicks, subpixel rounding on calc(top), or headless/test layout)
            const target = event.target as HTMLElement | null
            if (target && target.tagName === 'LI' && target.classList.contains('task-list-item')) {
              const rect = target.getBoundingClientRect()
              const hasLayout = rect.width > 0 || rect.height > 0
              const relX = hasLayout ? event.clientX - rect.left : event.offsetX
              const relY = hasLayout ? event.clientY - rect.top : event.offsetY
              const computed = window.getComputedStyle(target)
              const padLeft = parseFloat(computed.paddingLeft) || 26
              const fontSize = parseFloat(computed.fontSize) || 16
              const firstLineHitHeight = Math.max(30, fontSize * 1.95)
              if (relX >= -4 && relX <= padLeft + 2 && relY >= -2 && relY <= firstLineHitHeight) {
                try {
                  const domPos = view.posAtDOM(target, 0)
                  const $pos = view.state.doc.resolve(domPos)
                  const found = findEnclosingListItem($pos)
                  if (found && found.node.attrs?.task) {
                    event.preventDefault()
                    const tr = view.state.tr.setNodeMarkup(found.pos, null, {
                      ...found.node.attrs,
                      checked: !found.node.attrs.checked,
                    })
                    view.dispatch(tr)
                    return true
                  }
                } catch {
                  // Ignore DOM/PM mapping errors
                }
              }
            }

            if (event.target !== view.dom) return false
            const first = view.state.doc.firstChild
            if (!first || !findRenderedViewAtPos(activeViews, 0)) return false
            const firstDom = view.dom.firstElementChild as HTMLElement | null
            if (!firstDom) return false
            const rect = firstDom.getBoundingClientRect()
            if (event.clientY <= rect.top + 8) {
              event.preventDefault()
              return focusOrInsertParagraphBefore(view, context.pmState, 0, activeViews)
            }
            return false
          },
          blur() {
            window.setTimeout(() => {
              activeViews.forEach(nv => nv.collapseOnBlurIfOutside())
            }, 120)
            return false
          },
        },

        // Structured drag-and-drop from Coach chat rich blocks directly into ProseMirror
        handleDrop(view: any, event: DragEvent) {
          const block = readChatBlockDragData(event.dataTransfer)
          if (!block) return false
          event.preventDefault()
          event.stopPropagation()
          clearChatBlockDragState()
          const inserted = insertMarkdownBlockIntoView(view, context.pmState, block.markdown, {
            left: event.clientX,
            top: event.clientY,
          })
          if (inserted) {
            options.onBlockDropped?.(block)
          }
          return inserted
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

          // 3. Pasted plain-text GFM task list (`- [ ] ...` / `- [x] ...`)
          const parsedTasks = parseTaskListPaste(text)
          if (parsedTasks && state.schema.nodes.bulletList && state.schema.nodes.listItem && state.schema.nodes.paragraph) {
            const { bulletList, listItem, paragraph } = state.schema.nodes
            // Single pasted task into an empty non-task bullet item -> upgrade in-place
            const bulletCtx = parsedTasks.length === 1 && $from.parent.content.size === 0
              ? getBulletListItemContext($from)
              : null
            if (bulletCtx && !bulletCtx.listItem.attrs?.task) {
              const only = parsedTasks[0]
              const tr = state.tr.setNodeMarkup(bulletCtx.listItemPos, null, {
                ...bulletCtx.listItem.attrs,
                task: true,
                checked: only.checked,
              })
              if (only.text) {
                tr.insertText(only.text, $from.pos)
              }
              view.dispatch(tr.scrollIntoView())
              return true
            }

            const listItems = parsedTasks.map(item =>
              listItem.create(
                { task: true, checked: item.checked },
                item.text ? paragraph.create(null, state.schema.text(item.text)) : paragraph.create(),
              ),
            )
            const listNode = bulletList.create(null, listItems)
            if ($from.depth === 1 && $from.parent.type.name === 'paragraph' && $from.parent.content.size === 0) {
              const from = $from.before()
              const to = $from.after()
              const tr = state.tr.replaceWith(from, to, listNode)
              const endInside = Math.min(from + listNode.nodeSize - 2, tr.doc.content.size)
              tr.setSelection(TextSelection.near(tr.doc.resolve(endInside), -1))
              view.dispatch(tr.scrollIntoView())
              return true
            }
            const tr = state.tr.replaceSelectionWith(listNode, false)
            view.dispatch(tr.scrollIntoView())
            return true
          }

          return false
        },
      },
    })

    return {
      // Serialize bullet & task lists with standard `- ` delimiter (`- [ ] ` / `- [x] `)
      toMarkdownRenderers: {
        bulletList({ node }: any, { inTable }: any) {
          let rawHTML = node.attrs?.rawHTML
          if (inTable) {
            rawHTML = rawHTML || 'ul'
          }
          return {
            delim: '-',
            rawHTML: rawHTML ? [`<${rawHTML}>`, `</${rawHTML}>`] : null,
          }
        },
      },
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
