import { apiFetch } from './apiClient'
import type { RetrievalProjectionStatus } from './aiSettingsApi'

export interface KnowledgeExtractionStatus {
  status: 'not_started' | 'queued' | 'running' | 'succeeded' | 'partial' | 'failed' | 'cancelled'
  pending_claim_count: number
  pending_resolution_count: number
  deterministic_status: string
  llm_status: string
}

export interface MaterialItem {
  id: number
  title: string
  file_path?: string | null
  file_type?: string | null
  content?: string | null
  content_status?: string | null
  outline_status?: string | null
  page_count?: number | null
  book_mindmap_source?: string | null
  created_at: string
  updated_at: string
  project_ids?: number[] | null
  retrieval_projection?: RetrievalProjectionStatus | null
  knowledge_extraction?: KnowledgeExtractionStatus | null
}

export interface MaterialUploadResult extends MaterialItem {
  duplicate: boolean
}

export interface MaterialArchiveSkippedItem {
  filename: string
  reason: string
}

export interface MaterialArchiveUploadResult {
  uploaded: MaterialUploadResult[]
  skipped: MaterialArchiveSkippedItem[]
  failed: MaterialArchiveSkippedItem[]
  total_entries: number
}

export interface MaterialSearchResult {
  material_id: number
  title: string
  score: number
  text: string
}

export interface MaterialChapter {
  id: number
  title: string
  parent_id?: number | null
  order_index?: number | null
  page_start?: number | null
  page_end?: number | null
  content_status?: string | null
  has_content?: boolean
  has_mindmap?: boolean
  mindmap_source?: string | null
  mindmap_updated_at?: string | null
  mastery_level?: number | null
  mastery_projection?: import('./learningApi').ChapterMasteryProjection
}

export async function listMaterials(limit = 100, skip = 0): Promise<MaterialItem[]> {
  const requested = Math.max(0, limit)
  if (requested === 0) return []

  const items: MaterialItem[] = []
  let offset = Math.max(0, skip)
  while (items.length < requested) {
    const pageSize = Math.min(100, requested - items.length)
    const page = await apiFetch<MaterialItem[]>(`/api/materials/?skip=${offset}&limit=${pageSize}`)
    items.push(...page)
    if (page.length < pageSize) break
    offset += page.length
  }
  return items
}

export async function searchMaterials(
  query: string,
  options: { projectId?: number; topK?: number } = {},
): Promise<MaterialSearchResult[]> {
  const params = new URLSearchParams({ query })
  if (options.projectId != null) params.set('project_id', String(options.projectId))
  if (options.topK != null) params.set('top_k', String(options.topK))
  return apiFetch<MaterialSearchResult[]>(`/api/materials/search?${params.toString()}`)
}

export async function uploadMaterial(
  file: File,
  options: { title?: string; syncToRag?: boolean; signal?: AbortSignal; timeoutMs?: number } = {},
): Promise<MaterialUploadResult> {
  const formData = new FormData()
  formData.append('file', file)
  formData.append('title', options.title || file.name)
  formData.append('sync_to_rag', options.syncToRag === false ? 'false' : 'true')
  return apiFetch<MaterialUploadResult>('/api/materials/upload', {
    method: 'POST',
    body: formData,
    signal: options.signal,
    timeoutMs: options.timeoutMs ?? 120_000,
    quiet: true,
  })
}

export async function uploadMaterialArchive(
  file: File,
  options: { syncToRag?: boolean; baseFolder?: string; signal?: AbortSignal; timeoutMs?: number } = {},
): Promise<MaterialArchiveUploadResult> {
  const formData = new FormData()
  formData.append('file', file)
  formData.append('sync_to_rag', options.syncToRag === false ? 'false' : 'true')
  if (options.baseFolder && options.baseFolder.trim()) {
    formData.append('base_folder', options.baseFolder.trim())
  }
  return apiFetch<MaterialArchiveUploadResult>('/api/materials/upload-archive', {
    method: 'POST',
    body: formData,
    signal: options.signal,
    timeoutMs: options.timeoutMs ?? 300_000,
    quiet: true,
  })
}

