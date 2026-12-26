import type { MaterialSortMode, MaterialSortPreferences } from '../../services/materialApi'

export interface CollectedUploadFile {
  file: File
  relativePath: string
}

interface EntryLike {
  isFile: boolean
  isDirectory: boolean
  name: string
  fullPath?: string
  file?: (cb: (file: File) => void, err?: (e: unknown) => void) => void
  createReader?: () => { readEntries: (cb: (entries: EntryLike[]) => void, err?: (e: unknown) => void) => void }
}

export const MAX_DROPPED_FILES = 1000
export const FOLDER_SEP = ' / '
export const DEFAULT_MATERIAL_SORT_MODE: MaterialSortMode = 'name_asc'

const ZH_CHAPTER_NUM_RE = /(第\s*)([零一二两三四五六七八九十百]+)(\s*(?:部分|[章节篇讲课回部卷]))/g
const NATURAL_TOKEN_RE = /\d+|[A-Za-z]+|[^\dA-Za-z]+/g

const ZH_DIGITS: Record<string, number> = {
  零: 0,
  一: 1,
  二: 2,
  两: 2,
  三: 3,
  四: 4,
  五: 5,
  六: 6,
  七: 7,
  八: 8,
  九: 9,
}

function zhNumeralToInt(text: string): number | null {
  if (!text) return null
  let total = 0
  let current = 0
  for (const ch of text) {
    if (ch in ZH_DIGITS) {
      current = ZH_DIGITS[ch]
    } else if (ch === '十') {
      total += (current > 0 ? current : 1) * 10
      current = 0
    } else if (ch === '百') {
      total += (current > 0 ? current : 1) * 100
      current = 0
    } else {
      return null
    }
  }
  total += current
  return total > 0 || text === '零' ? total : null
}

function normalizeChineseChapterNumerals(text: string): string {
  return text.replace(ZH_CHAPTER_NUM_RE, (full, prefix: string, numText: string, suffix: string) => {
    const val = zhNumeralToInt(numText)
    return val === null ? full : `${prefix}${val}${suffix}`
  })
}

type NaturalToken =
  | { rank: 0; num: string; raw: string }
  | { rank: 1; lower: string; raw: string }
  | { rank: 2; text: string; raw: string }

function tokenizeNaturalText(text: string): NaturalToken[] {
  const normalized = normalizeChineseChapterNumerals(text.trim())
  if (!normalized) return []
  const matches = normalized.match(NATURAL_TOKEN_RE)
  if (!matches) return []
  return matches.map(raw => {
    const code = raw.charCodeAt(0)
    if (code >= 48 && code <= 57) {
      const stripped = raw.replace(/^0+/, '') || '0'
      return { rank: 0, num: stripped, raw }
    }
    if ((code >= 65 && code <= 90) || (code >= 97 && code <= 122)) {
      return { rank: 1, lower: raw.toLowerCase(), raw }
    }
    return { rank: 2, text: raw, raw }
  })
}

/**
 * Natural human-friendly sort comparator:
 * 1. Normalizes Chinese chapter/section numerals (e.g. 第一章 / 第十章 / 第二部分) to Arabic digits.
 * 2. Ranks chunks: numeric (by integer value) < ASCII Latin (case-insensitive) < punctuation/CJK (zh-CN).
 * 3. Breaks ties deterministically by raw token text and original string.
 */
export function compareNaturalText(a: string, b: string): number {
  const tokensA = tokenizeNaturalText(a || '')
  const tokensB = tokenizeNaturalText(b || '')
  const len = Math.min(tokensA.length, tokensB.length)

  for (let i = 0; i < len; i++) {
    const ta = tokensA[i]
    const tb = tokensB[i]
    if (ta.rank !== tb.rank) return ta.rank - tb.rank
    if (ta.rank === 0 && tb.rank === 0) {
      if (ta.num.length !== tb.num.length) return ta.num.length - tb.num.length
      if (ta.num !== tb.num) return ta.num < tb.num ? -1 : 1
    } else if (ta.rank === 1 && tb.rank === 1) {
      if (ta.lower !== tb.lower) return ta.lower < tb.lower ? -1 : 1
    } else if (ta.rank === 2 && tb.rank === 2) {
      const cmp = ta.text.localeCompare(tb.text, 'zh-CN')
      if (cmp !== 0) return cmp
    }
  }
  if (tokensA.length !== tokensB.length) return tokensA.length - tokensB.length

  for (let i = 0; i < len; i++) {
    const ra = tokensA[i].raw
    const rb = tokensB[i].raw
    if (ra !== rb) return ra < rb ? -1 : 1
  }

  const rawA = a || ''
  const rawB = b || ''
  if (rawA === rawB) return 0
  return rawA < rawB ? -1 : 1
}

