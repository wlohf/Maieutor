import { useCallback, useEffect, useMemo, useReducer, useRef } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import {
  getPeriodPlan,
  getPlan,
  readScopedPlanDraft,
  savePeriodPlan,
  savePlan,
  writeScopedPlanDraft,
  type PeriodOverviewResponse,
  type PlanItem,
  type PlanSaveSource,
  type PlanScope,
} from '../../services/planApi'
import { getApiErrorMessage } from '../../services/apiClient'
import { captureApiSession } from '../../services/sessionScope'
import { previewOf, statsOf } from './planModel'

export type SaveState = 'saved' | 'dirty' | 'saving' | 'error' | 'conflict'

export interface PlanDocTarget {
  scope: PlanScope
  key: string
}

export interface ServerPlanDoc {
  content: string
  version?: number
}

export interface PlanDocConflict {
  content: string
  version: number
}

const AUTOSAVE_MS = 900

function extractInlineConflict(error: unknown): PlanDocConflict | null {
  const detail = (error as { detail?: unknown } | null)?.detail
  if (!detail || typeof detail !== 'object') return null
  const current = (detail as { current?: unknown }).current
  if (!current || typeof current !== 'object') return null
  const content = (current as { content?: unknown }).content
  const version = (current as { version?: unknown }).version
  if (typeof content !== 'string') return null
  return { content, version: typeof version === 'number' ? version : 0 }
}

function patchOverview(
  prev: PeriodOverviewResponse | undefined,
  scope: PlanScope,
  key: string,
  content: string,
  version: number,
): PeriodOverviewResponse | undefined {
  if (!prev) return prev
  const preview = previewOf(content)
  const stats = statsOf(content)
  const updatedAt = new Date().toISOString()

  if (scope === 'month') {
    const patchMonth = <T extends PeriodOverviewResponse['month_plan']>(item: T): T =>
      item.period_key === key
        ? { ...item, content, version, preview, checklist_total: stats.total, checklist_done: stats.done, updated_at: updatedAt }
        : item
    return {
      ...prev,
      month_plan: patchMonth(prev.month_plan),
      recent_months: prev.recent_months.map(patchMonth),
    }
  }

  if (scope === 'week') {
    return {
      ...prev,
      weeks: prev.weeks.map(w =>
        w.period_key === key
          ? { ...w, content, version, preview, checklist_total: stats.total, checklist_done: stats.done, updated_at: updatedAt }
          : w,
      ),
    }
  }

  // scope === 'day'
  if (key.slice(0, 7) !== prev.month) return prev
  const exists = prev.days.some(d => d.date === key)
  const nextItem = {
    date: key,
    content,
    version,
    preview,
    checklist_total: stats.total,
    checklist_done: stats.done,
    updated_at: updatedAt,
  }
  const days = exists
    ? prev.days.map(d => (d.date === key ? nextItem : d))
    : content.trim()
      ? [...prev.days, nextItem].sort((a, b) => a.date.localeCompare(b.date))
      : prev.days
  return { ...prev, days }
}

/**
 * Unified autosave & optimistic-locking document hook across Month / Week / Day plans.
 * Each `{ scope, key }` owns its crash-safe localStorage draft, base version, and
 * serialized save flight; successful saves immediately patch and refresh overview caches.
 */