export async function importMaterialFromUrl(
  url: string,
  options: { title?: string; syncToRag?: boolean } = {},
): Promise<MaterialUploadResult> {
  return apiFetch<MaterialUploadResult>('/api/materials/import-url', {
    method: 'POST',
    body: JSON.stringify({
      url: url.trim(),
      title: options.title?.trim() || undefined,
      sync_to_rag: options.syncToRag !== false,
    }),
  })
}

export function materialFileUrl(materialId: number): string {
  return `/api/materials/${materialId}/file`
}

export function materialAssetUrl(materialId: number, rawSrc: string): string {
  const trimmed = (rawSrc || '').trim()
  if (!trimmed) return ''
  if (/^(https?:|data:|blob:|\/api\/)/i.test(trimmed)) return trimmed
  const withoutQuery = trimmed.split(/[?#]/)[0]
  const rawSegments = withoutQuery.replace(/\\/g, '/').split('/')
  const normalized: string[] = []
  for (const seg of rawSegments) {
    if (!seg || seg === '.') continue
    if (seg === '..') {
      if (normalized.length > 0) normalized.pop()
      continue
    }
    normalized.push(seg)
  }
  const clean = normalized
    .map(seg => {
      try {
        return encodeURIComponent(decodeURIComponent(seg))
      } catch {
        return encodeURIComponent(seg)
      }
    })
    .join('/')
  if (!clean) return trimmed
  return `/api/materials/${materialId}/assets/${clean}`
}

export interface MaterialImageItem {
  material_id: number
  material_title: string
  asset_path: string
  url: string
  alt: string
  filename: string
  width?: number | null
  height?: number | null
  media_type?: string | null
  source: string
  context_snippet?: string
}

export async function listMaterialImages(
  materialId: number,
): Promise<{ material_id: number; images: MaterialImageItem[] }> {
  return apiFetch<{ material_id: number; images: MaterialImageItem[] }>(
    `/api/materials/${materialId}/images`,
  )
}

export function materialImageCropUrl(
  materialId: number,
  assetPath: string,
  bbox: [number, number, number, number],
): string {
  const [x, y, w, h] = bbox
  const params = new URLSearchParams({
    asset: assetPath || '__file__',
    x: String(x),
    y: String(y),
    w: String(w),
    h: String(h),
  })
  return `/api/materials/${materialId}/image-crop?${params.toString()}`
}

export async function uploadMaterialAsset(
  materialId: number,
  file: File,
  relativePath: string,
  options: { signal?: AbortSignal; timeoutMs?: number } = {},
): Promise<{ ok: boolean; path: string }> {
  const formData = new FormData()
  formData.append('relative_path', relativePath)
  formData.append('file', file)
  return apiFetch<{ ok: boolean; path: string }>(`/api/materials/${materialId}/assets`, {
    method: 'POST',
    body: formData,
    signal: options.signal,
    timeoutMs: options.timeoutMs ?? 60_000,
    quiet: true,
  })
}

export async function getMaterial(materialId: number): Promise<MaterialItem> {
  return apiFetch<MaterialItem>(`/api/materials/${materialId}`)
}

export async function createMaterial(data: {
  title: string
  content?: string
  file_type?: string
}): Promise<MaterialItem> {
  return apiFetch<MaterialItem>('/api/materials/create', {
    method: 'POST',
    body: JSON.stringify({
      title: data.title,
      content: data.content,
      file_type: data.file_type ?? 'md',
    }),
  })
}

export async function updateMaterial(
  materialId: number,
  data: { title?: string; content?: string },
): Promise<MaterialItem> {
  return apiFetch<MaterialItem>(`/api/materials/${materialId}`, {
    method: 'PATCH',
    body: JSON.stringify(data),
  })
}

export async function deleteMaterial(materialId: number): Promise<void> {
  await apiFetch(`/api/materials/${materialId}`, { method: 'DELETE' })
}

export async function listMaterialChapters(materialId: number): Promise<MaterialChapter[]> {
  return apiFetch<MaterialChapter[]>(`/api/materials/${materialId}/chapters`)
}

export interface DynamicRoadmapStep {
  order: number
  chapter_id: number
  title: string
  stage: string
  priority: 'core' | 'recommended' | 'optional'
  skippable: boolean
  skip_reason?: string | null
  reason: string
  prerequisites: number[]
  estimated_minutes: number
}

export interface DynamicMaterialRoadmap {
  generated_by: 'ai' | 'rules'
  reordered: boolean
  summary: string
  user_intent?: string | null
  updated_at?: string | null
  steps: DynamicRoadmapStep[]
}

export interface MaterialWorkspace {
  material_id: number
  title: string
  file_type?: string | null
  page_count?: number | null
  outline_status: string
  is_scanned: boolean
  goal_id?: number | null
  book_mindmap_source: string
  merged_mindmap_source: string
  chapters_with_mindmap: number
  dynamic_roadmap: DynamicMaterialRoadmap
  chapters: MaterialChapter[]
}

export interface ChapterExtractResult {
  chapter_id: number
  material_id: number
  title: string
  page_start?: number | null
  page_end?: number | null
  content_status: string
  content: string
  extracted_now: boolean
  is_scanned: boolean
  subchapters_created: number
  subchapters: Array<{
    id: number
    title: string
    page_start?: number | null
    page_end?: number | null
    content_status?: string | null
  }>
}

export interface ChapterMindmapSaveResult {
  material_id: number
  chapter_id: number
  title: string
  mindmap_source: string
  mindmap_updated_at?: string | null
  merged_mindmap_source: string
  chapters_with_mindmap: number
  total_chapters: number
}

export interface MergedMindmapResult {
  material_id: number
  title: string
  merged_mindmap_source: string
  chapters_with_mindmap: number
  total_chapters: number
}

export interface ExportMindmapNoteResult {
  note_id: number
  title: string
  material_id: number
  chapter_id?: number | null
  scope: 'chapter' | 'merged'
}

export async function getMaterialWorkspace(materialId: number): Promise<MaterialWorkspace> {
  return apiFetch<MaterialWorkspace>(`/api/materials/${materialId}/workspace`)
}

export async function prepareMaterialWorkspace(
  materialId: number,
  options: { user_intent?: string; force_refresh?: boolean } = {},
): Promise<MaterialWorkspace> {
  return apiFetch<MaterialWorkspace>(`/api/materials/${materialId}/workspace/prepare`, {
    method: 'POST',
    body: JSON.stringify(options),
  })
}

export async function extractMaterialChapter(
  materialId: number,
  chapterId: number,
): Promise<ChapterExtractResult> {
  return apiFetch<ChapterExtractResult>(`/api/materials/${materialId}/chapters/${chapterId}/extract`, {
    method: 'POST',
  })
}

export async function saveChapterMindmap(
  materialId: number,
  chapterId: number,
  mindmapSource: string,
): Promise<ChapterMindmapSaveResult> {
  return apiFetch<ChapterMindmapSaveResult>(`/api/materials/${materialId}/chapters/${chapterId}/mindmap`, {
    method: 'PUT',
    body: JSON.stringify({ mindmap_source: mindmapSource }),
  })
}

export async function getMergedMaterialMindmap(materialId: number): Promise<MergedMindmapResult> {
  return apiFetch<MergedMindmapResult>(`/api/materials/${materialId}/mindmap/merged`)
}

export async function exportMaterialMindmapToNote(
  materialId: number,
  body: { scope: 'chapter' | 'merged'; chapter_id?: number; title?: string },
): Promise<ExportMindmapNoteResult> {
  return apiFetch<ExportMindmapNoteResult>(`/api/materials/${materialId}/mindmap/export-note`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}