export function isMaterialSortMode(value: unknown): value is MaterialSortMode {
  return (
    value === 'name_asc' ||
    value === 'name_desc' ||
    value === 'updated_desc' ||
    value === 'updated_asc' ||
    value === 'created_desc' ||
    value === 'created_asc'
  )
}

export function resolveFolderSortMode(
  folderPath: string,
  prefs?: Partial<MaterialSortPreferences>,
): MaterialSortMode {
  const folderSorts = prefs?.folder_sorts ?? {}
  const normalized = normalizeFolderPath(folderPath)
  if (normalized) {
    const segs = normalized.split(FOLDER_SEP).filter(Boolean)
    for (let i = segs.length; i >= 1; i--) {
      const candidate = segs.slice(0, i).join(FOLDER_SEP)
      const mode = folderSorts[candidate]
      if (isMaterialSortMode(mode)) return mode
    }
  }
  return isMaterialSortMode(prefs?.default_sort) ? prefs.default_sort : DEFAULT_MATERIAL_SORT_MODE
}

function compareTimestamp(a?: string, b?: string): number {
  const sa = (a ?? '').trim()
  const sb = (b ?? '').trim()
  if (sa === sb) return 0
  if (!sa) return -1
  if (!sb) return 1
  const ta = Date.parse(sa)
  const tb = Date.parse(sb)
  if (Number.isFinite(ta) && Number.isFinite(tb)) {
    return ta - tb
  }
  return sa < sb ? -1 : 1
}

function effectiveUpdatedAt(item: { created_at?: string; updated_at?: string }): string {
  return item.updated_at?.trim() || item.created_at?.trim() || ''
}

export function sortMaterialsByMode<
  T extends { id: number; title: string; created_at?: string; updated_at?: string },
>(
  items: T[],
  mode: MaterialSortMode,
): T[] {
  const list = items.slice()
  switch (mode) {
    case 'name_asc':
      list.sort(
        (a, b) =>
          compareNaturalText(parseMaterialPath(a.title).name, parseMaterialPath(b.title).name) ||
          a.id - b.id,
      )
      break
    case 'name_desc':
      list.sort(
        (a, b) =>
          compareNaturalText(parseMaterialPath(b.title).name, parseMaterialPath(a.title).name) ||
          b.id - a.id,
      )
      break
    case 'updated_desc':
      list.sort(
        (a, b) =>
          compareTimestamp(effectiveUpdatedAt(b), effectiveUpdatedAt(a)) || b.id - a.id,
      )
      break
    case 'updated_asc':
      list.sort(
        (a, b) =>
          compareTimestamp(effectiveUpdatedAt(a), effectiveUpdatedAt(b)) || a.id - b.id,
      )
      break
    case 'created_desc':
      list.sort((a, b) => compareTimestamp(b.created_at, a.created_at) || b.id - a.id)
      break
    case 'created_asc':
      list.sort((a, b) => compareTimestamp(a.created_at, b.created_at) || a.id - b.id)
      break
  }
  return list
}

export function isIgnoredPath(pathOrName: string): boolean {
  const parts = pathOrName.replace(/\\/g, '/').split('/').filter(Boolean)
  if (parts.length === 0) return true
  return parts.some(p => p === '__MACOSX' || p === '.DS_Store' || p.startsWith('._') || p.startsWith('.'))
}

export function normalizeFolderPath(raw: string): string {
  return raw
    .replace(/\\/g, '/')
    .split('/')
    .map(part => part.trim())
    .filter(Boolean)
    .join(FOLDER_SEP)
}

export function parseMaterialPath(title: string): { folder: string; name: string; segments: string[] } {
  const clean = (title || '').trim()
  if (!clean || /^https?:\/\//i.test(clean)) {
    return { folder: '', name: clean, segments: [] }
  }
  const parts = clean
    .split(/\s+\/\s+/)
    .map(part => part.trim())
    .filter(Boolean)
  if (parts.length <= 1) {
    return { folder: '', name: clean, segments: [] }
  }
  const segments = parts.slice(0, -1)
  return {
    folder: segments.join(FOLDER_SEP),
    name: parts[parts.length - 1],
    segments,
  }
}

