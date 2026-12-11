import { useSyncExternalStore, type ReactNode } from 'react'
import * as RToast from '@radix-ui/react-toast'
import { Check, CircleAlert, Info, Quote, TriangleAlert, X } from 'lucide-react'
import { Button, IconButton } from './controls'
import s from './overlays.module.css'

/*
 * App-wide notifications. `toast.*` is callable from anywhere (services,
 * stores, event handlers); <Toaster/> renders the queue.
 */

export type ToastTone = 'info' | 'success' | 'warning' | 'danger' | 'evidence'

export interface ToastAction {
  label: string
  onClick: () => void
  variant?: 'primary' | 'secondary' | 'ghost'
}

export interface ToastItem {
  id: string
  tone: ToastTone
  title: ReactNode
  description?: ReactNode
  actions?: ToastAction[]
  /** ms; 0 keeps it until dismissed */
  duration: number
  open: boolean
  dedupeKey?: string
  updatedAt: number
}

type Listener = () => void

let items: ToastItem[] = []
const listeners = new Set<Listener>()
const removeTimers = new Map<string, number>()
const autoDismissTimers = new Map<string, number>()
let seq = 0

function clearRemoveTimer(id: string) {
  const timer = removeTimers.get(id)
  if (timer !== undefined) {
    window.clearTimeout(timer)
    removeTimers.delete(id)
  }
}

function clearAutoDismissTimer(id: string) {
  const timer = autoDismissTimers.get(id)
  if (timer !== undefined) {
    window.clearTimeout(timer)
    autoDismissTimers.delete(id)
  }
}

function scheduleAutoDismiss(id: string, duration: number) {
  clearAutoDismissTimer(id)
  if (duration <= 0) return
  const timer = window.setTimeout(() => {
    autoDismissTimers.delete(id)
    dismiss(id)
  }, duration)
  autoDismissTimers.set(id, timer)
}

function pruneOrphanTimers() {
  const alive = new Set(items.map(t => t.id))
  for (const id of removeTimers.keys()) {
    if (!alive.has(id)) clearRemoveTimer(id)
  }
  for (const id of autoDismissTimers.keys()) {
    if (!alive.has(id)) clearAutoDismissTimer(id)
  }
}

function emit() {
  for (const l of listeners) l()
}

function subscribe(l: Listener) {
  listeners.add(l)
  return () => listeners.delete(l)
}

function snapshot() {
  return items
}

const MAX_VISIBLE = 4
const BURST_WINDOW_MS = 500

function textFingerprint(node: ReactNode): string | null {
  if (node == null || typeof node === 'boolean') return ''
  if (typeof node === 'string' || typeof node === 'number') {
    return String(node).trim().replace(/\s+/g, ' ')
  }
  return null
}

function dedupeKeyFor(tone: ToastTone, title: ReactNode, description: ReactNode): string | undefined {
  const titleText = textFingerprint(title)
  const descText = textFingerprint(description)
  if (titleText === null || descText === null) return undefined
  return `${tone}\u0000${titleText}\u0000${descText}`
}

function push(
  tone: ToastTone,
  title: ReactNode,
  opts: { description?: ReactNode; actions?: ToastAction[]; duration?: number; id?: string } = {},
): string {
  const now = Date.now()
  const duration = opts.duration ?? (opts.actions?.length ? 6000 : tone === 'danger' ? 4500 : 2500)
  const dedupeKey = opts.id ? undefined : dedupeKeyFor(tone, title, opts.description)
  const existingById = opts.id ? items.find(t => t.id === opts.id) : undefined
  const existingDup = !existingById && dedupeKey
    ? [...items].reverse().find(t => t.open && t.dedupeKey === dedupeKey)
    : undefined

  const id = opts.id ?? (
    existingDup && now - existingDup.updatedAt < BURST_WINDOW_MS
      ? existingDup.id
      : `t${++seq}`
  )
  const next: ToastItem = {
    id,
    tone,
    title,
    description: opts.description,
    actions: opts.actions,
    duration,
    open: true,
    dedupeKey,
    updatedAt: now,
  }

  clearRemoveTimer(id)
  clearAutoDismissTimer(id)
  if (existingById) {
    items = items.map(t => (t.id === id ? next : t))
  } else if (existingDup) {
    // Keep only the latest copy of repeated notifications instead of stacking duplicates.
    items = [...items.filter(t => t.dedupeKey !== dedupeKey), next].slice(-MAX_VISIBLE - 2)
  } else {
    items = [...items, next].slice(-MAX_VISIBLE - 2)
  }
  pruneOrphanTimers()
  scheduleAutoDismiss(id, duration)
  emit()
  return id
}

