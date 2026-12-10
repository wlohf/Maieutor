import type { MindmapNode, MindmapRelation } from './MindmapCanvas'

/** Sanitize a node label while preserving explicit multi-line breaks (`\n`). */
export function sanitizeNodeLabel(raw: string): string {
  const lines = String(raw || '')
    .replace(/\r\n?/g, '\n')
    .replace(/<br\s*\/?>/gi, '\n')
    .split('\n')
    .map(line =>
      line
        .replace(/[\t`]+/g, ' ')
        .replace(/\s+/g, ' ')
        .trim(),
    )
    .filter(Boolean)
  if (lines.length === 0) return '未命名节点'
  return lines
    .join('\n')
    .replace(/\(/g, '（')
    .replace(/\)/g, '）')
    .replace(/\[/g, '【')
    .replace(/\]/g, '】')
    .replace(/\{/g, '｛')
    .replace(/\}/g, '｝')
    .replace(/"/g, "'")
    .slice(0, 160)
}

function encodeMermaidLabel(label: string): string {
  return sanitizeNodeLabel(label).replace(/\n+/g, '<br/>')
}

function sanitizeMetaSegment(raw: string, maxLen = 280): string {
  return String(raw || '')
    .replace(/[\r\n\t]+/g, ' ')
    .replace(/\s+/g, ' ')
    .replace(/\|/g, '｜')
    .trim()
    .slice(0, maxLen)
}

/**
 * Deep-clone a mindmap tree, re-normalize `depth` / `branchIndex`, and assign
 * deterministic pre-order DFS IDs (`n0`, `n1`, ...) matching `parseMermaidMindmapWithMeta`.
 * Returns the normalized tree plus an `oldId -> newId` map so relations & selections stay exact.
 */
export function normalizeMindmapTreeWithMap(root: MindmapNode): {
  root: MindmapNode
  idMap: Map<string, string>
} {
  let seq = 0
  const idMap = new Map<string, string>()

  const cloneNode = (node: MindmapNode, depth: number, branchIndex: number): MindmapNode => {
    const nextId = `n${seq++}`
    idMap.set(node.id, nextId)
    return {
      ...node,
      id: nextId,
      depth,
      branchIndex,
      children: (node.children || []).map((child, idx) =>
        cloneNode(child, depth + 1, depth === 0 ? idx : branchIndex),
      ),
    }
  }
  return { root: cloneNode(root, 0, -1), idMap }
}

export function normalizeMindmapTree(root: MindmapNode): MindmapNode {
  return normalizeMindmapTreeWithMap(root).root
}

function remapRelations(
  relations: MindmapRelation[],
  idMap: Map<string, string>,
): MindmapRelation[] {
  return relations
    .map(rel => {
      const from = idMap.get(rel.from)
      const to = idMap.get(rel.to)
      if (!from || !to || from === to) return null
      return { ...rel, from, to }
    })
    .filter((r): r is MindmapRelation => r !== null)
}

export function findMindmapNode(root: MindmapNode, nodeId: string): MindmapNode | null {
  if (root.id === nodeId) return root
  for (const child of root.children) {
    const hit = findMindmapNode(child, nodeId)
    if (hit) return hit
  }
  return null
}

export function findMindmapParent(root: MindmapNode, nodeId: string): MindmapNode | null {
  for (const child of root.children) {
    if (child.id === nodeId) return root
    const hit = findMindmapParent(child, nodeId)
    if (hit) return hit
  }
  return null
}

export function updateMindmapNode(
  root: MindmapNode,
  nodeId: string,
  patch: { label?: string; detail?: string },
): MindmapNode {
  const walk = (node: MindmapNode): MindmapNode => {
    if (node.id === nodeId) {
      const nextLabel =
        patch.label !== undefined ? sanitizeNodeLabel(patch.label) : node.label
      const nextDetail =
        patch.detail !== undefined
          ? patch.detail.trim() || undefined
          : node.detail
      return {
        ...node,
        label: nextLabel,
        detail: nextDetail,
        children: node.children.map(walk),
      }
    }
    return {
      ...node,
      children: node.children.map(walk),
    }
  }
  return normalizeMindmapTree(walk(root))
}

export function addChildMindmapNode(
  root: MindmapNode,
  parentId: string,
  label = '新知识点',
  relations: MindmapRelation[] = [],
): { root: MindmapNode; relations: MindmapRelation[]; newNodeId: string } {
  const sentinelId = '__new_child_node__'
  let inserted = false
  const walk = (node: MindmapNode): MindmapNode => {
    if (node.id === parentId) {
      inserted = true
      const child: MindmapNode = {
        id: sentinelId,
        label: sanitizeNodeLabel(label),
        depth: node.depth + 1,
        branchIndex: node.depth === 0 ? node.children.length : node.branchIndex,
        children: [],
      }
      return {
        ...node,
        children: [...node.children, child],
      }
    }
    return {
      ...node,
      children: node.children.map(walk),
    }
  }
  const { root: normalized, idMap } = normalizeMindmapTreeWithMap(walk(root))
  const mappedNewId = inserted ? (idMap.get(sentinelId) ?? parentId) : (idMap.get(parentId) ?? normalized.id)
  return {
    root: normalized,
    relations: remapRelations(relations, idMap),
    newNodeId: mappedNewId,
  }
}

export function addSiblingMindmapNode(
  root: MindmapNode,
  siblingId: string,
  label = '新分支',
  relations: MindmapRelation[] = [],
): { root: MindmapNode; relations: MindmapRelation[]; newNodeId: string } {
  if (root.id === siblingId) {
    return addChildMindmapNode(root, root.id, label, relations)
  }
  const sentinelId = '__new_sibling_node__'
  let inserted = false
  const walk = (node: MindmapNode): MindmapNode => {
    const idx = node.children.findIndex(c => c.id === siblingId)
    if (idx !== -1) {
      inserted = true
      const nextChildren = [...node.children]
      nextChildren.splice(idx + 1, 0, {
        id: sentinelId,
        label: sanitizeNodeLabel(label),
        depth: node.depth + 1,
        branchIndex: node.depth === 0 ? idx + 1 : node.branchIndex,
        children: [],
      })
      return { ...node, children: nextChildren }
    }
    return { ...node, children: node.children.map(walk) }
  }
  const { root: normalized, idMap } = normalizeMindmapTreeWithMap(walk(root))
  const mappedNewId = inserted ? (idMap.get(sentinelId) ?? siblingId) : (idMap.get(siblingId) ?? normalized.id)
  return {
    root: normalized,
    relations: remapRelations(relations, idMap),
    newNodeId: mappedNewId,
  }
}

export function deleteMindmapNode(
  root: MindmapNode,
  relations: MindmapRelation[],
  nodeId: string,
): { root: MindmapNode; relations: MindmapRelation[]; fallbackSelectedId: string } {
  if (root.id === nodeId) {
    return { root, relations, fallbackSelectedId: root.id }
  }
  const parent = findMindmapParent(root, nodeId)
  const walk = (node: MindmapNode): MindmapNode => ({
    ...node,
    children: node.children.filter(c => c.id !== nodeId).map(walk),
  })
  const { root: nextRoot, idMap } = normalizeMindmapTreeWithMap(walk(root))
  const nextRelations = remapRelations(relations, idMap)
  const fallbackSelectedId = (parent ? idMap.get(parent.id) : undefined) ?? nextRoot.id
  return {
    root: nextRoot,
    relations: nextRelations,
    fallbackSelectedId,
  }
}

export function countMindmapNodes(root: MindmapNode): number {
  return 1 + root.children.reduce((acc, c) => acc + countMindmapNodes(c), 0)
}

export function computeMindmapMaxDepth(root: MindmapNode): number {
  if (root.children.length === 0) return root.depth
  return Math.max(...root.children.map(computeMindmapMaxDepth))
}

/** Serialize a MindmapNode tree + relations back into valid Mermaid mindmap source. */
export function serializeMindmapToMermaid(
  root: MindmapNode,
  relations: MindmapRelation[] = [],
): string {
  const lines: string[] = [
    'mindmap',
    `  root((${encodeMermaidLabel(root.label)}))`,
  ]
  const imgLines: string[] = []
  const noteLines: string[] = []
  const idToLabel = new Map<string, string>()

  const recordMeta = (node: MindmapNode, cleanLabel: string) => {
    idToLabel.set(node.id, cleanLabel)
    if (node.imageUrl) {
      const cap = node.imageLabel ? ` | ${sanitizeMetaSegment(node.imageLabel, 120)}` : ''
      imgLines.push(`  %% img: ${sanitizeMetaSegment(cleanLabel, 64)} | ${node.imageUrl.trim()}${cap}`)
    }
    if (node.detail && node.detail.trim()) {
      noteLines.push(
        `  %% note: ${sanitizeMetaSegment(cleanLabel, 64)} | ${sanitizeMetaSegment(node.detail, 280)}`,
      )
    }
  }

  recordMeta(root, encodeMermaidLabel(root.label))

  const walk = (node: MindmapNode, indent: number) => {
    const clean = encodeMermaidLabel(node.label)
    lines.push(`${' '.repeat(indent)}${clean}`)
    recordMeta(node, clean)
    for (const child of node.children) {
      walk(child, indent + 2)
    }
  }

  for (const branch of root.children) {
    walk(branch, 4)
  }

  for (const line of imgLines) lines.push(line)
  for (const line of noteLines) lines.push(line)

  for (const rel of relations) {
    const src = idToLabel.get(rel.from) || rel.from
    const dst = idToLabel.get(rel.to) || rel.to
    if (!src || !dst || src === dst) continue
    const relLabel = rel.label ? ` | ${sanitizeMetaSegment(rel.label, 36)}` : ''
    lines.push(`  %% link: ${sanitizeMetaSegment(src, 64)} -> ${sanitizeMetaSegment(dst, 64)}${relLabel}`)
  }

  return lines.join('\n')
}