export function buildMaterialTitle(folder: string, fileName: string): string {
  const cleanName = fileName.trim()
  const cleanFolder = normalizeFolderPath(folder)
  if (!cleanFolder) return cleanName.slice(0, 200)
  const full = `${cleanFolder}${FOLDER_SEP}${cleanName}`
  if (full.length <= 200) return full
  const segments = cleanFolder.split(FOLDER_SEP)
  const compact = `${segments[segments.length - 1]}${FOLDER_SEP}${cleanName}`
  return compact.slice(0, 200)
}

export function formatUploadTitle(file: File, relativePath?: string, baseFolder?: string): string {
  const rel = (relativePath || (file as File & { webkitRelativePath?: string }).webkitRelativePath || '')
    .replace(/\\/g, '/')
    .trim()
  const relParts = rel
    .split('/')
    .map(p => p.trim())
    .filter(Boolean)
  const baseParts = baseFolder ? normalizeFolderPath(baseFolder).split(FOLDER_SEP).filter(Boolean) : []
  const fileName = relParts.length > 0 ? relParts[relParts.length - 1] : file.name
  const dirParts = [...baseParts, ...(relParts.length > 1 ? relParts.slice(0, -1) : [])]
  if (dirParts.length === 0) return fileName.slice(0, 200)
  return buildMaterialTitle(dirParts.join(FOLDER_SEP), fileName)
}

export interface FolderEntry {
  name: string
  path: string
  count: number
  isCustom: boolean
}

export interface FolderBreadcrumb {
  label: string
  path: string
}

export function buildFolderListing<T extends { title: string }>(
  materials: T[],
  currentFolder: string,
  customFolders: string[] = [],
): {
  breadcrumbs: FolderBreadcrumb[]
  subfolders: FolderEntry[]
  files: T[]
  allFolders: string[]
} {
  const cur = normalizeFolderPath(currentFolder)
  const curSegs = cur ? cur.split(FOLDER_SEP) : []

  const breadcrumbs: FolderBreadcrumb[] = [{ label: '全部资料', path: '' }]
  curSegs.forEach((seg, idx) => {
    breadcrumbs.push({
      label: seg,
      path: curSegs.slice(0, idx + 1).join(FOLDER_SEP),
    })
  })

  const folderCounts = new Map<string, number>()
  const allFolderSet = new Set<string>()
  const files: T[] = []

  const registerFolderAncestors = (folderPath: string) => {
    if (!folderPath) return
    const segs = folderPath.split(FOLDER_SEP)
    for (let i = 1; i <= segs.length; i++) {
      allFolderSet.add(segs.slice(0, i).join(FOLDER_SEP))
    }
  }

  for (const cf of customFolders) {
    registerFolderAncestors(normalizeFolderPath(cf))
  }

  for (const m of materials) {
    const parsed = parseMaterialPath(m.title)
    if (parsed.folder) registerFolderAncestors(parsed.folder)
    if (parsed.folder === cur) {
      files.push(m)
      continue
    }
    if (
      parsed.segments.length > curSegs.length &&
      curSegs.every((seg, idx) => parsed.segments[idx] === seg)
    ) {
      const childPath = parsed.segments.slice(0, curSegs.length + 1).join(FOLDER_SEP)
      folderCounts.set(childPath, (folderCounts.get(childPath) ?? 0) + 1)
    }
  }

  const directChildren = new Map<string, FolderEntry>()
  for (const path of allFolderSet) {
    const segs = path.split(FOLDER_SEP)
    if (segs.length !== curSegs.length + 1) continue
    if (!curSegs.every((seg, idx) => segs[idx] === seg)) continue
    const count = folderCounts.get(path) ?? 0
    directChildren.set(path, {
      name: segs[segs.length - 1],
      path,
      count,
      isCustom: count === 0,
    })
  }

  const subfolders = [...directChildren.values()].sort((a, b) => a.name.localeCompare(b.name, 'zh-Hans-CN'))
  const allFolders = [...allFolderSet].sort((a, b) => a.localeCompare(b, 'zh-Hans-CN'))

  return { breadcrumbs, subfolders, files, allFolders }
}