function dismiss(id?: string) {
  const targets: string[] = []
  items = items.map(t => {
    if (id === undefined || t.id === id) {
      targets.push(t.id)
      return t.open ? { ...t, open: false } : t
    }
    return t
  })
  for (const targetId of targets) {
    clearAutoDismissTimer(targetId)
  }
  emit()
  // Allow each dismissed toast to finish its exit animation independently.
  for (const targetId of targets) {
    clearRemoveTimer(targetId)
    const timer = window.setTimeout(() => {
      removeTimers.delete(targetId)
      const prevLen = items.length
      items = items.filter(t => !(t.id === targetId && !t.open))
      if (items.length !== prevLen) emit()
    }, 260)
    removeTimers.set(targetId, timer)
  }
}

type ToastOpts = { description?: ReactNode; actions?: ToastAction[]; duration?: number; id?: string }

export const toast = {
  info: (title: ReactNode, opts?: ToastOpts) => push('info', title, opts),
  success: (title: ReactNode, opts?: ToastOpts) => push('success', title, opts),
  warning: (title: ReactNode, opts?: ToastOpts) => push('warning', title, opts),
  error: (title: ReactNode, opts?: ToastOpts) => push('danger', title, opts),
  evidence: (title: ReactNode, opts?: ToastOpts) => push('evidence', title, opts),
  dismiss,
}

const ICONS: Record<ToastTone, ReactNode> = {
  info: <Info />,
  success: <Check />,
  warning: <TriangleAlert />,
  danger: <CircleAlert />,
  evidence: <Quote />,
}

export function Toaster() {
  const list = useSyncExternalStore(subscribe, snapshot, snapshot)
  return (
    <RToast.Provider swipeDirection="left" label="通知">
      {list.slice(-MAX_VISIBLE).map(t => (
        <RToast.Root
          key={t.id}
          className={s.toast}
          data-tone={t.tone}
          open={t.open}
          duration={t.duration === 0 ? Infinity : t.duration}
          type={t.tone === 'danger' ? 'foreground' : 'background'}
          onOpenChange={o => {
            if (!o) dismiss(t.id)
          }}
        >
          <span className={s.toastIcon} aria-hidden>
            {ICONS[t.tone]}
          </span>
          <div className={s.toastBody}>
            <RToast.Title className={s.toastTitle}>{t.title}</RToast.Title>
            {t.description && <RToast.Description className={s.toastDesc}>{t.description}</RToast.Description>}
            {t.actions && t.actions.length > 0 && (
              <div className={s.toastActions}>
                {t.actions.map(a => (
                  <RToast.Action key={a.label} altText={a.label} asChild>
                    <Button
                      size="sm"
                      variant={a.variant ?? 'secondary'}
                      onClick={() => {
                        a.onClick()
                        dismiss(t.id)
                      }}
                    >
                      {a.label}
                    </Button>
                  </RToast.Action>
                ))}
              </div>
            )}
          </div>
          <RToast.Close asChild>
            <IconButton label="关闭通知" size="sm" noTooltip className={s.toastClose}>
              <X />
            </IconButton>
          </RToast.Close>
        </RToast.Root>
      ))}
      <RToast.Viewport className={s.toastViewport} />
    </RToast.Provider>
  )
}
