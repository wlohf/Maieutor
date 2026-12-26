import { useCallback, useRef } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  createMaterial,
  deleteMaterial,
  getMaterial,
  getMaterialSortPreferences,
  importMaterialFromUrl,
  listMaterialChapters,
  listMaterials,
  remapMaterialSortPreferences,
  searchMaterials,
  updateMaterial,
  updateMaterialSortPreference,
  uploadMaterial,
  uploadMaterialArchive,
  uploadMaterialAsset,
  type MaterialItem,
  type MaterialPatch,
  type MaterialSortMode,
  type MaterialSortPreferences,
} from '../../services/materialApi'
import { batchUpdateProjectMaterials, listProjects } from '../../services/conversationApi'
import { retryRetrievalProjection } from '../../services/aiSettingsApi'
import { scheduleMaterialRoute } from '../../services/learningApi'
import { getRagHealth } from '../../services/ragApi'
import { getApiErrorMessage } from '../../services/apiClient'
import { useAuthStore } from '../../stores/authStore'
import { toast } from '../../ui'
import { qk } from '../../app/queryClient'
import { checkArchiveUpload, checkUpload, displayTitle, isArchiveFile, isImageFile, MAX_IMAGE_UPLOAD_MB, MAX_UPLOAD_MB } from './materialModel'
import {
  buildMaterialTitle,
  DEFAULT_MATERIAL_SORT_MODE,
  FOLDER_SEP,
  formatUploadTitle,
  isIgnoredPath,
  isMaterialSortMode,
  MAX_DROPPED_FILES,
  normalizeFolderPath,
  parseMaterialPath,
  type CollectedUploadFile,
} from './folderDrop'
import {
  useMaterialUploadStore,
  type FailedUploadItem,
  type SkippedUploadItem,
  type UploadBatchProgress,
  type UploadJob,
} from './materialUploadStore'

export type { FailedUploadItem, SkippedUploadItem, UploadBatchProgress, UploadJob }

/*
 * Server state for the materials library. The list is the whole shelf
 * (up to 500 items), fetched once; individual texts load on demand.
 */

export const MATERIAL_LIMIT = 500
// New materials are embedded in the background after upload; poll with
// exponential backoff while any projection is queued/indexing and stop once
// the ceiling is reached (manual refresh or new uploads restart polling).
export const INDEXING_POLL_DELAYS_MS = [4_000, 8_000, 15_000, 30_000] as const
export const INDEXING_POLL_MAX_ATTEMPTS = 12
export const INDEXING_POLL_MAX_DURATION_MS = 5 * 60_000

export interface IndexingPollState {
  attempts: number
  startedAt: number | null
  lastDataUpdatedAt: number
  lastDelay: number | false
}

export function createIndexingPollState(): IndexingPollState {
  return {
    attempts: 0,
    startedAt: null,
    lastDataUpdatedAt: -1,
    lastDelay: false,
  }
}

export function resetIndexingPoll(state: IndexingPollState): void {
  state.attempts = 0
  state.startedAt = null
  state.lastDataUpdatedAt = -1
  state.lastDelay = false
}

export function nextIndexingPollDelay(
  hasIndexing: boolean,
  dataUpdatedAt: number,
  state: IndexingPollState,
  now = Date.now(),
): number | false {
  if (!hasIndexing) {
    state.attempts = 0
    state.startedAt = null
    state.lastDataUpdatedAt = dataUpdatedAt
    state.lastDelay = false
    return false
  }
  if (state.startedAt !== null && dataUpdatedAt === state.lastDataUpdatedAt) {
    return state.lastDelay
  }
  if (state.startedAt === null) {
    state.startedAt = now
  }
  state.lastDataUpdatedAt = dataUpdatedAt
  if (state.attempts >= INDEXING_POLL_MAX_ATTEMPTS || now - state.startedAt >= INDEXING_POLL_MAX_DURATION_MS) {
    state.lastDelay = false
    return false
  }
  const delay = INDEXING_POLL_DELAYS_MS[Math.min(state.attempts, INDEXING_POLL_DELAYS_MS.length - 1)]
  state.attempts += 1
  state.lastDelay = delay
  return delay
}

function hasIndexingMaterial(items: MaterialItem[] | undefined): boolean {
  return (items ?? []).some(m => m.retrieval_projection?.status === 'pending' || m.retrieval_projection?.status === 'indexing')
}

const detailKey = (id: number) => ['materials', 'detail', id] as const
const chaptersKey = (id: number) => ['materials', id, 'chapters'] as const

const DEFAULT_SORT_PREFERENCES: MaterialSortPreferences = {
  default_sort: DEFAULT_MATERIAL_SORT_MODE,
  folder_sorts: {},
}

function normalizeSortPreferences(raw: unknown): MaterialSortPreferences {
  if (!raw || typeof raw !== 'object') {
    return { default_sort: DEFAULT_MATERIAL_SORT_MODE, folder_sorts: {} }
  }
  const obj = raw as Record<string, unknown>
  const defaultSort = isMaterialSortMode(obj.default_sort)
    ? obj.default_sort
    : DEFAULT_MATERIAL_SORT_MODE
  const folderSorts: Record<string, MaterialSortMode> = {}
  if (obj.folder_sorts && typeof obj.folder_sorts === 'object') {
    for (const [key, val] of Object.entries(obj.folder_sorts as Record<string, unknown>)) {
      const cleanKey = normalizeFolderPath(key)
      if (cleanKey && isMaterialSortMode(val)) {
        folderSorts[cleanKey] = val
      }
    }
  }
  return { default_sort: defaultSort, folder_sorts: folderSorts }
}

function readCachedSortPreferences(storageKey: string): MaterialSortPreferences {
  try {
    const raw = window.localStorage.getItem(storageKey)
    if (!raw) return { default_sort: DEFAULT_MATERIAL_SORT_MODE, folder_sorts: {} }
    return normalizeSortPreferences(JSON.parse(raw))
  } catch {
    return { default_sort: DEFAULT_MATERIAL_SORT_MODE, folder_sorts: {} }
  }
}