export interface MaterialTreeNode<T> {
  name: string
  path: string
  totalCount: number
  isCustom: boolean
  children: MaterialTreeNode<T>[]
  files: T[]
}

export interface MaterialTreeResult<T> {
  folders: MaterialTreeNode<T>[]
  files: T[]
  allFolders: string[]
}

interface MutableTreeNode<T> {
  name: string
  path: string
  childrenMap: Map<string, MutableTreeNode<T>>
  files: T[]
}

/**
 * Build a recursive Obsidian-style folder tree from flat material titles ("Folder / Sub / file.md")
 * with natural folder sorting and per-folder (or inherited default) file sorting.
 */
export function buildMaterialTree<
  T extends { id: number; title: string; created_at?: string; updated_at?: string },
>(
  materials: T[],
  customFolders: string[] = [],
  sortPrefs?: Partial<MaterialSortPreferences>,
): MaterialTreeResult<T> {
  const rootChildren = new Map<string, MutableTreeNode<T>>()
  const rootFiles: T[] = []
  const customSet = new Set<string>()
  const allFolderSet = new Set<string>()

  const ensureFolder = (segments: string[]): MutableTreeNode<T> => {
    let siblings = rootChildren
    let currentPath = ''
    let node!: MutableTreeNode<T>
    for (const seg of segments) {
      currentPath = currentPath ? `${currentPath}${FOLDER_SEP}${seg}` : seg
      allFolderSet.add(currentPath)
      let existing = siblings.get(seg)
      if (!existing) {
        existing = { name: seg, path: currentPath, childrenMap: new Map(), files: [] }
        siblings.set(seg, existing)
      }
      node = existing
      siblings = existing.childrenMap
    }
    return node
  }

  for (const cf of customFolders) {
    const normalized = normalizeFolderPath(cf)
    if (!normalized) continue
    customSet.add(normalized)
    ensureFolder(normalized.split(FOLDER_SEP))
  }

  for (const m of materials) {
    const parsed = parseMaterialPath(m.title)
    if (parsed.segments.length === 0) {
      rootFiles.push(m)
      continue
    }
    const target = ensureFolder(parsed.segments)
    target.files.push(m)
  }

  const finalize = (map: Map<string, MutableTreeNode<T>>): MaterialTreeNode<T>[] =>
    [...map.values()]
      .sort((a, b) => compareNaturalText(a.name, b.name))
      .map(raw => {
        const children = finalize(raw.childrenMap)
        const folderMode = resolveFolderSortMode(raw.path, sortPrefs)
        const files = sortMaterialsByMode(raw.files, folderMode)
        const totalCount =
          files.length + children.reduce((acc, child) => acc + child.totalCount, 0)
        return {
          name: raw.name,
          path: raw.path,
          totalCount,
          isCustom: totalCount === 0 && customSet.has(raw.path),
          children,
          files,
        }
      })

  const folders = finalize(rootChildren)
  const rootMode = resolveFolderSortMode('', sortPrefs)
  const sortedRootFiles = sortMaterialsByMode(rootFiles, rootMode)
  const allFolders = [...allFolderSet].sort((a, b) => compareNaturalText(a, b))
  return { folders, files: sortedRootFiles, allFolders }
}

/**
 * Build an identical recursive Obsidian-style folder tree for personal Notes
 * backed by ``folder_path`` ("Folder / Sub"), reusing the exact same tree shape
 * as ``buildMaterialTree`` so Materials & Notes share one unified file tree.
 */
