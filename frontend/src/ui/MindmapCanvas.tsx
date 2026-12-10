import {
  forwardRef,
  useCallback,
  useEffect,
  useId,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type MouseEvent,
  type PointerEvent,
} from 'react'
import {
  Check,
  ExternalLink,
  FileText,
  GitBranchPlus,
  GitCompareArrows,
  Image as ImageIcon,
  Maximize2,
  Plus,
  Redo2,
  Trash2,
  Undo2,
  X,
} from 'lucide-react'
import { extractMaterialIdFromImageUrl } from './FigureExplainBlock'
import { ImageLightbox } from './ImageLightbox'
import {
  addChildMindmapNode,
  addSiblingMindmapNode,
  deleteMindmapNode,
  findMindmapNode,
  updateMindmapNode,
} from './mindmapTree'
import s from './mindmapCanvas.module.css'

export type MindmapLayoutMode = 'balanced' | 'right'

export interface MindmapCanvasHandle {
  zoomBy: (factor: number) => void
  fitView: () => void
}

export interface MindmapNode {
  id: string
  label: string
  depth: number
  branchIndex: number
  children: MindmapNode[]
  detail?: string
  imageUrl?: string
  imageLabel?: string
  materialId?: number
}

export interface MindmapRelation {
  id?: string
  from: string
  to: string
  label?: string
}

export interface ParsedMindmapGraph {
  root: MindmapNode
  relations: MindmapRelation[]
}

export interface MindmapPalette {
  accent: string
  soft: string
  border: string
  text: string
  leafText: string
}

const LIGHT_PALETTES: MindmapPalette[] = [
  { accent: '#3D7A4A', soft: '#EDF4EE', border: '#BDD4C1', text: '#1D3A24', leafText: '#2A2825' },
  { accent: '#98610F', soft: '#F7EFE1', border: '#DEC69C', text: '#4E3108', leafText: '#2A2825' },
  { accent: '#35597C', soft: '#ECF2F7', border: '#B9CCE0', text: '#1A344D', leafText: '#2A2825' },
  { accent: '#A84438', soft: '#F8ECEA', border: '#E1BEB9', text: '#57201A', leafText: '#2A2825' },
  { accent: '#6B4E85', soft: '#F1ECF6', border: '#CFC1DE', text: '#342347', leafText: '#2A2825' },
]

const DARK_PALETTES: MindmapPalette[] = [
  { accent: '#68B47A', soft: '#1F3024', border: '#3A5E44', text: '#DCECE0', leafText: '#E2DDD4' },
  { accent: '#D8A24A', soft: '#31271A', border: '#6B5129', text: '#F3E4CB', leafText: '#E2DDD4' },
  { accent: '#7CAAD6', soft: '#1E2A36', border: '#3A5570', text: '#D9E8F6', leafText: '#E2DDD4' },
  { accent: '#DF7A6D', soft: '#34211F', border: '#6E3F39', text: '#F6DDD9', leafText: '#E2DDD4' },
  { accent: '#A889C7', soft: '#2B2335', border: '#57456B', text: '#E9E0F4', leafText: '#E2DDD4' },
]

const MIN_SCALE = 0.28
const MAX_SCALE = 2.6
const clampScale = (v: number) => Math.min(MAX_SCALE, Math.max(MIN_SCALE, v))