function writeCachedSortPreferences(storageKey: string, prefs: MaterialSortPreferences): void {
  try {
    window.localStorage.setItem(storageKey, JSON.stringify(prefs))
  } catch {
    /* ignore storage errors */
  }
}

function applySortPreferenceUpdate(
  prev: MaterialSortPreferences,
  folderPath: string,
  sortMode: MaterialSortMode | 'inherit' | null,
): MaterialSortPreferences {
  const cleanFolder = normalizeFolderPath(folderPath)
  const nextFolderSorts = { ...prev.folder_sorts }
  if (!cleanFolder) {
    const nextDefault =
      sortMode === 'inherit' || sortMode === null || !isMaterialSortMode(sortMode)
        ? DEFAULT_MATERIAL_SORT_MODE
        : sortMode
    return { default_sort: nextDefault, folder_sorts: nextFolderSorts }
  }
  if (sortMode === 'inherit' || sortMode === null) {
    delete nextFolderSorts[cleanFolder]
  } else if (isMaterialSortMode(sortMode)) {
    nextFolderSorts[cleanFolder] = sortMode
  }
  return { default_sort: prev.default_sort, folder_sorts: nextFolderSorts }
}

function applySortPreferencesRemap(
  prev: MaterialSortPreferences,
  oldPath: string,
  newPath: string | null,
): MaterialSortPreferences {
  const cleanOld = normalizeFolderPath(oldPath)
  if (!cleanOld) return prev
  const cleanNew = newPath ? normalizeFolderPath(newPath) : ''
  const prefix = `${cleanOld}${FOLDER_SEP}`
  const nextFolderSorts: Record<string, MaterialSortMode> = {}
  const remapped: Array<[string, MaterialSortMode]> = []

  for (const [key, mode] of Object.entries(prev.folder_sorts)) {
    if (key === cleanOld) {
      if (cleanNew) remapped.push([cleanNew, mode])
    } else if (key.startsWith(prefix)) {
      if (cleanNew) {
        const suffix = key.slice(prefix.length)
        remapped.push([`${cleanNew}${FOLDER_SEP}${suffix}`, mode])
      }
    } else {
      nextFolderSorts[key] = mode
    }
  }
  for (const [mappedKey, mode] of remapped) {
    nextFolderSorts[mappedKey] = mode
  }
  return { default_sort: prev.default_sort, folder_sorts: nextFolderSorts }
}

export function useMaterialDetail(id: number | null) {
  const detail = useQuery({
    queryKey: detailKey(id ?? 0),
    queryFn: () => getMaterial(id!),
    enabled: id != null,
    staleTime: 5 * 60_000,
  })
  const chapters = useQuery({
    queryKey: chaptersKey(id ?? 0),
    queryFn: () => listMaterialChapters(id!),
    enabled: id != null,
    staleTime: 5 * 60_000,
  })
  return { detail, chapters }
}

export function useContentSearch(query: string, enabled: boolean) {
  const q = query.trim()
  return useQuery({
    queryKey: ['materials', 'search', q],
    queryFn: () => searchMaterials(q, { topK: 12 }),
    enabled: enabled && q.length >= 2,
    staleTime: 60_000,
    retry: false,
  })
}

function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException && error.name === 'AbortError') ||
    (error instanceof Error && error.name === 'AbortError')
  )
}

function isSystemJunkPath(pathOrName: string): boolean {
  const parts = pathOrName.replace(/\\/g, '/').split('/').filter(Boolean)
  return parts.some(p => p === '__MACOSX' || p === '.DS_Store' || p.startsWith('._'))
}

function shortSkipReason(file: Pick<File, 'name' | 'size'>): string {
  if (file.size === 0) return '空文件'
  const maxMb = isImageFile(file) ? MAX_IMAGE_UPLOAD_MB : MAX_UPLOAD_MB
  if (file.size > maxMb * 1024 * 1024) return `超过 ${maxMb} MB 大小限制`
  const lower = file.name.toLowerCase()
  const ext = lower.includes('.') ? lower.slice(lower.lastIndexOf('.')) : ''
  if (ext === '.doc') return '旧版 .doc 请另存为 .docx'
  if (ext) return `暂不支持 ${ext} 格式`
  return '无扩展名或暂不支持该格式'
}

const ASSET_SUBDIR_NAMES = new Set([
  'assets',
  'asset',
  'images',
  'image',
  'img',
  'imgs',
  'media',
  'figures',
  'figure',
  'figs',
  'fig',
  'attachments',
  'attachment',
  'pics',
  'pic',
  'static',
])

const MD_IMG_REF_RE = /!\[[^\]]*\]\(\s*(?:<([^>\r\n]+)>|([^\s)\r\n]+))(?:\s+["'][^"']*["'])?\s*\)/g
const WIKI_IMG_REF_RE = /!\[\[([^\]|\r\n]+)(?:\|[^\]\r\n]*)?\]\]/g
const HTML_IMG_REF_RE = /<img\b[^>]*\bsrc\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s>]+))/gi