export function buildNoteTree<T extends { _localId: string; title: string; folder_path?: string | null }>(
  notes: T[],
  customFolders: string[] = [],
): MaterialTreeResult<T> {
  const rootChildren = new Map<string, MutableTreeNode<T>>()
  const rootFiles: T[] = []
  const customSet = new Set<string>()
  const allFolderSet = new Set<string>()

  const ensureFolder = (segments: string[]): MutableTreeNode<T> => {
    let siblings = rootChildren
    let currentPath = ''
    let node!: MutableTreeNode<T>
    for (const seg of segments) {
      currentPath = currentPath ? `${currentPath}${FOLDER_SEP}${seg}` : seg
      allFolderSet.add(currentPath)
      let existing = siblings.get(seg)
      if (!existing) {
        existing = { name: seg, path: currentPath, childrenMap: new Map(), files: [] }
        siblings.set(seg, existing)
      }
      node = existing
      siblings = existing.childrenMap
    }
    return node
  }

  for (const cf of customFolders) {
    const normalized = normalizeFolderPath(cf)
    if (!normalized) continue
    customSet.add(normalized)
    ensureFolder(normalized.split(FOLDER_SEP))
  }

  for (const n of notes) {
    const normalized = normalizeFolderPath(n.folder_path ?? '')
    if (!normalized) {
      rootFiles.push(n)
      continue
    }
    const target = ensureFolder(normalized.split(FOLDER_SEP))
    target.files.push(n)
  }

  const finalize = (map: Map<string, MutableTreeNode<T>>): MaterialTreeNode<T>[] =>
    [...map.values()]
      .sort((a, b) => a.name.localeCompare(b.name, 'zh-CN', { numeric: true }))
      .map(raw => {
        const children = finalize(raw.childrenMap)
        const totalCount =
          raw.files.length + children.reduce((acc, child) => acc + child.totalCount, 0)
        return {
          name: raw.name,
          path: raw.path,
          totalCount,
          isCustom: totalCount === 0 && customSet.has(raw.path),
          children,
          files: raw.files,
        }
      })

  const folders = finalize(rootChildren)
  const allFolders = [...allFolderSet].sort((a, b) => a.localeCompare(b, 'zh-CN', { numeric: true }))
  return { folders, files: rootFiles, allFolders }
}

function readAllDirectoryEntries(
  reader: NonNullable<EntryLike['createReader']> extends () => infer R ? R : never,
): Promise<EntryLike[]> {
  return new Promise(resolve => {
    const out: EntryLike[] = []
    const step = () => {
      reader.readEntries(
        batch => {
          if (!batch || batch.length === 0) {
            resolve(out)
            return
          }
          out.push(...batch)
          step()
        },
        () => resolve(out),
      )
    }
    step()
  })
}

interface TraverseState {
  out: CollectedUploadFile[]
  truncatedCount: number
}

async function traverseEntry(entry: EntryLike, prefix: string, state: TraverseState): Promise<void> {
  const rel = prefix ? `${prefix}/${entry.name}` : entry.name
  if (isIgnoredPath(rel)) return

  if (entry.isFile && entry.file) {
    if (state.out.length >= MAX_DROPPED_FILES) {
      state.truncatedCount += 1
      return
    }
    const file = await new Promise<File | null>(resolve => {
      entry.file!(f => resolve(f), () => resolve(null))
    })
    if (file) state.out.push({ file, relativePath: rel })
    return
  }

  if (entry.isDirectory && entry.createReader) {
    const children = await readAllDirectoryEntries(entry.createReader())
    for (const child of children) {
      await traverseEntry(child, rel, state)
    }
  }
}

export async function extractDroppedFilesWithMeta(
  dataTransfer: DataTransfer,
): Promise<{ files: CollectedUploadFile[]; truncatedCount: number }> {
  const items = Array.from(dataTransfer.items ?? [])
  const entries: EntryLike[] = []
  for (const item of items) {
    const getter = (item as DataTransferItem & { webkitGetAsEntry?: () => EntryLike | null }).webkitGetAsEntry
    if (typeof getter === 'function') {
      const entry = getter.call(item)
      if (entry) entries.push(entry)
    }
  }

  if (entries.length > 0) {
    const state: TraverseState = { out: [], truncatedCount: 0 }
    for (const entry of entries) {
      await traverseEntry(entry, '', state)
    }
    return { files: state.out, truncatedCount: state.truncatedCount }
  }

  const allFiles = Array.from(dataTransfer.files ?? []).filter(f => !isIgnoredPath(f.name))
  const truncatedCount = Math.max(0, allFiles.length - MAX_DROPPED_FILES)
  const files = allFiles.slice(0, MAX_DROPPED_FILES).map(file => ({
    file,
    relativePath: (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name,
  }))
  return { files, truncatedCount }
}

export async function extractDroppedFiles(dataTransfer: DataTransfer): Promise<CollectedUploadFile[]> {
  const { files } = await extractDroppedFilesWithMeta(dataTransfer)
  return files
}
