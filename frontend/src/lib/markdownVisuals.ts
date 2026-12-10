export interface VisualMarkdownBlock {
  index: number
  lang: string
  code: string
  fence: string
  info: string
  start: number
  end: number
}

const VISUAL_LANG_RE = /^(?:mermaid|mindmap|mmd)\b/i
const UNLABELED_MERMAID_LANG_RE = /^(?:|text|txt|plaintext|markdown|md)$/i
const MERMAID_BODY_HEADER_RE = /^\s*(?:mindmap|flowchart|graph|sequenceDiagram|stateDiagram(?:-v2)?|classDiagram|erDiagram)\b/i

/**
 * Extract fenced Mermaid / Mindmap visual blocks from a Markdown document,
 * preserving exact character ranges so edits can be written back safely.
 */
export function extractVisualMarkdownBlocks(markdown: string | null | undefined): VisualMarkdownBlock[] {
  if (!markdown) return []
  const blocks: VisualMarkdownBlock[] = []
  const lines = markdown.split('\n')

  let pos = 0
  let inFence = false
  let fenceChar = ''
  let fenceLen = 0
  let fenceStr = ''
  let fenceInfo = ''
  let fenceLang = ''
  let blockStart = 0
  let bodyLines: string[] = []

  for (let i = 0; i < lines.length; i++) {
    const rawLine = lines[i]
    const cleanLine = rawLine.endsWith('\r') ? rawLine.slice(0, -1) : rawLine
    const lineStart = pos
    const lineEnd = pos + rawLine.length
    pos = lineEnd + 1

    if (!inFence) {
      const open = /^\s{0,3}(`{3,}|~{3,})([^\r\n]*)$/.exec(cleanLine)
      if (open) {
        inFence = true
        fenceStr = open[1]
        fenceChar = open[1][0]
        fenceLen = open[1].length
        fenceInfo = open[2].trim()
        fenceLang = (fenceInfo.split(/[\s{]/)[0] || '').toLowerCase()
        blockStart = lineStart
        bodyLines = []
      }
      continue
    }

    const closeRe = new RegExp(`^\\s{0,3}${fenceChar === '`' ? '`' : '~'}{${fenceLen},}\\s*$`)
    if (closeRe.test(cleanLine)) {
      const code = bodyLines.join('\n')
      const isExplicit = VISUAL_LANG_RE.test(fenceLang)
      const isImplicit = UNLABELED_MERMAID_LANG_RE.test(fenceLang) && MERMAID_BODY_HEADER_RE.test(code)
      if (isExplicit || isImplicit) {
        blocks.push({
          index: blocks.length,
          lang: isExplicit ? (fenceLang === 'mmd' ? 'mermaid' : fenceLang) : 'mermaid',
          code,
          fence: fenceStr,
          info: fenceInfo,
          start: blockStart,
          end: lineEnd,
        })
      }
      inFence = false
      bodyLines = []
      continue
    }

    bodyLines.push(cleanLine)
  }

  return blocks
}

export function hasVisualMarkdownBlocks(markdown: string | null | undefined): boolean {
  return extractVisualMarkdownBlocks(markdown).length > 0
}

function normalizeCompare(src: string): string {
  return src.replace(/\r\n/g, '\n').trim()
}

/**
 * Replace a specific Mermaid / Mindmap fenced block inside a Markdown document.
 * Matches by original source text (normalized), falling back to the sole mindmap block
 * when only one exists. Returns null when no target block is found.
 */
export function replaceMindmapBlockInMarkdown(
  markdown: string,
  nextSource: string,
  prevSource?: string,
): string | null {
  const blocks = extractVisualMarkdownBlocks(markdown)
  if (blocks.length === 0) return null

  const targetPrev = prevSource ? normalizeCompare(prevSource) : ''
  let target = targetPrev
    ? blocks.find(b => {
        const cmp = normalizeCompare(b.code)
        return cmp === targetPrev || (`mindmap\n${cmp}` === targetPrev) || (cmp === `mindmap\n${targetPrev}`)
      })
    : undefined

  if (!target) {
    const mindmapBlocks = blocks.filter(
      b => b.lang === 'mindmap' || /^\s*mindmap\b/i.test(b.code),
    )
    if (mindmapBlocks.length === 1) target = mindmapBlocks[0]
    else if (blocks.length === 1) target = blocks[0]
  }

  if (!target) return null

  const cleanNext = nextSource.replace(/\r\n/g, '\n').trimEnd()
  const langTag = target.info || (target.lang === 'mindmap' ? 'mindmap' : 'mermaid')
  const replacement = `${target.fence}${langTag}\n${cleanNext}\n${target.fence}`
  return `${markdown.slice(0, target.start)}${replacement}${markdown.slice(target.end)}`
}

/**
 * Slice long Markdown content safely without cutting through the middle of an
 * open fenced code/Mermaid block (extending past the closing fence when needed).
 */
export function sliceMarkdownSafely(content: string, limit: number): string {
  if (content.length <= limit) return content

  const lines = content.split('\n')
  let pos = 0
  let inFence = false
  let fenceChar = ''
  let fenceLen = 0
  let cutPos = limit

  for (let i = 0; i < lines.length; i++) {
    const rawLine = lines[i]
    const cleanLine = rawLine.endsWith('\r') ? rawLine.slice(0, -1) : rawLine
    const lineStart = pos
    const lineEnd = pos + rawLine.length
    pos = lineEnd + 1

    if (!inFence) {
      const open = /^\s{0,3}(`{3,}|~{3,})/.exec(cleanLine)
      if (open) {
        inFence = true
        fenceChar = open[1][0]
        fenceLen = open[1].length
      }
    } else {
      const closeRe = new RegExp(`^\\s{0,3}${fenceChar === '`' ? '`' : '~'}{${fenceLen},}\\s*$`)
      if (closeRe.test(cleanLine)) {
        inFence = false
        if (lineEnd >= limit) {
          cutPos = Math.min(content.length, lineEnd)
          break
        }
      }
    }

    if (!inFence && lineStart >= limit) {
      cutPos = lineStart
      break
    }

    // Safety cap: if an unclosed fence extends more than 24,000 chars past limit, stop cleanly
    if (inFence && lineEnd - limit > 24_000) {
      cutPos = limit
      break
    }
  }

  return content.slice(0, cutPos)
}