export function isSafeMindmapImageUrl(raw?: string | null): boolean {
  const src = (raw || '').trim()
  if (!src || /[\r\n\0]/.test(src)) return false
  if (src.startsWith('/api/materials/') || src.startsWith('/api/uploads/')) {
    return !src.includes('..')
  }
  if (/^https:\/\//i.test(src)) return true
  if (/^data:image\/(?:png|jpeg|jpg|webp|gif);base64,/i.test(src)) return true
  return false
}

function cleanNodeLabel(raw: string): string {
  let text = raw.trim()
  text = text.replace(/:::[\w-]+/g, '').trim()
  if (/^::icon\(/i.test(text)) return ''
  const shaped = /^(?:[a-zA-Z_][\w-]*)?\s*(\(\(|\(\[|\{\{|\(\)|\[|\(|\)|\})([\s\S]+)$/.exec(text)
  if (shaped) {
    const open = shaped[1]
    const rest = shaped[2]
    const closeMap: Record<string, string> = {
      '((': '))',
      '([': '])',
      '{{': '}}',
      '[': ']',
      '(': ')',
      ')': '(',
      '}': '{',
    }
    const close = closeMap[open]
    if (close && rest.endsWith(close)) {
      text = rest.slice(0, -close.length).trim()
    }
  }
  if ((text.startsWith('"') && text.endsWith('"')) || (text.startsWith("'") && text.endsWith("'"))) {
    text = text.slice(1, -1).trim()
  }
  return text
    .replace(/<br\s*\/?>/gi, '\n')
    .split('\n')
    .map(part => part.replace(/\s+/g, ' ').trim())
    .filter(Boolean)
    .join('\n')
}

export function looksLikeAsciiTree(code: string): boolean {
  const lines = code.replace(/\r\n/g, '\n').split('\n').filter(l => l.trim().length > 0)
  if (lines.length < 3) return false
  let connectorLines = 0
  for (const line of lines) {
    if (/[├└]──/.test(line)) connectorLines++
  }
  return connectorLines >= 2
}

export function normalizeAsciiTreeToMindmap(code: string): string {
  const rawLines = code.replace(/\r\n/g, '\n').split('\n').filter(l => l.trim().length > 0)
  if (rawLines.length < 2) return code
  const out: string[] = ['mindmap']
  let rootSet = false
  for (const line of rawLines) {
    const connector = /^([\s│|]*)[├└]──+\s*(.+)$/.exec(line)
    if (!connector) {
      const label = cleanNodeLabel(line)
      if (!label) continue
      if (!rootSet) {
        out.push(`  root((${label}))`)
        rootSet = true
      } else {
        out.push(`    ${label}`)
      }
      continue
    }
    const prefix = connector[1].replace(/\t/g, '    ')
    const label = cleanNodeLabel(connector[2])
    if (!label) continue
    const depth = Math.max(1, Math.floor(prefix.length / 4) + 1)
    if (!rootSet) {
      out.push('  root((知识导图))')
      rootSet = true
    }
    out.push(`${'  '.repeat(depth + 1)}${label}`)
  }
  return out.join('\n')
}

export function isMindmapSource(lang: string, code: string): boolean {
  if (lang.toLowerCase() === 'mindmap') return true
  if (/^\s*mindmap\b/i.test(code)) return true
  if ((!lang || ['text', 'txt', 'plaintext', 'markdown', 'md'].includes(lang.toLowerCase())) && looksLikeAsciiTree(code)) {
    return true
  }
  return false
}

function normalizeMatchKey(text: string): string {
  return text.replace(/<br\s*\/?>/gi, ' ').trim().toLowerCase().replace(/\s+/g, ' ')
}

function findNodeByRef(root: MindmapNode, ref: string): MindmapNode | null {
  const target = normalizeMatchKey(ref)
  if (!target) return null
  const all: MindmapNode[] = []
  const walk = (n: MindmapNode) => {
    all.push(n)
    for (const c of n.children) walk(c)
  }
  walk(root)
  const exactId = all.find(n => normalizeMatchKey(n.id) === target)
  if (exactId) return exactId
  const exactLabel = all.find(n => normalizeMatchKey(n.label) === target)
  if (exactLabel) return exactLabel
  const contains = all.find(n => normalizeMatchKey(n.label).includes(target) || target.includes(normalizeMatchKey(n.label)))
  return contains ?? null
}

export function parseMermaidMindmapWithMeta(code: string): ParsedMindmapGraph | null {
  const normalizedCode = looksLikeAsciiTree(code) && !/^\s*mindmap\b/i.test(code)
    ? normalizeAsciiTreeToMindmap(code)
    : code
  const lines = normalizedCode.replace(/\r\n/g, '\n').split('\n')
  const entries: Array<{ indent: number; label: string }> = []
  const rawLinks: Array<{ from: string; to: string; label?: string }> = []
  const rawImgs: Array<{ target: string; url: string; caption?: string }> = []
  const rawNotes: Array<{ target: string; detail: string }> = []

  for (const rawLine of lines) {
    if (!rawLine.trim()) continue
    const trimmed = rawLine.trim()
    if (/^mindmap\b/i.test(trimmed)) continue
    if (trimmed.startsWith('%%')) {
      const meta = trimmed.slice(2).trim()
      const linkMatch = /^link\s*:\s*(.+?)\s*(?:-->|->|→)\s*([^|]+?)(?:\s*\|\s*(.+))?$/i.exec(meta)
      if (linkMatch) {
        const from = linkMatch[1].trim()
        const to = linkMatch[2].trim()
        const label = linkMatch[3]?.trim() || ''
        if (from && to) rawLinks.push({ from, to, label })
        continue
      }
      const imgMatch = /^img\s*:\s*([^|]+?)\s*\|\s*([^|]+?)(?:\s*\|\s*(.+))?$/i.exec(meta)
      if (imgMatch) {
        const target = imgMatch[1].trim()
        const url = imgMatch[2].trim()
        const caption = imgMatch[3]?.trim() || ''
        if (target && isSafeMindmapImageUrl(url)) rawImgs.push({ target, url, caption })
        continue
      }
      const noteMatch = /^note\s*:\s*([^|]+?)\s*\|\s*(.+)$/i.exec(meta)
      if (noteMatch) {
        const target = noteMatch[1].trim()
        const detail = noteMatch[2].trim()
        if (target && detail) rawNotes.push({ target, detail })
      }
      continue
    }
    if (/^::icon\(/i.test(trimmed)) continue
    const expanded = rawLine.replace(/\t/g, '  ')
    const indent = expanded.length - expanded.trimStart().length
    const label = cleanNodeLabel(trimmed)
    if (!label) continue
    entries.push({ indent, label })
  }

  if (entries.length < 1) return null

  const root: MindmapNode = {
    id: 'n0',
    label: entries[0].label,
    depth: 0,
    branchIndex: -1,
    children: [],
  }

  const stack: Array<{ indent: number; node: MindmapNode }> = [{ indent: entries[0].indent, node: root }]
  let branchCounter = 0

  for (let i = 1; i < entries.length; i++) {
    const { indent, label } = entries[i]
    while (stack.length > 1 && indent <= stack[stack.length - 1].indent) {
      stack.pop()
    }
    const parent = stack[stack.length - 1].node
    const depth = parent.depth + 1
    const branchIndex = depth === 1 ? branchCounter++ : parent.branchIndex
    const node: MindmapNode = {
      id: `n${i}`,
      label,
      depth,
      branchIndex,
      children: [],
    }
    parent.children.push(node)
    stack.push({ indent, node })
  }

  for (const img of rawImgs) {
    const node = findNodeByRef(root, img.target)
    if (node) {
      node.imageUrl = img.url
      if (img.caption) node.imageLabel = img.caption
      const mid = extractMaterialIdFromImageUrl(img.url)
      if (mid) node.materialId = mid
    }
  }

  for (const note of rawNotes) {
    const node = findNodeByRef(root, note.target)
    if (node) {
      node.detail = note.detail
    }
  }

  const relations: MindmapRelation[] = []
  const seenRel = new Set<string>()
  for (let i = 0; i < rawLinks.length; i++) {
    const link = rawLinks[i]
    const fromNode = findNodeByRef(root, link.from)
    const toNode = findNodeByRef(root, link.to)
    if (!fromNode || !toNode || fromNode.id === toNode.id) continue
    const key = `${fromNode.id}->${toNode.id}:${link.label || ''}`
    if (seenRel.has(key)) continue
    seenRel.add(key)
    relations.push({
      id: `rel-${i}`,
      from: fromNode.id,
      to: toNode.id,
      label: link.label || undefined,
    })
  }

  return { root, relations }
}

export function parseMermaidMindmap(code: string): MindmapNode | null {
  return parseMermaidMindmapWithMeta(code)?.root ?? null
}

let _measureCtx: CanvasRenderingContext2D | null | undefined

function getMeasureCtx(): CanvasRenderingContext2D | null {
  if (_measureCtx !== undefined) return _measureCtx
  if (typeof document === 'undefined' || (typeof navigator !== 'undefined' && /jsdom/i.test(navigator.userAgent || ''))) {
    _measureCtx = null
    return null
  }
  try {
    const canvas = document.createElement('canvas')
    _measureCtx = canvas.getContext('2d')
  } catch {
    _measureCtx = null
  }
  return _measureCtx
}

function estimateTextWidthFallback(text: string, fontSize: number, fontWeight: number): number {
  let units = 0
  for (const ch of text) {
    if (/[\u2E80-\u9FFF\uF900-\uFAFF\uFF00-\uFFEF]/.test(ch)) {
      units += 1.06
    } else if (/[A-ZMW@#%&]/.test(ch)) {
      units += 0.78
    } else if (/[il1.,:;!|'\s]/.test(ch)) {
      units += 0.38
    } else {
      units += 0.62
    }
  }
  const weightScale = fontWeight >= 600 ? 1.04 : fontWeight >= 500 ? 1.02 : 1
  return Math.ceil(units * fontSize * weightScale)
}

function measureTextPx(text: string, fontSize: number, fontWeight: number): number {
  if (!text) return 0
  const ctx = getMeasureCtx()
  if (ctx) {
    ctx.font = `${fontWeight} ${fontSize}px -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", Inter, sans-serif`
    const measured = ctx.measureText(text).width
    if (Number.isFinite(measured) && measured > 0) {
      return Math.ceil(measured)
    }
  }
  return estimateTextWidthFallback(text, fontSize, fontWeight)
}

function tokenizeForWrap(text: string): string[] {
  const tokens: string[] = []
  let buf = ''
  for (const ch of text) {
    if (/[\u2E80-\u9FFF\uF900-\uFAFF\uFF00-\uFFEF]/.test(ch)) {
      if (buf) {
        tokens.push(buf)
        buf = ''
      }
      tokens.push(ch)
    } else if (/\s/.test(ch)) {
      if (buf) {
        tokens.push(buf)
        buf = ''
      }
      if (tokens.length > 0 && !tokens[tokens.length - 1].endsWith(' ')) {
        tokens[tokens.length - 1] += ' '
      }
    } else {
      buf += ch
    }
  }
  if (buf) tokens.push(buf)
  return tokens
}

export function wrapTextLines(
  text: string,
  maxLinePx: number,
  fontSize: number,
  fontWeight: number,
): { lines: string[]; maxWidth: number } {
  const paragraphs = text
    .replace(/\r\n?/g, '\n')
    .replace(/<br\s*\/?>/gi, '\n')
    .split('\n')
    .map(p => p.replace(/\s+/g, ' ').trim())
    .filter(Boolean)
  if (paragraphs.length === 0) return { lines: [''], maxWidth: 0 }

  const lines: string[] = []
  for (const para of paragraphs) {
    const singleWidth = measureTextPx(para, fontSize, fontWeight)
    if (singleWidth <= maxLinePx) {
      lines.push(para)
      continue
    }

    const tokens = tokenizeForWrap(para)
    let current = ''

    const pushCurrent = () => {
      const trimmed = current.trim()
      if (trimmed) lines.push(trimmed)
      current = ''
    }

    for (const rawTok of tokens) {
      const candidate = current ? `${current}${rawTok}` : rawTok
      if (measureTextPx(candidate.trimEnd(), fontSize, fontWeight) <= maxLinePx) {
        current = candidate
        continue
      }
      if (current.trim()) {
        pushCurrent()
      }
      const piece = rawTok.trimStart()
      if (measureTextPx(piece.trimEnd(), fontSize, fontWeight) <= maxLinePx) {
        current = piece
        continue
      }
      // Single token wider than maxLinePx (e.g. long identifier): split safely by character.
      let chunk = ''
      for (const ch of piece) {
        if (chunk && measureTextPx(chunk + ch, fontSize, fontWeight) > maxLinePx) {
          lines.push(chunk)
          chunk = ch
        } else {
          chunk += ch
        }
      }
      current = chunk
    }
    pushCurrent()
  }

  if (lines.length === 0) lines.push(paragraphs[0])
  let maxWidth = 0
  for (const line of lines) {
    maxWidth = Math.max(maxWidth, measureTextPx(line, fontSize, fontWeight))
  }
  return { lines, maxWidth }
}

function countDescendants(node: MindmapNode): number {
  let total = 0
  for (const child of node.children) {
    total += 1 + countDescendants(child)
  }
  return total
}

interface NodeMetrics {
  w: number
  h: number
  fontSize: number
  fontWeight: number
  lineHeight: number
  lines: string[]
  hasImage: boolean
  hasDetail: boolean
  badgeW: number
}

export interface PositionedNode {
  node: MindmapNode
  side: 1 | -1 | 0
  x: number
  y: number
  w: number
  h: number
  lines: string[]
  lineHeight: number
  fontSize: number
  fontWeight: number
  hasImage: boolean
  hasDetail: boolean
  badgeW: number
  collapsed: boolean
  hiddenCount: number
}

interface PositionedEdge {
  id: string
  fromX: number
  fromY: number
  toX: number
  toY: number
  depth: number
  branchIndex: number
}

export interface PositionedRelation {
  id: string
  fromId: string
  toId: string
  path: string
  midX: number
  midY: number
  label: string
}

export interface MindmapLayout {
  nodes: PositionedNode[]
  edges: PositionedEdge[]
  relations: PositionedRelation[]
  width: number
  height: number
}

const PAD_X = 36
const PAD_Y = 28
const H_GAP = 42
const V_GAP = 10
const BRANCH_GAP = 20

function nodeMetrics(node: MindmapNode): NodeMetrics {
  const hasImage = isSafeMindmapImageUrl(node.imageUrl)
  const hasDetail = Boolean(node.detail && node.detail.trim())
  const badgeW = hasImage ? 28 : hasDetail ? 22 : 0

  if (node.depth === 0) {
    const fontSize = 15
    const fontWeight = 600
    const lineHeight = 21
    const wrapped = wrapTextLines(node.label, 236, fontSize, fontWeight)
    const w = Math.max(104, wrapped.maxWidth + 38 + badgeW)
    const h = Math.max(42, wrapped.lines.length * lineHeight + 18)
    return { w, h, fontSize, fontWeight, lineHeight, lines: wrapped.lines, hasImage, hasDetail, badgeW }
  }
  if (node.depth === 1) {
    const fontSize = 13.5
    const fontWeight = 600
    const lineHeight = 19
    const wrapped = wrapTextLines(node.label, 224, fontSize, fontWeight)
    const w = Math.max(92, wrapped.maxWidth + 32 + badgeW)
    const h = Math.max(34, wrapped.lines.length * lineHeight + 14)
    return { w, h, fontSize, fontWeight, lineHeight, lines: wrapped.lines, hasImage, hasDetail, badgeW }
  }
  if (node.depth === 2) {
    const fontSize = 12.5
    const fontWeight = 500
    const lineHeight = 18
    const wrapped = wrapTextLines(node.label, 250, fontSize, fontWeight)
    // Left dot occupies ~20px, right padding 16px => 36px horizontal chrome
    const w = Math.max(84, wrapped.maxWidth + 36 + badgeW)
    const h = Math.max(30, wrapped.lines.length * lineHeight + 12)
    return { w, h, fontSize, fontWeight, lineHeight, lines: wrapped.lines, hasImage, hasDetail, badgeW }
  }
  const fontSize = 12
  const fontWeight = 400
  const lineHeight = 17
  const wrapped = wrapTextLines(node.label, 272, fontSize, fontWeight)
  const w = Math.max(72, wrapped.maxWidth + 18 + badgeW)
  const h = Math.max(26, wrapped.lines.length * lineHeight + 10)
  return { w, h, fontSize, fontWeight, lineHeight, lines: wrapped.lines, hasImage, hasDetail, badgeW }
}

function buildRelationGeometry(
  items: PositionedNode[],
  rawRelations: MindmapRelation[],
  baseWidth: number,
  baseHeight: number,
): { positioned: PositionedRelation[]; shiftX: number; shiftY: number; width: number; height: number } {
  if (!rawRelations.length) {
    return { positioned: [], shiftX: 0, shiftY: 0, width: baseWidth, height: baseHeight }
  }

  const byId = new Map<string, PositionedNode>()
  const byLabel = new Map<string, PositionedNode>()
  for (const item of items) {
    byId.set(item.node.id, item)
    byLabel.set(normalizeMatchKey(item.node.label), item)
  }

  const resolve = (ref: string): PositionedNode | undefined => {
    const exact = byId.get(ref)
    if (exact) return exact
    const key = normalizeMatchKey(ref)
    const direct = byLabel.get(key)
    if (direct) return direct
    for (const item of items) {
      const lbl = normalizeMatchKey(item.node.label)
      if (lbl.includes(key) || key.includes(lbl)) return item
    }
    return undefined
  }

  let minX = 0
  let maxX = baseWidth
  let minY = 0
  let maxY = baseHeight

  interface DraftRel {
    id: string
    fromId: string
    toId: string
    x1: number
    y1: number
    c1x: number
    c1y: number
    c2x: number
    c2y: number
    x2: number
    y2: number
    midX: number
    midY: number
    label: string
  }

  const drafts: DraftRel[] = []
  let rightFlankCount = 0
  let leftFlankCount = 0
  let crossArcCount = 0

  for (let idx = 0; idx < rawRelations.length; idx++) {
    const rel = rawRelations[idx]
    const a = resolve(rel.from)
    const b = resolve(rel.to)
    if (!a || !b || a.node.id === b.node.id) continue

    const aMidY = a.y + a.h / 2
    const bMidY = b.y + b.h / 2
    let x1: number, y1: number, x2: number, y2: number
    let c1x: number, c1y: number, c2x: number, c2y: number

    if (a.side === 1 && b.side === 1) {
      const bow = 36 + rightFlankCount * 22
      rightFlankCount++
      const flankX = Math.max(a.x + a.w, b.x + b.w) + bow
      x1 = a.x + a.w + 4
      y1 = aMidY
      x2 = b.x + b.w + 4
      y2 = bMidY
      c1x = flankX
      c1y = y1
      c2x = flankX
      c2y = y2
    } else if (a.side === -1 && b.side === -1) {
      const bow = 36 + leftFlankCount * 22
      leftFlankCount++
      const flankX = Math.min(a.x, b.x) - bow
      x1 = a.x - 4
      y1 = aMidY
      x2 = b.x - 4
      y2 = bMidY
      c1x = flankX
      c1y = y1
      c2x = flankX
      c2y = y2
    } else {
      // Cross-side or root-connected relation: gentle arc over top or below bottom
      const useTop = (aMidY + bMidY) / 2 <= baseHeight / 2
      const lift = 34 + crossArcCount * 20
      crossArcCount++
      x1 = a.x + a.w / 2
      x2 = b.x + b.w / 2
      if (useTop) {
        y1 = a.y - 2
        y2 = b.y - 2
        const arcY = Math.min(y1, y2) - lift
        c1x = x1
        c1y = arcY
        c2x = x2
        c2y = arcY
      } else {
        y1 = a.y + a.h + 2
        y2 = b.y + b.h + 2
        const arcY = Math.max(y1, y2) + lift
        c1x = x1
        c1y = arcY
        c2x = x2
        c2y = arcY
      }
    }

    // Cubic Bezier midpoint at t = 0.5
    const midX = 0.125 * x1 + 0.375 * c1x + 0.375 * c2x + 0.125 * x2
    const midY = 0.125 * y1 + 0.375 * c1y + 0.375 * c2y + 0.125 * y2
    const label = (rel.label || '').trim()
    const labelHalfW = label ? Math.ceil(measureTextPx(label, 10.5, 500) / 2) + 12 : 10

    minX = Math.min(minX, x1, x2, c1x, c2x, midX - labelHalfW)
    maxX = Math.max(maxX, x1, x2, c1x, c2x, midX + labelHalfW)
    minY = Math.min(minY, y1, y2, c1y, c2y, midY - 14)
    maxY = Math.max(maxY, y1, y2, c1y, c2y, midY + 14)

    drafts.push({
      id: rel.id || `rel-${idx}`,
      fromId: a.node.id,
      toId: b.node.id,
      x1,
      y1,
      c1x,
      c1y,
      c2x,
      c2y,
      x2,
      y2,
      midX,
      midY,
      label,
    })
  }

  const shiftX = minX < 12 ? Math.ceil(12 - minX) : 0
  const shiftY = minY < 12 ? Math.ceil(12 - minY) : 0
  const width = Math.ceil(maxX + shiftX + 16)
  const height = Math.ceil(maxY + shiftY + 16)

  const positioned: PositionedRelation[] = drafts.map(d => ({
    id: d.id,
    fromId: d.fromId,
    toId: d.toId,
    path: `M ${d.x1 + shiftX} ${d.y1 + shiftY} C ${d.c1x + shiftX} ${d.c1y + shiftY}, ${d.c2x + shiftX} ${d.c2y + shiftY}, ${d.x2 + shiftX} ${d.y2 + shiftY}`,
    midX: d.midX + shiftX,
    midY: d.midY + shiftY,
    label: d.label,
  }))

  return { positioned, shiftX, shiftY, width, height }
}

export function layoutMindmap(
  root: MindmapNode,
  collapsedIds: Set<string>,
  mode: MindmapLayoutMode = 'balanced',
  relations: MindmapRelation[] = [],
): MindmapLayout {
  const heightMap = new Map<string, number>()
  const widthMap = new Map<string, number>()
  const metricMap = new Map<string, NodeMetrics>()

  const measure = (node: MindmapNode): { h: number; w: number } => {
    const m = nodeMetrics(node)
    metricMap.set(node.id, m)
    const isCollapsed = collapsedIds.has(node.id)
    if (isCollapsed || node.children.length === 0) {
      const ownW = m.w + (node.children.length > 0 ? 22 : 0)
      heightMap.set(node.id, m.h)
      widthMap.set(node.id, ownW)
      return { h: m.h, w: ownW }
    }
    const gap = node.depth === 0 ? BRANCH_GAP : V_GAP
    let totalH = 0
    let maxChildW = 0
    for (let i = 0; i < node.children.length; i++) {
      if (i > 0) totalH += gap
      const childDim = measure(node.children[i])
      totalH += childDim.h
      maxChildW = Math.max(maxChildW, childDim.w)
    }
    const h = Math.max(m.h, totalH)
    const w = m.w + H_GAP + maxChildW
    heightMap.set(node.id, h)
    widthMap.set(node.id, w)
    return { h, w }
  }

  measure(root)
  const rootM = metricMap.get(root.id)!
  const useBalanced = mode === 'balanced' && root.children.length >= 2

  const rightBranches: MindmapNode[] = []
  const leftBranches: MindmapNode[] = []
  if (useBalanced) {
    let rAcc = 0
    let lAcc = 0
    for (const child of root.children) {
      const ch = heightMap.get(child.id)! + BRANCH_GAP
      if (rAcc <= lAcc) {
        rightBranches.push(child)
        rAcc += ch
      } else {
        leftBranches.push(child)
        lAcc += ch
      }
    }
  } else {
    rightBranches.push(...root.children)
  }

  const sideSpan = (list: MindmapNode[]) =>
    list.length ? H_GAP + Math.max(...list.map(c => widthMap.get(c.id)!)) : 0
  const sideHeight = (list: MindmapNode[]) =>
    list.reduce((acc, c, i) => acc + heightMap.get(c.id)! + (i > 0 ? BRANCH_GAP : 0), 0)

  const leftSpan = sideSpan(leftBranches)
  const rightSpan = sideSpan(rightBranches)
  const leftH = sideHeight(leftBranches)
  const rightH = sideHeight(rightBranches)
  const totalH = Math.max(rootM.h, leftH, rightH)

  const rootX = PAD_X + leftSpan
  const rootY = PAD_Y + (totalH - rootM.h) / 2

  const nodes: PositionedNode[] = [
    {
      node: root,
      side: 0,
      x: rootX,
      y: rootY,
      w: rootM.w,
      h: rootM.h,
      lines: rootM.lines,
      lineHeight: rootM.lineHeight,
      fontSize: rootM.fontSize,
      fontWeight: rootM.fontWeight,
      hasImage: rootM.hasImage,
      hasDetail: rootM.hasDetail,
      badgeW: rootM.badgeW,
      collapsed: false,
      hiddenCount: 0,
    },
  ]
  const edges: PositionedEdge[] = []

  const placeSubtree = (node: MindmapNode, side: 1 | -1, anchorX: number, topY: number) => {
    const m = metricMap.get(node.id)!
    const subH = heightMap.get(node.id)!
    const nodeY = topY + (subH - m.h) / 2
    const nodeX = side === 1 ? anchorX : anchorX - m.w
    const isCollapsed = collapsedIds.has(node.id)
    const hiddenCount = isCollapsed ? countDescendants(node) : 0

    nodes.push({
      node,
      side,
      x: nodeX,
      y: nodeY,
      w: m.w,
      h: m.h,
      lines: m.lines,
      lineHeight: m.lineHeight,
      fontSize: m.fontSize,
      fontWeight: m.fontWeight,
      hasImage: m.hasImage,
      hasDetail: m.hasDetail,
      badgeW: m.badgeW,
      collapsed: isCollapsed,
      hiddenCount,
    })

    if (isCollapsed || node.children.length === 0) return

    const gap = V_GAP
    const childrenTotalH = node.children.reduce(
      (acc, c, i) => acc + heightMap.get(c.id)! + (i > 0 ? gap : 0),
      0,
    )
    let curY = topY + (subH - childrenTotalH) / 2
    const parentOutX = side === 1 ? nodeX + m.w : nodeX
    const parentOutY = node.depth >= 3 ? nodeY + m.h - 2 : nodeY + m.h / 2
    const childAnchorX = side === 1 ? parentOutX + H_GAP : parentOutX - H_GAP

    for (const child of node.children) {
      const childSubH = heightMap.get(child.id)!
      const cm = metricMap.get(child.id)!
      const childTopY = curY + (childSubH - cm.h) / 2
      const childInY = child.depth >= 3 ? childTopY + cm.h - 2 : childTopY + cm.h / 2
      edges.push({
        id: `${node.id}-${child.id}`,
        fromX: parentOutX,
        fromY: parentOutY,
        toX: childAnchorX,
        toY: childInY,
        depth: child.depth,
        branchIndex: child.branchIndex,
      })
      placeSubtree(child, side, childAnchorX, curY)
      curY += childSubH + gap
    }
  }

  const placeSideGroup = (list: MindmapNode[], side: 1 | -1, groupH: number) => {
    if (!list.length) return
    let curY = PAD_Y + (totalH - groupH) / 2
    const rootOutX = side === 1 ? rootX + rootM.w : rootX
    const rootOutY = rootY + rootM.h / 2
    const branchAnchorX = side === 1 ? rootOutX + H_GAP : rootOutX - H_GAP
    for (const branch of list) {
      const subH = heightMap.get(branch.id)!
      const m = metricMap.get(branch.id)!
      const branchTop = curY + (subH - m.h) / 2
      edges.push({
        id: `${root.id}-${branch.id}`,
        fromX: rootOutX,
        fromY: rootOutY,
        toX: branchAnchorX,
        toY: branchTop + m.h / 2,
        depth: 1,
        branchIndex: branch.branchIndex,
      })
      placeSubtree(branch, side, branchAnchorX, curY)
      curY += subH + BRANCH_GAP
    }
  }

  placeSideGroup(rightBranches, 1, rightH)
  placeSideGroup(leftBranches, -1, leftH)

  const baseWidth = Math.ceil(PAD_X * 2 + leftSpan + rootM.w + rightSpan)
  const baseHeight = Math.ceil(totalH + PAD_Y * 2)
  const relGeo = buildRelationGeometry(nodes, relations, baseWidth, baseHeight)

  if (relGeo.shiftX > 0 || relGeo.shiftY > 0) {
    for (const item of nodes) {
      item.x += relGeo.shiftX
      item.y += relGeo.shiftY
    }
    for (const edge of edges) {
      edge.fromX += relGeo.shiftX
      edge.toX += relGeo.shiftX
      edge.fromY += relGeo.shiftY
      edge.toY += relGeo.shiftY
    }
  }

  return {
    nodes,
    edges,
    relations: relGeo.positioned,
    width: relGeo.width,
    height: relGeo.height,
  }
}

function bezierPath(e: PositionedEdge): string {
  const dx = e.toX - e.fromX
  const c1x = e.fromX + dx * 0.48
  const c2x = e.toX - dx * 0.42
  return `M ${e.fromX} ${e.fromY} C ${c1x} ${e.fromY}, ${c2x} ${e.toY}, ${e.toX} ${e.toY}`
}

function escapeXml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

function multilineTextStartY(y: number, h: number, linesCount: number, lineHeight: number, fontSize: number): number {
  const blockH = linesCount * lineHeight
  const topOffset = (h - blockH) / 2
  return y + topOffset + fontSize * 0.85
}

export function buildMindmapSvgString(
  root: MindmapNode,
  collapsedIds: Set<string>,
  dark: boolean,
  mode: MindmapLayoutMode = 'balanced',
  relations: MindmapRelation[] = [],
): string {
  const layout = layoutMindmap(root, collapsedIds, mode, relations)
  const palettes = dark ? DARK_PALETTES : LIGHT_PALETTES
  const bg = dark ? '#1C1A17' : '#FBFAF6'
  const rootBg = dark ? '#EEEAE2' : '#171614'
  const rootFg = dark ? '#131210' : '#FBFAF6'
  const surfaceBg = dark ? '#24211D' : '#FFFFFF'
  const relStroke = dark ? '#E4AC57' : '#B4691E'
  const relPillBg = dark ? '#2D2418' : '#FDF6E9'
  const font = "Inter, 'PingFang SC', 'Microsoft YaHei', sans-serif"

  const parts: string[] = [
    `<svg xmlns="http://www.w3.org/2000/svg" width="${layout.width}" height="${layout.height}" viewBox="0 0 ${layout.width} ${layout.height}" style="background:${bg};font-family:${font}">`,
    `<defs><marker id="mm-rel-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="${relStroke}"/></marker></defs>`,
  ]

  for (const e of layout.edges) {
    const pal = palettes[Math.max(0, e.branchIndex) % palettes.length]
    const sw = e.depth === 1 ? 2.2 : e.depth === 2 ? 1.6 : 1.2
    parts.push(
      `<path d="${bezierPath(e)}" fill="none" stroke="${pal.accent}" stroke-opacity="${e.depth === 1 ? 0.65 : 0.48}" stroke-width="${sw}" stroke-linecap="round"/>`,
    )
  }

  for (const rel of layout.relations) {
    parts.push(
      `<path d="${rel.path}" fill="none" stroke="${relStroke}" stroke-opacity="0.72" stroke-width="1.5" stroke-dasharray="5 3.5" marker-end="url(#mm-rel-arrow)"/>`,
    )
    if (rel.label) {
      const lw = Math.max(36, measureTextPx(rel.label, 10.5, 500) + 14)
      parts.push(
        `<rect x="${rel.midX - lw / 2}" y="${rel.midY - 10}" width="${lw}" height="20" rx="10" fill="${relPillBg}" stroke="${relStroke}" stroke-opacity="0.5" stroke-width="1"/>`,
      )
      parts.push(
        `<text x="${rel.midX}" y="${rel.midY + 3.5}" text-anchor="middle" font-size="10.5" font-weight="500" fill="${relStroke}">${escapeXml(rel.label)}</text>`,
      )
    }
  }

  for (const item of layout.nodes) {
    const { node, side, x, y, w, h, lines, lineHeight, fontSize, fontWeight, badgeW } = item
    const pal = palettes[Math.max(0, node.branchIndex) % palettes.length]
    const isLeft = side === -1
    const firstY = multilineTextStartY(y, h, lines.length, lineHeight, fontSize)

    const buildTspans = (tx: number) =>
      lines
        .map((line, i) => `<tspan x="${tx}" dy="${i === 0 ? 0 : lineHeight}">${escapeXml(line)}</tspan>`)
        .join('')

    if (node.depth === 0) {
      const tx = x + (w - badgeW) / 2
      parts.push(`<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="12" fill="${rootBg}"/>`)
      parts.push(
        `<text x="${tx}" y="${firstY}" text-anchor="middle" font-size="${fontSize}" font-weight="${fontWeight}" fill="${rootFg}">${buildTspans(tx)}</text>`,
      )
    } else if (node.depth === 1) {
      const tx = isLeft ? x + w - 14 : x + 14
      parts.push(
        `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="9" fill="${pal.soft}" stroke="${pal.border}" stroke-width="1"/>`,
      )
      parts.push(
        `<rect x="${isLeft ? x + w - 3.5 : x}" y="${y + 6}" width="3.5" height="${h - 12}" rx="2" fill="${pal.accent}"/>`,
      )
      parts.push(
        `<text x="${tx}" y="${firstY}" text-anchor="${isLeft ? 'end' : 'start'}" font-size="${fontSize}" font-weight="${fontWeight}" fill="${pal.text}">${buildTspans(tx)}</text>`,
      )
    } else if (node.depth === 2) {
      const tx = isLeft ? x + w - 20 : x + 20
      parts.push(
        `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="7" fill="${surfaceBg}" stroke="${pal.border}" stroke-width="1"/>`,
      )
      parts.push(`<circle cx="${isLeft ? x + w - 11 : x + 11}" cy="${y + h / 2}" r="2.6" fill="${pal.accent}"/>`)
      parts.push(
        `<text x="${tx}" y="${firstY}" text-anchor="${isLeft ? 'end' : 'start'}" font-size="${fontSize}" font-weight="${fontWeight}" fill="${pal.leafText}">${buildTspans(tx)}</text>`,
      )
    } else {
      const tx = isLeft ? x + w - 6 : x + 6
      parts.push(
        `<line x1="${x}" y1="${y + h - 2}" x2="${x + w}" y2="${y + h - 2}" stroke="${pal.border}" stroke-width="1.25"/>`,
      )
      parts.push(
        `<text x="${tx}" y="${firstY}" text-anchor="${isLeft ? 'end' : 'start'}" font-size="${fontSize}" font-weight="${fontWeight}" fill="${pal.leafText}">${buildTspans(tx)}</text>`,
      )
    }
  }

  parts.push('</svg>')
  return parts.join('')
}

export const MindmapCanvas = forwardRef<
  MindmapCanvasHandle,
  {
    root: MindmapNode
    relations?: MindmapRelation[]
    dark: boolean
    mode?: MindmapLayoutMode
    expanded?: boolean
    collapsedIds: Set<string>
    onToggleCollapse: (id: string) => void
    resolveImageSrc?: (src: string) => string
    onOpenMaterial?: (materialId: number) => void
    editable?: boolean
    onRequestEdit?: () => void
    onChangeGraph?: (nextRoot: MindmapNode, nextRelations: MindmapRelation[]) => void
    canUndo?: boolean
    canRedo?: boolean
    onUndo?: () => void
    onRedo?: () => void
  }
>(function MindmapCanvas(
  {
    root,
    relations = [],
    dark,
    mode = 'balanced',
    expanded = false,
    collapsedIds,
    onToggleCollapse,
    resolveImageSrc,
    onOpenMaterial,
    editable = false,
    onRequestEdit,
    onChangeGraph,
    canUndo = false,
    canRedo = false,
    onUndo,
    onRedo,
  },
  ref,
) {
  const markerUid = useId().replace(/[^a-zA-Z0-9_-]/g, '')
  const [showRelations, setShowRelations] = useState(true)
  const [hoveredNodeId, setHoveredNodeId] = useState<string | null>(null)
  const [hoveredRelId, setHoveredRelId] = useState<string | null>(null)
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const [inspectorNodeId, setInspectorNodeId] = useState<string | null>(null)
  const [editingNodeId, setEditingNodeId] = useState<string | null>(null)
  const [editingDetailNodeId, setEditingDetailNodeId] = useState<string | null>(null)
  const [draftLabel, setDraftLabel] = useState('')
  const [draftDetail, setDraftDetail] = useState('')
  const [selectAllOnFocus, setSelectAllOnFocus] = useState(false)
  const [lightboxOpen, setLightboxOpen] = useState(false)
  const labelInputRef = useRef<HTMLTextAreaElement | null>(null)
  const detailInputRef = useRef<HTMLTextAreaElement | null>(null)
  const cancelEditRef = useRef(false)
  const pendingEditNodeIdRef = useRef<string | null>(null)
  const hasFittedRef = useRef(false)
  const lastFitModeRef = useRef<string>('')

  const selectedNode = useMemo(
    () => (selectedNodeId ? findMindmapNode(root, selectedNodeId) : null),
    [root, selectedNodeId],
  )
  const inspectorNode = useMemo(
    () => (inspectorNodeId ? findMindmapNode(root, inspectorNodeId) : null),
    [root, inspectorNodeId],
  )
  const editingNode = useMemo(
    () => (editable && editingNodeId ? findMindmapNode(root, editingNodeId) : null),
    [editable, editingNodeId, root],
  )
  const editingDetailNode = useMemo(
    () => (editable && editingDetailNodeId ? findMindmapNode(root, editingDetailNodeId) : null),
    [editable, editingDetailNodeId, root],
  )

  const activeRelations = showRelations ? relations : []
  const layout = useMemo(
    () => layoutMindmap(root, collapsedIds, mode, activeRelations),
    [root, collapsedIds, mode, activeRelations],
  )
  const selectedLayoutItem = useMemo(
    () => (selectedNodeId ? layout.nodes.find(n => n.node.id === selectedNodeId) ?? null : null),
    [layout.nodes, selectedNodeId],
  )
  const editingLayoutItem = useMemo(
    () => (editingNodeId ? layout.nodes.find(n => n.node.id === editingNodeId) ?? null : null),
    [layout.nodes, editingNodeId],
  )
  const editingDetailLayoutItem = useMemo(
    () => (editingDetailNodeId ? layout.nodes.find(n => n.node.id === editingDetailNodeId) ?? null : null),
    [layout.nodes, editingDetailNodeId],
  )
  const viewportRef = useRef<HTMLDivElement | null>(null)
  const transformRef = useRef({ x: 0, y: 0, scale: 1 })
  const [transform, setTransform] = useState({ x: 0, y: 0, scale: 1 })
  const [dragging, setDragging] = useState(false)
  const dragRef = useRef<{ pointerId: number; lastX: number; lastY: number; moved: boolean } | null>(null)
  const suppressNodeClick = useRef(false)
  const lastSizeRef = useRef<{ w: number; h: number }>({ w: 0, h: 0 })

  useEffect(() => {
    if (!editable) {
      setEditingNodeId(null)
      setEditingDetailNodeId(null)
      setSelectedNodeId(null)
    } else if (pendingEditNodeIdRef.current) {
      const target = findMindmapNode(root, pendingEditNodeIdRef.current)
      pendingEditNodeIdRef.current = null
      if (target) {
        setSelectedNodeId(target.id)
        setEditingNodeId(target.id)
        setEditingDetailNodeId(null)
        setInspectorNodeId(null)
        setDraftLabel(target.label)
        setSelectAllOnFocus(false)
      }
    }
    setLightboxOpen(false)
  }, [editable, root])

  useEffect(() => {
    if (!editable) {
      setSelectedNodeId(null)
      setInspectorNodeId(null)
      setLightboxOpen(false)
    }
  }, [root, editable])

  useEffect(() => {
    if (!editingNodeId) return
    const input = labelInputRef.current
    if (!input) return
    input.focus()
    if (selectAllOnFocus) {
      input.select()
      setSelectAllOnFocus(false)
    }
  }, [editingNodeId, selectAllOnFocus])

  useLayoutEffect(() => {
    const el = labelInputRef.current
    if (!editingNodeId || !el) return
    const minH = Number(el.dataset.minHeight || 34)
    const maxH = Number(el.dataset.maxHeight || 200)
    el.style.height = 'auto'
    const nextH = Math.max(minH, Math.min(maxH, el.scrollHeight + 4))
    el.style.height = `${nextH}px`
  }, [editingNodeId, draftLabel])

  useEffect(() => {
    if (!editingDetailNodeId) return
    detailInputRef.current?.focus()
  }, [editingDetailNodeId])

  const openInlineEditor = useCallback((node: MindmapNode, selectAll = false) => {
    cancelEditRef.current = false
    setSelectedNodeId(node.id)
    setEditingNodeId(node.id)
    setEditingDetailNodeId(null)
    setInspectorNodeId(null)
    setDraftLabel(node.label)
    setSelectAllOnFocus(selectAll)
  }, [])

  const openDetailEditor = useCallback((node: MindmapNode) => {
    setSelectedNodeId(node.id)
    setEditingNodeId(null)
    setEditingDetailNodeId(node.id)
    setInspectorNodeId(null)
    setDraftDetail(node.detail || '')
  }, [])

  const commitInlineEdit = useCallback((refocusViewport = false) => {
    if (cancelEditRef.current) {
      cancelEditRef.current = false
      setEditingNodeId(null)
      return
    }
    if (!editable || !editingNodeId || !onChangeGraph) {
      setEditingNodeId(null)
      return
    }
    const existing = findMindmapNode(root, editingNodeId)
    const trimmed = draftLabel.trim()
    if (existing && trimmed && trimmed !== existing.label) {
      const nextRoot = updateMindmapNode(root, editingNodeId, { label: trimmed })
      onChangeGraph(nextRoot, relations)
    }
    setEditingNodeId(null)
    if (refocusViewport) {
      viewportRef.current?.focus({ preventScroll: true })
    }
  }, [draftLabel, editable, editingNodeId, onChangeGraph, relations, root])

  const commitDetailEdit = useCallback(() => {
    if (!editable || !editingDetailNodeId || !onChangeGraph) {
      setEditingDetailNodeId(null)
      return
    }
    const nextRoot = updateMindmapNode(root, editingDetailNodeId, { detail: draftDetail })
    onChangeGraph(nextRoot, relations)
    setEditingDetailNodeId(null)
  }, [draftDetail, editable, editingDetailNodeId, onChangeGraph, relations, root])

  const handleAddChild = useCallback(
    (parentId: string) => {
      if (!editable || !onChangeGraph) return
      if (collapsedIds.has(parentId)) {
        onToggleCollapse(parentId)
      }
      const { root: nextRoot, relations: nextRelations, newNodeId } = addChildMindmapNode(
        root,
        parentId,
        '新知识点',
        relations,
      )
      onChangeGraph(nextRoot, nextRelations)
      const created = findMindmapNode(nextRoot, newNodeId)
      if (created) openInlineEditor(created, true)
    },
    [collapsedIds, editable, onChangeGraph, onToggleCollapse, openInlineEditor, relations, root],
  )

  const handleAddSibling = useCallback(
    (siblingId: string) => {
      if (!editable || !onChangeGraph) return
      const { root: nextRoot, relations: nextRelations, newNodeId } = addSiblingMindmapNode(
        root,
        siblingId,
        '新分支',
        relations,
      )
      onChangeGraph(nextRoot, nextRelations)
      const created = findMindmapNode(nextRoot, newNodeId)
      if (created) openInlineEditor(created, true)
    },
    [editable, onChangeGraph, openInlineEditor, relations, root],
  )

  const handleDeleteNode = useCallback(
    (nodeId: string) => {
      if (!editable || !onChangeGraph || nodeId === root.id) return
      const { root: nextRoot, relations: nextRelations, fallbackSelectedId } = deleteMindmapNode(
        root,
        relations,
        nodeId,
      )
      onChangeGraph(nextRoot, nextRelations)
      setEditingNodeId(null)
      setSelectedNodeId(fallbackSelectedId)
    },
    [editable, onChangeGraph, relations, root],
  )

  const onViewportKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (!editable) return
    const target = e.target as HTMLElement | null
    const typingInField = Boolean(target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA'))
    if (typingInField) return

    const mod = e.metaKey || e.ctrlKey
    if (mod && e.key.toLowerCase() === 'z') {
      e.preventDefault()
      if (e.shiftKey) onRedo?.()
      else onUndo?.()
      return
    }
    if (mod && e.key.toLowerCase() === 'y') {
      e.preventDefault()
      onRedo?.()
      return
    }
    if (e.key === 'Escape') {
      setEditingNodeId(null)
      setSelectedNodeId(null)
      return
    }
    if (!selectedNode) return
    if (e.key === 'Tab') {
      e.preventDefault()
      handleAddChild(selectedNode.id)
    } else if (e.key === 'Enter' && selectedNode.depth > 0) {
      e.preventDefault()
      handleAddSibling(selectedNode.id)
    } else if (e.key === 'F2') {
      e.preventDefault()
      openInlineEditor(selectedNode, true)
    } else if ((e.key === 'Delete' || e.key === 'Backspace') && selectedNode.depth > 0) {
      e.preventDefault()
      handleDeleteNode(selectedNode.id)
    }
  }

  const applyTransform = useCallback((next: { x: number; y: number; scale: number }) => {
    const cur = transformRef.current
    if (cur.x === next.x && cur.y === next.y && Math.abs(cur.scale - next.scale) < 1e-4) {
      return
    }
    transformRef.current = next
    setTransform(next)
  }, [])

  const fitView = useCallback(() => {
    const el = viewportRef.current
    if (!el) return
    if (el.clientWidth > 0 && el.clientHeight > 0) {
      lastSizeRef.current = { w: el.clientWidth, h: el.clientHeight }
    }
    const vw = el.clientWidth || 720
    const vh = el.clientHeight || 440
    const pad = 20
    const scale = clampScale(Math.min(1.02, (vw - pad * 2) / layout.width, (vh - pad * 2) / layout.height))
    const x = Math.round((vw - layout.width * scale) / 2)
    const y = Math.round((vh - layout.height * scale) / 2)
    applyTransform({ x, y, scale })
  }, [applyTransform, layout.height, layout.width])

  const zoomAt = useCallback(
    (nextScale: number, cx: number, cy: number) => {
      const cur = transformRef.current
      const clamped = clampScale(nextScale)
      const ratio = clamped / cur.scale
      applyTransform({
        x: cx - (cx - cur.x) * ratio,
        y: cy - (cy - cur.y) * ratio,
        scale: clamped,
      })
    },
    [applyTransform],
  )

  useImperativeHandle(
    ref,
    () => ({
      zoomBy: (factor: number) => {
        const el = viewportRef.current
        const cx = (el?.clientWidth || 720) / 2
        const cy = (el?.clientHeight || 440) / 2
        zoomAt(transformRef.current.scale * factor, cx, cy)
      },
      fitView,
    }),
    [fitView, zoomAt],
  )

  useLayoutEffect(() => {
    const modeKey = `${mode}:${expanded}`
    // Never yank zoom/pan while the user is actively editing nodes on canvas.
    if (editable && hasFittedRef.current && lastFitModeRef.current === modeKey) {
      return
    }
    hasFittedRef.current = true
    lastFitModeRef.current = modeKey
    fitView()
  }, [fitView, expanded, mode, editable])

  useEffect(() => {
    const el = viewportRef.current
    if (!el || typeof ResizeObserver === 'undefined') return
    lastSizeRef.current = { w: el.clientWidth, h: el.clientHeight }
    const obs = new ResizeObserver(() => {
      const w = el.clientWidth
      const h = el.clientHeight
      if (w <= 0 || h <= 0) return
      const prev = lastSizeRef.current
      if (Math.abs(w - prev.w) < 2 && Math.abs(h - prev.h) < 2) return
      lastSizeRef.current = { w, h }
      fitView()
    })
    obs.observe(el)
    return () => obs.disconnect()
  }, [fitView])

  useEffect(() => {
    const el = viewportRef.current
    if (!el) return
    const onWheel = (event: globalThis.WheelEvent) => {
      event.preventDefault()
      const rect = el.getBoundingClientRect()
      const factor = event.deltaY < 0 ? 1.12 : 1 / 1.12
      zoomAt(transformRef.current.scale * factor, event.clientX - rect.left, event.clientY - rect.top)
    }
    el.addEventListener('wheel', onWheel, { passive: false })
    return () => el.removeEventListener('wheel', onWheel)
  }, [zoomAt])

  const onMouseDown = (e: MouseEvent<HTMLDivElement>) => {
    if (e.button === 1) e.preventDefault()
  }

  const onPointerDown = (e: PointerEvent<HTMLDivElement>) => {
    if ((e.target as HTMLElement | null)?.closest('[data-mm-interactive="true"]')) return
    if (e.button !== 0 && e.button !== 1) return
    if (e.button === 1) {
      e.preventDefault()
      try {
        e.currentTarget.setPointerCapture(e.pointerId)
      } catch {
        // Ignore synthetic/unsupported capture contexts
      }
      setDragging(true)
    }
    // IMPORTANT: Do NOT call setPointerCapture on button=0 pointerdown!
    // Capturing immediately retargets pointerup/click/dblclick to the viewport div
    // in real browsers, swallowing clicks on child SVG mindmap nodes.
    // Capture is deferred to onPointerMove once pointer travel exceeds 4px.
    dragRef.current = { pointerId: e.pointerId, lastX: e.clientX, lastY: e.clientY, moved: false }
  }

  const onPointerMove = (e: PointerEvent<HTMLDivElement>) => {
    const d = dragRef.current
    if (!d || d.pointerId !== e.pointerId) return
    const dx = e.clientX - d.lastX
    const dy = e.clientY - d.lastY
    if (!d.moved && Math.hypot(dx, dy) < 4) return
    if (!d.moved) {
      d.moved = true
      setDragging(true)
      try {
        if (!e.currentTarget.hasPointerCapture(e.pointerId)) {
          e.currentTarget.setPointerCapture(e.pointerId)
        }
      } catch {
        // Ignore synthetic/unsupported capture contexts
      }
    }
    d.lastX = e.clientX
    d.lastY = e.clientY
    const cur = transformRef.current
    applyTransform({ ...cur, x: cur.x + dx, y: cur.y + dy })
  }

  const onPointerUp = (e: PointerEvent<HTMLDivElement>) => {
    const d = dragRef.current
    if (!d || d.pointerId !== e.pointerId) return
    if (d.moved) {
      suppressNodeClick.current = true
      window.setTimeout(() => {
        suppressNodeClick.current = false
      }, 0)
    }
    dragRef.current = null
    setDragging(false)
    try {
      if (e.currentTarget.hasPointerCapture(e.pointerId)) {
        e.currentTarget.releasePointerCapture(e.pointerId)
      }
    } catch {
      // Ignore synthetic/unsupported capture contexts
    }
  }

  const palettes = dark ? DARK_PALETTES : LIGHT_PALETTES
  const rootBg = dark ? '#EEEAE2' : '#171614'
  const rootFg = dark ? '#131210' : '#FBFAF6'
  const surfaceBg = dark ? '#24211D' : '#FFFFFF'
  const relStroke = dark ? '#E4AC57' : '#B4691E'
  const relPillBg = dark ? '#2D2418' : '#FDF6E9'
  const badgeBg = dark ? '#3B2D19' : '#FBF1DF'
  const badgeStroke = dark ? '#8C6830' : '#D9B67C'
  const badgeFg = dark ? '#F0C77B' : '#8A540C'

  const resolvedSelectedImg = useMemo(() => {
    if (!inspectorNode?.imageUrl || !isSafeMindmapImageUrl(inspectorNode.imageUrl)) return ''
    return resolveImageSrc ? resolveImageSrc(inspectorNode.imageUrl) : inspectorNode.imageUrl
  }, [inspectorNode, resolveImageSrc])

  const selectedMaterialId = useMemo(() => {
    if (!inspectorNode) return null
    if (inspectorNode.materialId && inspectorNode.materialId > 0) return inspectorNode.materialId
    if (inspectorNode.imageUrl) return extractMaterialIdFromImageUrl(inspectorNode.imageUrl)
    return null
  }, [inspectorNode])

  const hasAnyFocus = Boolean(hoveredNodeId || hoveredRelId)

  return (
    <div
      ref={viewportRef}
      className={s.viewport}
      tabIndex={editable ? 0 : undefined}
      data-expanded={expanded || undefined}
      data-dragging={dragging || undefined}
      data-editable={editable || undefined}
      onKeyDown={onViewportKeyDown}
      onMouseDown={onMouseDown}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerUp}
    >
      <svg
        className={s.svg}
        role="img"
        aria-label={`思维导图：${root.label}`}
        onClick={() => {
          if (!editable || suppressNodeClick.current) return
          setEditingDetailNodeId(null)
          setSelectedNodeId(null)
        }}
      >
        <defs>
          <marker
            id={`mm-arrow-${markerUid}`}
            viewBox="0 0 10 10"
            refX="8"
            refY="5"
            markerWidth="6"
            markerHeight="6"
            orient="auto-start-reverse"
          >
            <path d="M 0 1.5 L 9 5 L 0 8.5 z" fill={relStroke} />
          </marker>
        </defs>
        <g transform={`translate(${transform.x}, ${transform.y}) scale(${transform.scale})`}>
          <g>
            {layout.edges.map(edge => {
              const pal = palettes[Math.max(0, edge.branchIndex) % palettes.length]
              const sw = edge.depth === 1 ? 2.2 : edge.depth === 2 ? 1.6 : 1.25
              return (
                <path
                  key={edge.id}
                  d={bezierPath(edge)}
                  fill="none"
                  stroke={pal.accent}
                  strokeOpacity={edge.depth === 1 ? 0.65 : 0.45}
                  strokeWidth={sw}
                  strokeLinecap="round"
                />
              )
            })}
          </g>

          {layout.relations.length > 0 && (
            <g className={s.relationsLayer}>
              {layout.relations.map(rel => {
                const emphasized =
                  hoveredRelId === rel.id
                  || (hoveredNodeId !== null && (rel.fromId === hoveredNodeId || rel.toId === hoveredNodeId))
                const opacity = !hasAnyFocus ? 0.72 : emphasized ? 1 : 0.22
                const lw = rel.label ? Math.max(36, measureTextPx(rel.label, 10.5, 500) + 14) : 0
                return (
                  <g
                    key={rel.id}
                    className={s.relationGroup}
                    onMouseEnter={() => setHoveredRelId(rel.id)}
                    onMouseLeave={() => setHoveredRelId(prev => (prev === rel.id ? null : prev))}
                  >
                    <path
                      d={rel.path}
                      fill="none"
                      stroke={relStroke}
                      strokeOpacity={opacity}
                      strokeWidth={emphasized ? 2 : 1.45}
                      strokeDasharray="5 3.5"
                      markerEnd={`url(#mm-arrow-${markerUid})`}
                    />
                    {rel.label && (
                      <g opacity={opacity}>
                        <rect
                          x={rel.midX - lw / 2}
                          y={rel.midY - 10}
                          width={lw}
                          height={20}
                          rx={10}
                          fill={relPillBg}
                          stroke={relStroke}
                          strokeOpacity={0.55}
                          strokeWidth={1}
                        />
                        <text
                          x={rel.midX}
                          y={rel.midY + 3.5}
                          textAnchor="middle"
                          fontSize={10.5}
                          fontWeight={500}
                          fill={relStroke}
                        >
                          {rel.label}
                        </text>
                      </g>
                    )}
                  </g>
                )
              })}
            </g>
          )}

          <g>
            {layout.nodes.map(item => {
              const {
                node, side, x, y, w, h, lines, lineHeight, fontSize, fontWeight,
                hasImage, hasDetail, badgeW, collapsed, hiddenCount,
              } = item
              const pal = palettes[Math.max(0, node.branchIndex) % palettes.length]
              const hasChildren = node.children.length > 0 && node.depth > 0
              const hasInspector = hasImage || hasDetail
              const isLeft = side === -1
              const toggleX = isLeft ? x - 9 : x + w + 9
              const toggleY = node.depth >= 3 ? y + h - 2 : y + h / 2
              const firstY = multilineTextStartY(y, h, lines.length, lineHeight, fontSize)
              const badgeBoxW = hasImage ? 22 : 18
              const badgeX = isLeft ? x + 5 : x + w - badgeBoxW - 5
              const badgeY = y + (h - 16) / 2
              const isSelected = selectedNode?.id === node.id

              const renderLines = (tx: number) =>
                lines.map((line, idx) => (
                  <tspan key={idx} x={tx} dy={idx === 0 ? 0 : lineHeight}>
                    {line}
                  </tspan>
                ))

              return (
                <g
                  key={node.id}
                  className={s.nodeGroup}
                  data-node-id={node.id}
                  data-collapsible={hasChildren || hasInspector || undefined}
                  data-editable={editable || undefined}
                  data-selected={isSelected || undefined}
                  onMouseEnter={() => setHoveredNodeId(node.id)}
                  onMouseLeave={() => setHoveredNodeId(prev => (prev === node.id ? null : prev))}
                  onClick={ev => {
                    if (suppressNodeClick.current) return
                    if (editable) {
                      ev.stopPropagation()
                      setSelectedNodeId(node.id)
                      setInspectorNodeId(null)
                      if (editingDetailNodeId && editingDetailNodeId !== node.id) {
                        setEditingDetailNodeId(null)
                      }
                      viewportRef.current?.focus({ preventScroll: true })
                      return
                    }
                    if (hasChildren) {
                      onToggleCollapse(node.id)
                    } else if (hasInspector) {
                      setInspectorNodeId(prev => (prev === node.id ? null : node.id))
                    }
                  }}
                  onDoubleClick={ev => {
                    ev.stopPropagation()
                    if (editable) {
                      openInlineEditor(node, false)
                    } else if (onRequestEdit) {
                      pendingEditNodeIdRef.current = node.id
                      onRequestEdit()
                    }
                  }}
                >
                  {isSelected && editable && (
                    <rect
                      x={x - 3}
                      y={y - 3}
                      width={w + 6}
                      height={h + 6}
                      rx={node.depth === 0 ? 15 : 10}
                      fill="none"
                      stroke={dark ? '#3898FF' : '#007AFF'}
                      strokeWidth={2}
                      strokeOpacity={0.88}
                      pointerEvents="none"
                    />
                  )}
                  {node.depth === 0 ? (
                    <>
                      <rect className={s.nodeBox} x={x} y={y} width={w} height={h} rx={12} fill={rootBg} />
                      <text
                        x={x + (w - badgeW) / 2}
                        y={firstY}
                        textAnchor="middle"
                        fontSize={fontSize}
                        fontWeight={fontWeight}
                        fill={rootFg}
                        style={{ fontFamily: 'var(--mx-font-serif)' }}
                      >
                        {renderLines(x + (w - badgeW) / 2)}
                      </text>
                    </>
                  ) : node.depth === 1 ? (
                    <>
                      <rect
                        className={s.nodeBox}
                        x={x}
                        y={y}
                        width={w}
                        height={h}
                        rx={9}
                        fill={pal.soft}
                        stroke={isSelected ? pal.accent : pal.border}
                        strokeWidth={isSelected ? 1.6 : 1}
                      />
                      <rect
                        x={isLeft ? x + w - 3.5 : x}
                        y={y + 6}
                        width={3.5}
                        height={h - 12}
                        rx={2}
                        fill={pal.accent}
                      />
                      <text
                        x={isLeft ? x + w - 14 : x + 14}
                        y={firstY}
                        textAnchor={isLeft ? 'end' : 'start'}
                        fontSize={fontSize}
                        fontWeight={fontWeight}
                        fill={pal.text}
                      >
                        {renderLines(isLeft ? x + w - 14 : x + 14)}
                      </text>
                    </>
                  ) : node.depth === 2 ? (
                    <>
                      <rect
                        className={s.nodeBox}
                        x={x}
                        y={y}
                        width={w}
                        height={h}
                        rx={7}
                        fill={surfaceBg}
                        stroke={isSelected ? pal.accent : pal.border}
                        strokeWidth={isSelected ? 1.6 : 1}
                      />
                      <circle cx={isLeft ? x + w - 11 : x + 11} cy={y + h / 2} r={2.6} fill={pal.accent} />
                      <text
                        x={isLeft ? x + w - 20 : x + 20}
                        y={firstY}
                        textAnchor={isLeft ? 'end' : 'start'}
                        fontSize={fontSize}
                        fontWeight={fontWeight}
                        fill={pal.leafText}
                      >
                        {renderLines(isLeft ? x + w - 20 : x + 20)}
                      </text>
                    </>
                  ) : (
                    <>
                      <rect
                        className={s.nodeBox}
                        x={x}
                        y={y}
                        width={w}
                        height={h}
                        rx={6}
                        pointerEvents="all"
                        fill={
                          isSelected && editable
                            ? (dark ? 'rgba(56, 152, 255, 0.14)' : 'rgba(0, 122, 255, 0.07)')
                            : 'transparent'
                        }
                      />
                      <line
                        x1={x}
                        y1={y + h - 2}
                        x2={x + w}
                        y2={y + h - 2}
                        stroke={isSelected ? pal.accent : pal.border}
                        strokeWidth={isSelected ? 1.8 : 1.25}
                      />
                      <text
                        x={isLeft ? x + w - 6 : x + 6}
                        y={firstY}
                        textAnchor={isLeft ? 'end' : 'start'}
                        fontSize={fontSize}
                        fontWeight={fontWeight}
                        fill={pal.leafText}
                      >
                        {renderLines(isLeft ? x + w - 6 : x + 6)}
                      </text>
                    </>
                  )}

                  {hasInspector && (
                    <g
                      className={s.metaBadge}
                      role="button"
                      tabIndex={0}
                      aria-label={hasImage ? `查看配图：${node.label}` : `查看节点说明：${node.label}`}
                      onClick={ev => {
                        ev.stopPropagation()
                        if (suppressNodeClick.current) return
                        setInspectorNodeId(prev => (prev === node.id ? null : node.id))
                      }}
                    >
                      <rect
                        x={badgeX}
                        y={badgeY}
                        width={badgeBoxW}
                        height={16}
                        rx={5}
                        fill={badgeBg}
                        stroke={badgeStroke}
                        strokeWidth={0.9}
                      />
                      <text
                        x={badgeX + badgeBoxW / 2}
                        y={badgeY + 11.5}
                        textAnchor="middle"
                        fontSize={9.5}
                        fontWeight={600}
                        fill={badgeFg}
                      >
                        {hasImage ? '图' : '注'}
                      </text>
                    </g>
                  )}

                  {hasChildren && (
                    <g
                      transform={`translate(${toggleX}, ${toggleY})`}
                      onClick={ev => {
                        if (!editable) return
                        ev.stopPropagation()
                        if (!suppressNodeClick.current) onToggleCollapse(node.id)
                      }}
                    >
                      <circle
                        className={s.toggleCircle}
                        r={8}
                        fill={collapsed ? pal.accent : surfaceBg}
                        stroke={pal.accent}
                        strokeWidth={1.2}
                      />
                      <text
                        x={0}
                        y={3.2}
                        textAnchor="middle"
                        fontSize={collapsed ? 9 : 11}
                        fontWeight={600}
                        fill={collapsed ? '#FFFFFF' : pal.accent}
                      >
                        {collapsed ? `+${hiddenCount}` : '−'}
                      </text>
                    </g>
                  )}
                </g>
              )
            })}
          </g>
        </g>
      </svg>

      {(relations.length > 0 || (editable && (canUndo || canRedo))) && (
        <div className={s.bottomLeftBar} data-mm-interactive="true">
          {relations.length > 0 && (
            <button
              type="button"
              className={s.relToggle}
              style={{ position: 'static' }}
              data-active={showRelations || undefined}
              onClick={() => setShowRelations(v => !v)}
              title={showRelations ? '隐藏跨分支关联线' : '显示跨分支关联线'}
            >
              <GitCompareArrows size={12} aria-hidden />
              <span>关联线 ({relations.length})</span>
            </button>
          )}
          {editable && (canUndo || canRedo) && (
            <div className={s.historyPill} role="group" aria-label="撤销与重做">
              {onUndo && (
                <button
                  type="button"
                  className={s.microBtn}
                  disabled={!canUndo}
                  onClick={onUndo}
                  title="撤销 (Ctrl+Z)"
                  aria-label="撤销"
                >
                  <Undo2 size={12} strokeWidth={1.6} aria-hidden />
                </button>
              )}
              {onRedo && (
                <button
                  type="button"
                  className={s.microBtn}
                  disabled={!canRedo}
                  onClick={onRedo}
                  title="重做 (Ctrl+Shift+Z)"
                  aria-label="重做"
                >
                  <Redo2 size={12} strokeWidth={1.6} aria-hidden />
                </button>
              )}
            </div>
          )}
        </div>
      )}

      {editable && selectedNode && selectedLayoutItem && !editingNode && !editingDetailNode && (() => {
        const vpW = viewportRef.current?.clientWidth || 720
        const screenX = transform.x + selectedLayoutItem.x * transform.scale
        const screenY = transform.y + selectedLayoutItem.y * transform.scale
        const screenW = selectedLayoutItem.w * transform.scale
        const screenH = selectedLayoutItem.h * transform.scale
        const centerX = Math.max(108, Math.min(vpW - 108, screenX + screenW / 2))
        const topY = screenY > 44 ? screenY - 36 : screenY + screenH + 8
        return (
          <div
            className={s.nodeMicroBar}
            style={{ left: `${Math.round(centerX)}px`, top: `${Math.round(topY)}px` }}
            data-mm-interactive="true"
            role="toolbar"
            aria-label="节点快捷操作"
          >
            <button
              type="button"
              className={s.microBtn}
              onClick={() => handleAddChild(selectedNode.id)}
              title="新增子节点 (Tab)"
            >
              <Plus size={12} strokeWidth={1.8} aria-hidden />
              <span>子节点</span>
            </button>
            {selectedNode.depth > 0 && (
              <button
                type="button"
                className={s.microBtn}
                onClick={() => handleAddSibling(selectedNode.id)}
                title="新增同级分支 (Enter)"
              >
                <GitBranchPlus size={11.5} strokeWidth={1.6} aria-hidden />
                <span>同级</span>
              </button>
            )}
            <span className={s.microSep} aria-hidden />
            <button
              type="button"
              className={s.microBtn}
              onClick={() => openDetailEditor(selectedNode)}
              title="补充/修改节点备注"
              aria-label="节点备注"
            >
              <FileText size={11.5} strokeWidth={1.6} aria-hidden />
              <span>注</span>
            </button>
            {selectedNode.depth > 0 && (
              <button
                type="button"
                className={`${s.microBtn} ${s.microBtnDanger}`}
                onClick={() => handleDeleteNode(selectedNode.id)}
                title="删除节点 (Delete)"
                aria-label="删除"
              >
                <Trash2 size={11.5} strokeWidth={1.6} aria-hidden />
              </button>
            )}
          </div>
        )
      })()}

      {editingNode && editingLayoutItem && (() => {
        const vpW = viewportRef.current?.clientWidth || 720
        const vpH = viewportRef.current?.clientHeight || 440
        const screenX = transform.x + editingLayoutItem.x * transform.scale
        const screenY = transform.y + editingLayoutItem.y * transform.scale
        const maxBoxW = Math.max(180, Math.min(340, vpW - 20))
        const boxW = Math.min(maxBoxW, Math.max(editingLayoutItem.w * transform.scale + 36, 200))
        const minBoxH = Math.max(Math.round(editingLayoutItem.h * transform.scale), 34)
        const left = Math.max(8, Math.min(vpW - boxW - 8, screenX - 4))
        const top = Math.max(8, Math.min(vpH - minBoxH - 16, screenY))
        const maxBoxH = Math.max(minBoxH + 24, Math.min(220, vpH - top - 14))
        const fs = Math.max(12.5, Math.min(18, Math.round(editingLayoutItem.fontSize * transform.scale)))
        return (
          <textarea
            ref={labelInputRef}
            rows={1}
            className={s.inlineNodeInput}
            style={{
              left: `${Math.round(left)}px`,
              top: `${Math.round(top)}px`,
              width: `${Math.round(boxW)}px`,
              minHeight: `${minBoxH}px`,
              maxHeight: `${Math.round(maxBoxH)}px`,
              fontSize: `${fs}px`,
              fontWeight: editingLayoutItem.fontWeight,
            }}
            data-min-height={minBoxH}
            data-max-height={Math.round(maxBoxH)}
            data-mm-interactive="true"
            aria-label="编辑节点文字"
            value={draftLabel}
            onChange={e => setDraftLabel(e.target.value)}
            onBlur={() => commitInlineEdit(false)}
            onKeyDown={e => {
              if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault()
                commitInlineEdit(true)
              } else if (e.key === 'Tab' && !e.nativeEvent.isComposing) {
                e.preventDefault()
                const curId = editingNode.id
                const trimmed = draftLabel.trim()
                const baseRoot = trimmed && trimmed !== editingNode.label
                  ? updateMindmapNode(root, curId, { label: trimmed })
                  : root
                if (collapsedIds.has(curId)) onToggleCollapse(curId)
                const { root: nextRoot, relations: nextRels, newNodeId } = addChildMindmapNode(
                  baseRoot,
                  curId,
                  '新知识点',
                  relations,
                )
                onChangeGraph?.(nextRoot, nextRels)
                const created = findMindmapNode(nextRoot, newNodeId)
                if (created) openInlineEditor(created, true)
              } else if (e.key === 'Escape') {
                e.preventDefault()
                cancelEditRef.current = true
                setEditingNodeId(null)
                viewportRef.current?.focus({ preventScroll: true })
              }
            }}
          />
        )
      })()}

      {editingDetailNode && editingDetailLayoutItem && (() => {
        const vpW = viewportRef.current?.clientWidth || 720
        const vpH = viewportRef.current?.clientHeight || 440
        const screenX = transform.x + editingDetailLayoutItem.x * transform.scale
        const screenY = transform.y + (editingDetailLayoutItem.y + editingDetailLayoutItem.h) * transform.scale
        const left = Math.max(10, Math.min(vpW - 258, screenX))
        const top = Math.max(10, Math.min(vpH - 116, screenY + 8))
        return (
          <div
            className={s.noteMiniPopover}
            style={{ left: `${Math.round(left)}px`, top: `${Math.round(top)}px` }}
            data-mm-interactive="true"
            role="dialog"
            aria-label={`节点备注：${editingDetailNode.label}`}
          >
            <textarea
              ref={detailInputRef}
              className={s.noteMiniInput}
              aria-label="编辑节点说明"
              rows={2}
              value={draftDetail}
              onChange={e => setDraftDetail(e.target.value)}
              onKeyDown={e => {
                if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
                  e.preventDefault()
                  commitDetailEdit()
                } else if (e.key === 'Escape') {
                  e.preventDefault()
                  setEditingDetailNodeId(null)
                }
              }}
              placeholder="补充该节点的说明或要点…"
            />
            <div className={s.noteMiniFoot}>
              <button type="button" className={s.microBtn} onClick={() => setEditingDetailNodeId(null)}>
                取消
              </button>
              <button
                type="button"
                className={`${s.microBtn} ${s.microBtnPrimary}`}
                onClick={commitDetailEdit}
              >
                <Check size={11} strokeWidth={1.9} aria-hidden />
                <span>保存备注</span>
              </button>
            </div>
          </div>
        )
      })()}

      {inspectorNode && !editingNode && !editingDetailNode && (
        <div
          className={s.inspectorCard}
          data-mm-interactive="true"
          role="dialog"
          aria-label={`节点详情：${inspectorNode.label}`}
        >
          <div className={s.inspectorHead}>
            <span className={s.inspectorTitle}>
              {resolvedSelectedImg && <ImageIcon size={13} aria-hidden />}
              <span>{inspectorNode.label}</span>
            </span>
            <button
              type="button"
              className={s.inspectorClose}
              aria-label="关闭节点详情"
              onClick={() => setInspectorNodeId(null)}
            >
              <X size={13} />
            </button>
          </div>
          {resolvedSelectedImg && (
            <div className={s.inspectorImageWrap}>
              <img
                src={resolvedSelectedImg}
                alt={inspectorNode.imageLabel || inspectorNode.label}
                className={s.inspectorImage}
                onClick={() => setLightboxOpen(true)}
              />
              <button
                type="button"
                className={s.inspectorZoomBtn}
                onClick={() => setLightboxOpen(true)}
                aria-label="放大查看原图"
                title="放大查看原图"
              >
                <Maximize2 size={12} />
              </button>
            </div>
          )}
          {inspectorNode.imageLabel && (
            <div className={s.inspectorCaption}>{inspectorNode.imageLabel}</div>
          )}
          {inspectorNode.detail && (
            <p className={s.inspectorDetail}>{inspectorNode.detail}</p>
          )}
          {selectedMaterialId && onOpenMaterial && (
            <button
              type="button"
              className={s.inspectorLink}
              onClick={() => onOpenMaterial(selectedMaterialId)}
            >
              <ExternalLink size={12} aria-hidden />
              <span>打开关联资料</span>
            </button>
          )}
        </div>
      )}

      {resolvedSelectedImg && (
        <ImageLightbox
          open={lightboxOpen}
          src={resolvedSelectedImg}
          alt={inspectorNode?.imageLabel || inspectorNode?.label}
          caption={inspectorNode?.detail || inspectorNode?.imageLabel}
          materialId={selectedMaterialId}
          onOpenMaterial={onOpenMaterial}
          onClose={() => setLightboxOpen(false)}
        />
      )}

      <span className={s.hint}>
        {editable
          ? `双击改字 · Tab 子节点 · Enter 同级 · ${Math.round(transform.scale * 100)}%`
          : `双击节点可编辑 · 滚轮缩放 · ${Math.round(transform.scale * 100)}%`}
      </span>
    </div>
  )
})