export function usePlanDoc(
  target: PlanDocTarget,
  serverPlan: ServerPlanDoc | undefined,
  ready: boolean,
  rangeKey?: readonly unknown[],
) {
  const qc = useQueryClient()
  const [, render] = useReducer(n => n + 1, 0)
  const userId = captureApiSession().userId
  const targetScope = target.scope
  const targetKey = target.key

  const doc = useMemo(() => {
    const draft = readScopedPlanDraft(targetScope, targetKey)
    return {
      planScope: targetScope,
      key: targetKey,
      rangeKey: undefined as readonly unknown[] | undefined,
      session: captureApiSession(),
      content: draft?.content ?? '',
      version: draft?.version ?? 0,
      source: 'manual' as PlanSaveSource,
      dirty: !!draft,
      restored: !!draft,
      ready: false,
      state: (draft ? 'dirty' : 'saved') as SaveState,
      error: null as string | null,
      conflict: null as PlanDocConflict | null,
      flight: null as Promise<boolean> | null,
      timer: null as number | null,
    }
  }, [targetScope, targetKey, userId])

  const active = useRef<typeof doc | null>(doc)
  active.current = doc
  doc.rangeKey = rangeKey

  const publish = useCallback(() => {
    if (active.current === doc && !doc.session.signal.aborted) render()
  }, [doc])

  const persist = useCallback(() => {
    doc.session.assertActive()
    try {
      writeScopedPlanDraft(
        doc.planScope,
        doc.key,
        doc.dirty ? { content: doc.content, version: doc.version } : null,
      )
    } catch {
      doc.error = '本机草稿存储失败，请保持页面打开并重试保存'
    }
  }, [doc])

  const loadConflict = useCallback(async () => {
    try {
      const latest =
        doc.planScope === 'day'
          ? await getPlan(doc.key)
          : await getPeriodPlan(doc.planScope, doc.key)
      doc.session.assertActive()
      doc.conflict = { content: latest.content, version: latest.version ?? 0 }
      doc.error = null
    } catch (e) {
      if (!doc.session.signal.aborted) {
        doc.error = getApiErrorMessage(e, '读取服务器最新计划失败，请重试')
      }
    }
    publish()
  }, [doc, publish])

  const flush = useCallback(async (): Promise<boolean> => {
    if (doc.timer != null) {
      window.clearTimeout(doc.timer)
      doc.timer = null
    }
    if (doc.session.signal.aborted || !doc.ready || doc.state === 'conflict') return false
    if (doc.flight) return doc.flight
    if (!doc.dirty) return true

    const cacheKey = doc.rangeKey
    const run = async () => {
      // Edits made during a save use the acknowledged version in the next request.
      while (doc.dirty && !doc.session.signal.aborted) {
        const content = doc.content
        const saveSource = doc.source
        doc.state = 'saving'
        publish()
        try {
          const saved =
            doc.planScope === 'day'
              ? await savePlan(doc.key, content, doc.version)
              : await savePeriodPlan(doc.planScope, doc.key, content, doc.version, saveSource)
          doc.session.assertActive()
          const nextVersion = saved.version ?? 0
          doc.version = nextVersion
          doc.source = 'manual'
          if (doc.content === content) {
            doc.content = saved.content
            doc.dirty = false
            doc.restored = false
          }
          doc.error = null
          persist()
          doc.state = doc.dirty ? 'dirty' : 'saved'

          // Immediately reflect saved content/stats in overview & optional range cache.
          qc.setQueriesData<PeriodOverviewResponse>(
            { queryKey: ['plans', 'overview'] },
            prev => patchOverview(prev, doc.planScope, doc.key, saved.content, nextVersion),
          )
          if (doc.planScope === 'day' && cacheKey) {
            qc.setQueryData<PlanItem[]>(cacheKey, prev => {
              const list = prev ?? []
              const item: PlanItem = { date: doc.key, content: saved.content, version: nextVersion }
              return list.some(p => p.date === doc.key)
                ? list.map(p => (p.date === doc.key ? item : p))
                : [...list, item]
            })
          }
          if (doc.planScope !== 'day') {
            qc.setQueryData(['plans', 'period', doc.planScope, doc.key], saved)
          } else {
            qc.setQueryData(['plans', 'day', doc.key], saved)
          }
          void qc.invalidateQueries({ queryKey: ['plans', 'overview'] })
          publish()
        } catch (e) {
          if (doc.session.signal.aborted) return false
          doc.error = getApiErrorMessage(e, '保存失败，草稿保留在本机')
          const isConflict = (e as { status?: number }).status === 409
          doc.state = isConflict ? 'conflict' : 'error'
          if (isConflict) {
            const inline = extractInlineConflict(e)
            if (inline) {
              doc.conflict = inline
              publish()
            } else {
              publish()
              await loadConflict()
            }
          } else {
            publish()
          }
          return false
        }
      }
      return !doc.dirty
    }

    doc.flight = run()
    try {
      return await doc.flight
    } finally {
      doc.flight = null
    }
  }, [doc, loadConflict, persist, publish, qc])

  useEffect(() => {
    if (!ready || doc.session.signal.aborted || doc.flight) return
    doc.ready = true
    const content = serverPlan?.content ?? ''
    const version = serverPlan?.version ?? 0
    if (!doc.dirty || doc.content === content) {
      doc.content = content
      doc.version = version
      doc.dirty = false
      doc.restored = false
      doc.state = 'saved'
      doc.error = null
      doc.conflict = null
      persist()
    } else if (doc.version !== version) {
      if (doc.timer != null) {
        window.clearTimeout(doc.timer)
        doc.timer = null
      }
      doc.state = 'conflict'
      doc.conflict = { content, version }
    }
    publish()
  }, [doc, ready, serverPlan?.content, serverPlan?.version, persist, publish])

  const setContent = useCallback(
    (next: string | ((prev: string) => string), source: PlanSaveSource = 'manual') => {
      if (doc.session.signal.aborted || !doc.ready) return
      const content = typeof next === 'function' ? next(doc.content) : next
      if (content === doc.content) return
      doc.content = content
      doc.dirty = true
      if (source === 'ai_apply') doc.source = 'ai_apply'
      doc.error = null
      persist()
      if (doc.state !== 'conflict') {
        doc.state = doc.flight ? 'saving' : 'dirty'
        if (doc.timer != null) window.clearTimeout(doc.timer)
        doc.timer = window.setTimeout(() => void flush(), AUTOSAVE_MS)
      }
      publish()
    },
    [doc, flush, persist, publish],
  )

  const keepBoth = useCallback(() => {
    if (!doc.conflict || doc.session.signal.aborted) return
    doc.content = `${doc.conflict.content}\n\n## 保留的本地草稿（待整理）\n${doc.content.replace(/<!--\s*task:\d+:v\d+\s*-->/g, '')}`
    doc.version = doc.conflict.version ?? 0
    doc.conflict = null
    doc.state = 'dirty'
    doc.error = null
    doc.dirty = true
    persist()
    publish()
    // Let the learner inspect the merge before saving or making another edit.
  }, [doc, persist, publish])

  useEffect(() => {
    active.current = doc
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      if (!doc.dirty) return
      e.preventDefault()
      e.returnValue = ''
    }
    window.addEventListener('beforeunload', onBeforeUnload)
    return () => {
      window.removeEventListener('beforeunload', onBeforeUnload)
      if (doc.timer != null) window.clearTimeout(doc.timer)
      // Drafts are already durable. Only flush the document this effect owns.
      if (doc.dirty && doc.state !== 'conflict') void flush()
      if (active.current === doc) active.current = null
    }
  }, [doc, flush])

  return {
    content: doc.content,
    state: doc.state,
    error: doc.error,
    conflict: doc.conflict,
    restored: doc.restored,
    current: () => doc.content,
    setContent,
    flush,
    keepBoth,
    retry: () => (doc.state === 'conflict' ? loadConflict() : flush()),
  }
}