function normalizeRefPath(raw: string): string {
  const withoutQuery = raw.trim().split(/[?#]/)[0].replace(/\\/g, '/')
  let decoded = withoutQuery
  try {
    decoded = decodeURIComponent(withoutQuery)
  } catch {
    // Keep raw path when partially/invalidly percent-encoded.
  }
  const parts: string[] = []
  for (const seg of decoded.split('/')) {
    if (!seg || seg === '.') continue
    if (seg === '..') {
      if (parts.length > 0) parts.pop()
      continue
    }
    parts.push(seg)
  }
  return parts.join('/').toLowerCase()
}

export interface DocImageRefs {
  paths: Set<string>
  basenames: Set<string>
}

export function extractReferencedImageTargets(content: string): DocImageRefs {
  const paths = new Set<string>()
  const basenames = new Set<string>()
  if (!content) return { paths, basenames }

  const register = (raw: string | undefined) => {
    if (!raw) return
    const trimmed = raw.trim()
    if (!trimmed || /^(https?:|data:|blob:|\/api\/)/i.test(trimmed)) return
    const norm = normalizeRefPath(trimmed)
    if (!norm) return
    paths.add(norm)
    const slash = norm.lastIndexOf('/')
    basenames.add(slash >= 0 ? norm.slice(slash + 1) : norm)
  }

  for (const m of content.matchAll(MD_IMG_REF_RE)) {
    register(m[1] || m[2])
  }
  for (const m of content.matchAll(WIKI_IMG_REF_RE)) {
    register(m[1])
  }
  for (const m of content.matchAll(HTML_IMG_REF_RE)) {
    register(m[1] || m[2] || m[3])
  }
  return { paths, basenames }
}

function isImageReferencedByDoc(docDir: string, refs: DocImageRefs, imgRel: string, imgName: string): boolean {
  if (refs.paths.size === 0 && refs.basenames.size === 0) return false
  const normImgRel = normalizeRefPath(imgRel)
  const normName = normalizeRefPath(imgName)
  const relFromDoc = docDir && imgRel.startsWith(`${docDir}/`) ? normalizeRefPath(imgRel.slice(docDir.length + 1)) : normImgRel
  if (refs.paths.has(relFromDoc) || refs.paths.has(normImgRel)) return true
  for (const refPath of refs.paths) {
    if (normImgRel.endsWith(`/${refPath}`) || relFromDoc.endsWith(`/${refPath}`)) return true
  }
  return refs.basenames.has(normName)
}

function isLikelyCompanionAssetDir(imgDir: string, docDir: string): boolean {
  if (!imgDir) return false
  const normImgDir = imgDir.replace(/\\/g, '/').replace(/^\/+|\/+$/g, '')
  const normDocDir = docDir.replace(/\\/g, '/').replace(/^\/+|\/+$/g, '')
  const parts = normImgDir.split('/').filter(Boolean)
  const lastSeg = (parts[parts.length - 1] ?? '').toLowerCase()
  if (!ASSET_SUBDIR_NAMES.has(lastSeg)) return false
  const parentOfAsset = parts.slice(0, -1).join('/')
  return parentOfAsset === normDocDir
}

export function useMaterialsLibrary(options: { subscribeUploadBatch?: boolean } = {}) {
  const subscribeUploadBatch = options.subscribeUploadBatch !== false
  const qc = useQueryClient()
  const userId = useAuthStore(st => st.user?.id)
  const sortStorageKey = `mx.materials.sort.${userId ?? 'anon'}`
  const pollStateRef = useRef<IndexingPollState>(createIndexingPollState())
  const list = useQuery({
    queryKey: qk.materials,
    queryFn: () => listMaterials(MATERIAL_LIMIT),
    staleTime: 30_000,
    refetchInterval: query =>
      nextIndexingPollDelay(hasIndexingMaterial(query.state.data), query.state.dataUpdatedAt, pollStateRef.current),
  })
  const sortPreferencesQuery = useQuery({
    queryKey: qk.materialSortPreferences,
    queryFn: async () => {
      const serverPrefs = normalizeSortPreferences(await getMaterialSortPreferences())
      writeCachedSortPreferences(sortStorageKey, serverPrefs)
      return serverPrefs
    },
    initialData: () => readCachedSortPreferences(sortStorageKey),
    initialDataUpdatedAt: 0,
    staleTime: 60_000,
    retry: false,
  })
  const sortPreferences = sortPreferencesQuery.data ?? DEFAULT_SORT_PREFERENCES
  const projects = useQuery({ queryKey: qk.projects, queryFn: listProjects, staleTime: 60_000 })
  const rag = useQuery({ queryKey: ['rag', 'health'], queryFn: getRagHealth, staleTime: 60_000, retry: false })
  const uploads = useMaterialUploadStore(state => state.uploads)
  const uploadBatch = useMaterialUploadStore(state => (subscribeUploadBatch ? state.uploadBatch : null))
  const dismissUpload = useMaterialUploadStore(state => state.dismissUpload)
  const dismissUploadBatch = useMaterialUploadStore(state => state.dismissUploadBatch)
  const cancelUploadBatch = useMaterialUploadStore(state => state.cancelActiveBatch)
  const cancelUpload = useMaterialUploadStore(state => state.cancelUpload)

  const refresh = useCallback(async () => {
    resetIndexingPoll(pollStateRef.current)
    await list.refetch()
  }, [list])

  const patch = useCallback(
    (next: MaterialItem) => {
      qc.setQueryData<MaterialItem[]>(qk.materials, prev => (prev ?? []).map(m => (m.id === next.id ? { ...m, ...next, content: m.content } : m)))
    },
    [qc],
  )

  const seedLandedMaterial = useCallback(
    (item: MaterialItem) => {
      if (item.content != null) {
        qc.setQueryData<MaterialItem>(detailKey(item.id), prev => (prev ? { ...prev, ...item } : item))
      }
      qc.setQueryData<MaterialItem[]>(qk.materials, prev => {
        const current = prev ?? []
        const exists = current.some(m => m.id === item.id)
        const summary: MaterialItem = {
          ...item,
          content: item.content != null ? item.content.slice(0, 200) : item.content,
        }
        if (exists) {
          return current.map(m => (m.id === item.id ? { ...m, ...summary } : m))
        }
        return [summary, ...current].slice(0, MATERIAL_LIMIT)
      })
    },
    [qc],
  )

  /** Upload files, folder entries, or .zip archives; returns the ids of landed materials. */
  const upload = useCallback(
    async (
      input: Array<File | CollectedUploadFile>,
      syncToRag = true,
      baseFolder = '',
      options: { truncatedCount?: number } = {},
    ): Promise<number[]> => {
      const store = useMaterialUploadStore.getState()
      const rawEntries: CollectedUploadFile[] = input.map(item =>
        'file' in item ? item : { file: item, relativePath: (item as File & { webkitRelativePath?: string }).webkitRelativePath || item.name },
      )

      const entries: CollectedUploadFile[] = []
      const skippedItems: SkippedUploadItem[] = []
      if (options.truncatedCount && options.truncatedCount > 0) {
        skippedItems.push({
          name: `超出单次拖拽上限 (${MAX_DROPPED_FILES})`,
          reason: `另有 ${options.truncatedCount} 个文件未导入，请分批拖入`,
        })
      }
      for (const item of rawEntries) {
        const rel = item.relativePath || item.file.name
        if (isIgnoredPath(rel)) {
          if (!isSystemJunkPath(rel)) {
            skippedItems.push({ name: item.file.name || rel, reason: '隐藏文件已自动跳过' })
          }
          continue
        }
        entries.push(item)
      }

      const archives: CollectedUploadFile[] = []
      const accepted: CollectedUploadFile[] = []
      const companionImages: CollectedUploadFile[] = []
      const DOC_WITH_ASSETS_RE = /\.(md|markdown|html|htm)$/i
      const hasDocWithAssetsInBatch = entries.some(entry => DOC_WITH_ASSETS_RE.test(entry.file.name))

      for (const entry of entries) {
        if (isArchiveFile(entry.file)) {
          const check = checkArchiveUpload(entry.file)
          if (check.ok) archives.push(entry)
          else skippedItems.push({ name: entry.file.name, reason: shortSkipReason(entry.file) })
          continue
        }
        if (isImageFile(entry.file)) {
          const check = checkUpload(entry.file)
          if (!check.ok) {
            skippedItems.push({ name: entry.file.name, reason: shortSkipReason(entry.file) })
            continue
          }
          // Pair images with Markdown/HTML docs when uploaded together; otherwise upload
          // them directly as image materials so standalone images & later MD links work.
          if (hasDocWithAssetsInBatch) {
            companionImages.push(entry)
          } else {
            accepted.push(entry)
          }
          continue
        }
        const check = checkUpload(entry.file)
        if (check.ok) accepted.push(entry)
        else skippedItems.push({ name: entry.file.name, reason: shortSkipReason(entry.file) })
      }

      const allQueue = [
        ...archives.map(a => ({ kind: 'archive' as const, entry: a, id: store.allocId(), name: a.file.name })),
        ...accepted.map(a => ({ kind: 'file' as const, entry: a, id: store.allocId(), name: formatUploadTitle(a.file, a.relativePath, baseFolder) })),
      ]

      if (allQueue.length === 0) {
        if (skippedItems.length > 0) {
          useMaterialUploadStore.getState().setUploadBatch({
            active: false,
            total: skippedItems.length,
            done: skippedItems.length,
            created: 0,
            duplicates: 0,
            skipped: skippedItems.length,
            failed: 0,
            currentName: '仅支持文本、代码、PDF、Word、PPT、EPUB、图片或 ZIP 资料',
            failedItems: [],
            skippedItems: skippedItems.slice(0, 50),
            phase: 'done',
            finishedAt: Date.now(),
          })
        }
        return []
      }

      const useProgressDock = allQueue.length > 1 || archives.length > 0 || skippedItems.length > 0 || companionImages.length > 0
      const batchRun = useProgressDock ? store.beginBatchRun() : null
      const singleController = !useProgressDock ? new AbortController() : null
      const signal = batchRun ? batchRun.controller.signal : singleController!.signal

      if (!useProgressDock) {
        const single = allQueue[0]
        useMaterialUploadStore.getState().registerUploadController(single.id, singleController!)
        useMaterialUploadStore.getState().addUploads([
          {
            id: single.id,
            name: single.name,
            state: 'uploading' as const,
            kind: single.kind,
            file: single.entry.file,
            relativePath: single.entry.relativePath,
            baseFolder,
            syncToRag,
          },
        ])
      } else {
        useMaterialUploadStore.getState().setUploadBatch({
          active: true,
          total: allQueue.length,
          done: 0,
          created: 0,
          duplicates: 0,
          skipped: skippedItems.length,
          failed: 0,
          currentName: allQueue[0]?.name ?? '',
          failedItems: [],
          skippedItems: skippedItems.slice(0, 50),
          cancelled: false,
          phase: 'uploading',
          finishedAt: null,
        })
      }

      const landed: number[] = []
      const landedDocs: Array<{ id: number; dir: string; content: string; refs: DocImageRefs }> = []
      const failedItems: FailedUploadItem[] = []
      let batchTotal = allQueue.length
      let batchCreated = 0
      let batchDuplicates = 0
      let batchSkipped = skippedItems.length
      let batchFailed = 0
      let batchDone = 0
      let lastSyncAt = 0
      let syncTimer: ReturnType<typeof setTimeout> | null = null
      let pendingSync: {
        active: boolean
        currentName: string
        phase: 'uploading' | 'assets' | 'done' | 'cancelled'
        cancelled?: boolean
      } | null = null

      const pushBatchState = (
        active: boolean,
        currentName: string,
        phase: 'uploading' | 'assets' | 'done' | 'cancelled' = active ? 'uploading' : 'done',
        cancelled = false,
      ) => {
        if (!useProgressDock || !batchRun) return
        if (!useMaterialUploadStore.getState().isBatchRunCurrent(batchRun.runId)) return
        useMaterialUploadStore.getState().setUploadBatch({
          active,
          total: batchTotal,
          done: batchDone,
          created: batchCreated,
          duplicates: batchDuplicates,
          skipped: batchSkipped,
          failed: batchFailed,
          currentName,
          failedItems: failedItems.slice(),
          skippedItems: skippedItems.slice(0, 50),
          cancelled,
          phase,
          finishedAt: active ? null : Date.now(),
        })
      }

      const syncBatch = (
        active: boolean,
        currentName: string,
        optionsSync: { force?: boolean; phase?: 'uploading' | 'assets' | 'done' | 'cancelled'; cancelled?: boolean } = {},
      ) => {
        if (!useProgressDock || !batchRun) return
        const phase = optionsSync.phase ?? (active ? 'uploading' : optionsSync.cancelled ? 'cancelled' : 'done')
        const cancelled = Boolean(optionsSync.cancelled)
        if (!active || optionsSync.force) {
          if (syncTimer !== null) {
            clearTimeout(syncTimer)
            syncTimer = null
          }
          pendingSync = null
          lastSyncAt = Date.now()
          pushBatchState(active, currentName, phase, cancelled)
          return
        }
        const now = Date.now()
        if (now - lastSyncAt >= 100) {
          if (syncTimer !== null) {
            clearTimeout(syncTimer)
            syncTimer = null
          }
          pendingSync = null
          lastSyncAt = now
          pushBatchState(active, currentName, phase, cancelled)
          return
        }
        pendingSync = { active, currentName, phase, cancelled }
        if (syncTimer === null) {
          syncTimer = setTimeout(() => {
            syncTimer = null
            if (!pendingSync) return
            const next = pendingSync
            pendingSync = null
            lastSyncAt = Date.now()
            pushBatchState(next.active, next.currentName, next.phase, Boolean(next.cancelled))
          }, 100)
        }
      }

      const runQueue = async (concurrency: number) => {
        let cursor = 0
        const workers = Array.from({ length: Math.min(concurrency, allQueue.length) }, async () => {
          while (cursor < allQueue.length && !signal.aborted) {
            const item = allQueue[cursor++]
            syncBatch(true, item.name)
            try {
              if (item.kind === 'archive') {
                const res = await uploadMaterialArchive(item.entry.file, { syncToRag, baseFolder, signal })
                useMaterialUploadStore.getState().removeUpload(item.id)
                for (const m of res.uploaded) {
                  landed.push(m.id)
                  seedLandedMaterial(m)
                }
                for (const sItem of res.skipped) {
                  skippedItems.push({ name: sItem.filename, reason: sItem.reason })
                }
                for (const fItem of res.failed) {
                  skippedItems.push({ name: fItem.filename, reason: fItem.reason })
                }
                const freshCount = res.uploaded.filter(m => !m.duplicate).length
                const dupCount = res.uploaded.length - freshCount
                const skipCount = res.skipped.length + res.failed.length
                batchCreated += freshCount
                batchDuplicates += dupCount
                batchSkipped += skipCount
              } else {
                const title = formatUploadTitle(item.entry.file, item.entry.relativePath, baseFolder)
                const itemSyncToRag = isImageFile(item.entry.file) ? false : syncToRag
                const r = await uploadMaterial(item.entry.file, { title, syncToRag: itemSyncToRag, signal })
                landed.push(r.id)
                seedLandedMaterial(r)
                const rel = (item.entry.relativePath || item.entry.file.name).replace(/\\/g, '/')
                const slash = rel.lastIndexOf('/')
                const dir = slash >= 0 ? rel.slice(0, slash) : ''
                if (/\.(md|markdown|html|htm)$/i.test(item.entry.file.name)) {
                  const docContent = r.content ?? ''
                  landedDocs.push({
                    id: r.id,
                    dir,
                    content: docContent,
                    refs: extractReferencedImageTargets(docContent),
                  })
                }
                useMaterialUploadStore.getState().removeUpload(item.id)
                if (useProgressDock) {
                  if (r.duplicate) batchDuplicates += 1
                  else batchCreated += 1
                } else if (r.duplicate) {
                  toast.info('这份资料已经在资料库里', { description: `沿用已有的「${displayTitle(r.title)}」。` })
                } else if (r.content_status === 'failed') {
                  toast.warning('已上传，但没能读出文字', { description: `「${displayTitle(r.title)}」可能是扫描件。` })
                } else {
                  toast.success('已加入资料库', { description: displayTitle(r.title) })
                }
              }
              batchDone += 1
              syncBatch(true, item.name)
            } catch (error) {
              if (signal.aborted || isAbortError(error)) {
                useMaterialUploadStore.getState().removeUpload(item.id)
                break
              }
              batchFailed += 1
              batchDone += 1
              const message = getApiErrorMessage(error, '上传失败，请稍后重试')
              if (!useProgressDock) {
                useMaterialUploadStore.getState().markUploadFailed(item.id, message)
              } else {
                failedItems.push({
                  id: item.id,
                  name: item.name,
                  error: message,
                  kind: item.kind,
                  file: item.entry.file,
                  relativePath: item.entry.relativePath,
                  baseFolder,
                  syncToRag,
                })
                syncBatch(true, item.name, { force: true })
              }
            }
          }
        })
        await Promise.all(workers)
      }

      // Limit concurrency to 2 to avoid saturating the browser's HTTP/1.1 pool
      // and SQLite write lock so reading materials stays responsive during upload.
      await runQueue(2)

      if (!signal.aborted && companionImages.length > 0) {
        const assetTasks: Array<{ docId: number; file: File; relFromDoc: string; relativePath: string }> = []
        const standaloneImages: CollectedUploadFile[] = []

        for (const img of companionImages) {
          const imgRel = (img.relativePath || img.file.name).replace(/\\/g, '/').replace(/^\/+/, '')
          const imgSlash = imgRel.lastIndexOf('/')
          const imgDir = imgSlash >= 0 ? imgRel.slice(0, imgSlash) : ''
          const imgName = img.file.name

          let targets: typeof landedDocs = []
          if (landedDocs.length > 0) {
            // Priority 1: explicit Markdown / Wiki / HTML image reference match.
            const referenced = landedDocs.filter(doc =>
              isImageReferencedByDoc(doc.dir, doc.refs, imgRel, imgName),
            )
            if (referenced.length > 0) {
              targets = referenced
            } else {
              // Priority 2: image sits inside a dedicated companion asset subfolder
              // (e.g. `images/`, `assets/`) adjacent to <= 3 landed docs.
              // Unreferenced standalone images alongside a doc are NOT swallowed.
              const assetFolderDocs = landedDocs.filter(doc => isLikelyCompanionAssetDir(imgDir, doc.dir))
              if (assetFolderDocs.length > 0 && assetFolderDocs.length <= 3) {
                targets = assetFolderDocs
              }
            }
          }

          if (targets.length === 0) {
            standaloneImages.push(img)
            continue
          }

          for (const doc of targets) {
            const relFromDoc = doc.dir && imgRel.startsWith(`${doc.dir}/`) ? imgRel.slice(doc.dir.length + 1) : imgRel
            assetTasks.push({ docId: doc.id, file: img.file, relFromDoc, relativePath: img.relativePath })
          }
        }

        const extraWork = assetTasks.length + standaloneImages.length
        if (extraWork > 0) {
          batchTotal += extraWork
          syncBatch(true, `正在处理 ${extraWork} 张图片…`, { force: true, phase: 'assets' })
        }

        if (assetTasks.length > 0) {
          let assetCursor = 0
          let assetDone = 0
          const assetWorkers = Array.from({ length: Math.min(2, assetTasks.length) }, async () => {
            while (assetCursor < assetTasks.length && !signal.aborted) {
              const task = assetTasks[assetCursor++]
              syncBatch(true, `正在关联配图 (${assetDone + 1} / ${assetTasks.length})：${task.file.name}`, {
                phase: 'assets',
              })
              try {
                await uploadMaterialAsset(task.docId, task.file, task.relFromDoc, { signal })
              } catch (error) {
                if (signal.aborted || isAbortError(error)) break
                batchFailed += 1
                failedItems.push({
                  id: store.allocId(),
                  name: `配图：${task.relFromDoc}`,
                  error: getApiErrorMessage(error, '配图关联失败，请重试'),
                  kind: 'asset',
                  file: task.file,
                  relativePath: task.relativePath,
                  baseFolder,
                  syncToRag: false,
                  docId: task.docId,
                  relFromDoc: task.relFromDoc,
                })
                syncBatch(true, `配图失败：${task.file.name}`, { force: true, phase: 'assets' })
              } finally {
                assetDone += 1
                batchDone += 1
              }
            }
          })
          await Promise.all(assetWorkers)
        }

        if (standaloneImages.length > 0 && !signal.aborted) {
          let imgCursor = 0
          const imgWorkers = Array.from({ length: Math.min(2, standaloneImages.length) }, async () => {
            while (imgCursor < standaloneImages.length && !signal.aborted) {
              const img = standaloneImages[imgCursor++]
              const title = formatUploadTitle(img.file, img.relativePath, baseFolder)
              syncBatch(true, `正在上传图片：${title}`, { phase: 'assets' })
              try {
                const r = await uploadMaterial(img.file, { title, syncToRag: false, signal })
                landed.push(r.id)
                seedLandedMaterial(r)
                if (r.duplicate) batchDuplicates += 1
                else batchCreated += 1
              } catch (error) {
                if (signal.aborted || isAbortError(error)) break
                batchFailed += 1
                failedItems.push({
                  id: store.allocId(),
                  name: title,
                  error: getApiErrorMessage(error, '图片上传失败，请稍后重试'),
                  kind: 'file',
                  file: img.file,
                  relativePath: img.relativePath,
                  baseFolder,
                  syncToRag: false,
                })
              } finally {
                batchDone += 1
                syncBatch(true, title, { phase: 'assets' })
              }
            }
          })
          await Promise.all(imgWorkers)
        }
      }

      if (singleController) {
        useMaterialUploadStore.getState().unregisterUploadController(allQueue[0].id)
      }
      if (batchRun) {
        const wasCancelled = signal.aborted
        syncBatch(false, wasCancelled ? '已取消剩余上传' : '', {
          force: true,
          phase: wasCancelled ? 'cancelled' : 'done',
          cancelled: wasCancelled,
        })
        useMaterialUploadStore.getState().finishBatchRun(batchRun.runId)
      }

      if (landed.length > 0 || !signal.aborted) {
        resetIndexingPoll(pollStateRef.current)
        await qc.invalidateQueries({ queryKey: qk.materials })
        void qc.invalidateQueries({ queryKey: ['rag', 'health'] })
      }
      return landed
    },
    [qc, seedLandedMaterial],
  )

  const retryUpload = useCallback(
    async (id: string): Promise<number[]> => {
      const state = useMaterialUploadStore.getState()
      const job = state.uploads.find(u => u.id === id)
      if (job?.file) {
        state.removeUpload(id)
        return upload(
          [{ file: job.file, relativePath: job.relativePath || job.file.name }],
          job.syncToRag ?? true,
          job.baseFolder ?? '',
        )
      }
      const batchItem = state.uploadBatch?.failedItems.find(item => item.id === id)
      if (batchItem) {
        state.removeBatchFailedItem(id)
        if (batchItem.kind === 'asset' && batchItem.docId != null && batchItem.relFromDoc) {
          try {
            await uploadMaterialAsset(batchItem.docId, batchItem.file, batchItem.relFromDoc)
            toast.success('配图已重新关联', { description: batchItem.file.name })
            await qc.invalidateQueries({ queryKey: detailKey(batchItem.docId) })
          } catch (error) {
            toast.error(getApiErrorMessage(error, '配图重试失败'))
          }
          return []
        }
        return upload(
          [{ file: batchItem.file, relativePath: batchItem.relativePath || batchItem.file.name }],
          batchItem.syncToRag,
          batchItem.baseFolder,
        )
      }
      return []
    },
    [qc, upload],
  )

  const retryFailedBatch = useCallback(async (): Promise<number[]> => {
    const batch = useMaterialUploadStore.getState().uploadBatch
    if (!batch || batch.active || batch.failedItems.length === 0) return []
    const items = batch.failedItems.slice()
    useMaterialUploadStore.getState().dismissUploadBatch()
    const assetItems = items.filter(item => item.kind === 'asset' && item.docId != null && item.relFromDoc)
    const fileItems = items.filter(item => item.kind !== 'asset')

    let assetFailed = 0
    for (const item of assetItems) {
      try {
        await uploadMaterialAsset(item.docId!, item.file, item.relFromDoc!)
      } catch {
        assetFailed += 1
      }
    }
    if (assetItems.length > 0) {
      if (assetFailed > 0) toast.warning(`配图重试完成，仍有 ${assetFailed} 张失败`)
      else toast.success(`已重新关联 ${assetItems.length} 张配图`)
    }
    if (fileItems.length === 0) return []
    const first = fileItems[0]
    return upload(
      fileItems.map(item => ({ file: item.file, relativePath: item.relativePath || item.file.name })),
      first.syncToRag,
      first.baseFolder,
    )
  }, [upload])

  const remove = useCallback(
    async (m: MaterialItem) => {
      await deleteMaterial(m.id)
      qc.setQueryData<MaterialItem[]>(qk.materials, prev => (prev ?? []).filter(x => x.id !== m.id))
      qc.removeQueries({ queryKey: detailKey(m.id) })
      // Deleting a material also removes its goals, chapters and tasks.
      void qc.invalidateQueries({ queryKey: ['goals'] })
      void qc.invalidateQueries({ queryKey: qk.dashboard })
      void qc.invalidateQueries({ queryKey: ['rag', 'health'] })
    },
    [qc],
  )

  const retryIndex = useCallback(
    async (m: MaterialItem) => {
      try {
        resetIndexingPoll(pollStateRef.current)
        const projection = await retryRetrievalProjection(m.id)
        patch({ ...m, retrieval_projection: projection })
        if (projection.status === 'ready') toast.success('语义索引已建好')
        else toast.warning('还是只能按关键词检索', { description: projection.last_error || '向量模型可能还没配置。' })
      } catch (error) {
        toast.error(getApiErrorMessage(error, '重建索引失败'))
      }
    },
    [patch],
  )

  const setProjects = useCallback(
    async (m: MaterialItem, next: number[]) => {
      const current = new Set(m.project_ids ?? [])
      const wanted = new Set(next)
      const add = [...wanted].filter(id => !current.has(id))
      const drop = [...current].filter(id => !wanted.has(id))
      await Promise.all([
        ...add.map(pid => batchUpdateProjectMaterials(pid, [m.id], [])),
        ...drop.map(pid => batchUpdateProjectMaterials(pid, [], [m.id])),
      ])
      patch({ ...m, project_ids: [...wanted].sort((a, b) => a - b) })
      void qc.invalidateQueries({ queryKey: qk.projects })
    },
    [patch, qc],
  )

  const startLearning = useCallback(
    (m: MaterialItem, chapterIds: number[]) => scheduleMaterialRoute(m.id, chapterIds),
    [],
  )

  const importUrl = useCallback(
    async (url: string, title?: string, syncToRag = true): Promise<number | null> => {
      const r = await importMaterialFromUrl(url, { title, syncToRag })
      if (r.duplicate) {
        toast.info('这篇网页资料已经在资料库里', { description: `沿用已有的「${displayTitle(r.title)}」。` })
      } else {
        toast.success('已剪藏网页到资料库', { description: displayTitle(r.title) })
      }
      resetIndexingPoll(pollStateRef.current)
      await qc.invalidateQueries({ queryKey: qk.materials })
      void qc.invalidateQueries({ queryKey: ['rag', 'health'] })
      return r.id
    },
    [qc],
  )

  const moveToFolder = useCallback(
    async (material: MaterialItem, targetFolder: string) => {
      const parsed = parseMaterialPath(material.title)
      const nextTitle = buildMaterialTitle(targetFolder, parsed.name)
      if (nextTitle === material.title) return
      const updated = await updateMaterial(material.id, { title: nextTitle })
      patch(updated)
      void qc.invalidateQueries({ queryKey: qk.materials })
      toast.success(targetFolder ? `已移动到「${targetFolder}」` : '已移回资料库根目录')
    },
    [patch, qc],
  )

  const createMarkdownDoc = useCallback(
    async (folderPath: string, baseName = '未命名文档'): Promise<MaterialItem> => {
      const normalizedFolder = normalizeFolderPath(folderPath)
      const existing = qc.getQueryData<MaterialItem[]>(qk.materials) ?? list.data ?? []
      const taken = new Set(
        existing
          .filter(m => parseMaterialPath(m.title).folder === normalizedFolder)
          .map(m => displayTitle(parseMaterialPath(m.title).name).toLowerCase()),
      )
      const cleanBase = (baseName || '未命名文档').trim() || '未命名文档'
      let leafName = cleanBase
      let idx = 2
      while (taken.has(displayTitle(leafName).toLowerCase())) {
        leafName = `${cleanBase} ${idx++}`
      }
      const fullTitle = buildMaterialTitle(normalizedFolder, leafName)
      const created = await createMaterial({
        title: fullTitle,
        content: `# ${leafName}\n\n`,
        file_type: 'md',
      })
      resetIndexingPoll(pollStateRef.current)
      seedLandedMaterial(created)
      void qc.invalidateQueries({ queryKey: ['rag', 'health'] })
      return created
    },
    [list.data, qc, seedLandedMaterial],
  )

  const saveMaterial = useCallback(
    async (material: MaterialItem, data: MaterialPatch): Promise<MaterialItem> => {
      const updated = await updateMaterial(material.id, data)
      patch(updated)
      qc.setQueryData<MaterialItem>(detailKey(updated.id), updated)
      if (data.content !== undefined) {
        resetIndexingPoll(pollStateRef.current)
        void qc.invalidateQueries({ queryKey: chaptersKey(updated.id) })
      }
      void qc.invalidateQueries({ queryKey: qk.materials })
      return updated
    },
    [patch, qc],
  )

  const renameMaterial = useCallback(
    async (material: MaterialItem, nextLeafName: string): Promise<MaterialItem> => {
      const { folder } = parseMaterialPath(material.title)
      const cleanLeaf = nextLeafName.trim()
      if (!cleanLeaf) throw new Error('文件名不能为空')
      const nextTitle = buildMaterialTitle(folder, cleanLeaf)
      return saveMaterial(material, { title: nextTitle })
    },
    [saveMaterial],
  )

  const renameOrMoveFolder = useCallback(
    async (oldPath: string, newPath: string): Promise<number> => {
      const cleanOld = normalizeFolderPath(oldPath)
      const cleanNew = normalizeFolderPath(newPath)
      if (!cleanOld || cleanOld === cleanNew) return 0
      if (cleanNew && (cleanNew === cleanOld || cleanNew.startsWith(`${cleanOld}${FOLDER_SEP}`))) {
        return 0
      }
      const current = qc.getQueryData<MaterialItem[]>(qk.materials) ?? list.data ?? []
      let moved = 0
      for (const material of current) {
        const parsed = parseMaterialPath(material.title)
        if (parsed.folder !== cleanOld && !parsed.folder.startsWith(`${cleanOld}${FOLDER_SEP}`)) continue
        const suffix = parsed.folder === cleanOld ? '' : parsed.folder.slice(cleanOld.length + FOLDER_SEP.length)
        const targetFolder = cleanNew ? (suffix ? `${cleanNew}${FOLDER_SEP}${suffix}` : cleanNew) : suffix
        const nextTitle = buildMaterialTitle(targetFolder, parsed.name)
        if (nextTitle === material.title) continue
        const updated = await updateMaterial(material.id, { title: nextTitle })
        patch(updated)
        qc.setQueryData<MaterialItem>(detailKey(updated.id), prev =>
          prev ? { ...prev, title: updated.title, updated_at: updated.updated_at } : prev,
        )
        moved += 1
      }
      if (moved > 0) {
        await qc.invalidateQueries({ queryKey: qk.materials })
      }
      return moved
    },
    [list.data, patch, qc],
  )

  const moveManyToFolder = useCallback(
    async (materials: MaterialItem[], targetFolder: string) => {
      let moved = 0
      for (const material of materials) {
        const parsed = parseMaterialPath(material.title)
        const nextTitle = buildMaterialTitle(targetFolder, parsed.name)
        if (nextTitle === material.title) continue
        const updated = await updateMaterial(material.id, { title: nextTitle })
        patch(updated)
        moved += 1
      }
      if (moved > 0) {
        await qc.invalidateQueries({ queryKey: qk.materials })
        toast.success(targetFolder ? `已移动 ${moved} 份资料到「${targetFolder}」` : `已将 ${moved} 份资料移回根目录`)
      }
    },
    [patch, qc],
  )

  const removeMany = useCallback(
    async (ids: number[]) => {
      const deleted = new Set<number>()
      let failed = 0
      for (const id of ids) {
        try {
          await deleteMaterial(id)
          deleted.add(id)
          qc.removeQueries({ queryKey: detailKey(id) })
          qc.removeQueries({ queryKey: chaptersKey(id) })
        } catch {
          failed += 1
        }
      }
      if (deleted.size > 0) {
        qc.setQueryData<MaterialItem[]>(qk.materials, prev => (prev ?? []).filter(x => !deleted.has(x.id)))
        void qc.invalidateQueries({ queryKey: qk.projects })
        void qc.invalidateQueries({ queryKey: qk.dashboard })
        void qc.invalidateQueries({ queryKey: ['rag', 'health'] })
      }
      if (failed > 0) {
        toast.warning(`已删除 ${deleted.size} 份资料，${failed} 份删除失败`)
      } else if (deleted.size > 0) {
        toast.success(`已删除 ${deleted.size} 份资料`)
      }
    },
    [qc],
  )

  const setSortPreference = useCallback(
    async (folderPath: string, sortMode: MaterialSortMode | 'inherit' | null): Promise<MaterialSortPreferences> => {
      const cleanFolder = normalizeFolderPath(folderPath)
      const previous = normalizeSortPreferences(
        qc.getQueryData<MaterialSortPreferences>(qk.materialSortPreferences) ??
          readCachedSortPreferences(sortStorageKey),
      )
      const optimistic = applySortPreferenceUpdate(previous, cleanFolder, sortMode)
      await qc.cancelQueries({ queryKey: qk.materialSortPreferences })
      qc.setQueryData<MaterialSortPreferences>(qk.materialSortPreferences, optimistic)
      writeCachedSortPreferences(sortStorageKey, optimistic)
      try {
        const updated = normalizeSortPreferences(
          await updateMaterialSortPreference(cleanFolder, sortMode),
        )
        qc.setQueryData<MaterialSortPreferences>(qk.materialSortPreferences, updated)
        writeCachedSortPreferences(sortStorageKey, updated)
        return updated
      } catch (error) {
        qc.setQueryData<MaterialSortPreferences>(qk.materialSortPreferences, previous)
        writeCachedSortPreferences(sortStorageKey, previous)
        toast.error(getApiErrorMessage(error, '保存排序方式失败'))
        return previous
      }
    },
    [qc, sortStorageKey],
  )

  const remapSortPreferences = useCallback(
    async (oldPath: string, newPath: string | null): Promise<void> => {
      const cleanOld = normalizeFolderPath(oldPath)
      if (!cleanOld) return
      const cleanNew = newPath ? normalizeFolderPath(newPath) : null
      const previous = normalizeSortPreferences(
        qc.getQueryData<MaterialSortPreferences>(qk.materialSortPreferences) ??
          readCachedSortPreferences(sortStorageKey),
      )
      const optimistic = applySortPreferencesRemap(previous, cleanOld, cleanNew)
      await qc.cancelQueries({ queryKey: qk.materialSortPreferences })
      qc.setQueryData<MaterialSortPreferences>(qk.materialSortPreferences, optimistic)
      writeCachedSortPreferences(sortStorageKey, optimistic)
      try {
        const updated = normalizeSortPreferences(
          await remapMaterialSortPreferences(cleanOld, cleanNew),
        )
        qc.setQueryData<MaterialSortPreferences>(qk.materialSortPreferences, updated)
        writeCachedSortPreferences(sortStorageKey, updated)
      } catch {
        // Keep optimistic remapped cache if offline so renamed/deleted folders stay coherent.
      }
    },
    [qc, sortStorageKey],
  )

  return {
    list,
    projects,
    rag,
    sortPreferences,
    sortPreferencesQuery,
    setSortPreference,
    remapSortPreferences,
    uploads,
    uploadBatch,
    dismissUploadBatch,
    cancelUploadBatch,
    cancelUpload,
    upload,
    retryUpload,
    retryFailedBatch,
    refresh,
    importUrl,
    dismissUpload,
    remove,
    removeMany,
    retryIndex,
    setProjects,
    startLearning,
    createMarkdownDoc,
    saveMaterial,
    renameMaterial,
    renameOrMoveFolder,
    moveToFolder,
    moveManyToFolder,
  }
}
