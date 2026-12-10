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
 * while keeping the incoming material order for leaf files.
 */
export function buildMaterialTree<T extends { id: number; title: string }>(
  materials: T[],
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
