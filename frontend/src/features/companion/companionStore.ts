import { create } from 'zustand'
import type { CoachOrbStyle } from '../../services/coachApi'

/*
 * The coach orb: a small floating companion that speaks the coach's important
 * notifications and opens a quick chat. Pages tell it what the learner is
 * looking at (context); notification sources ask it to say something.
 */

const ENABLED_KEY = 'mx_orb_enabled'
const POSITION_KEY = 'mx_orb_position'
const SAID_KEY = (userId: number) => `mx_orb_said:${userId}`
const APPEARANCE_KEY = (userId: number) => `mx_orb_appearance:${userId}`
const MAX_SAID = 200
const VALID_ORB_STYLES = new Set<CoachOrbStyle>([
  'lantern', 'bearded_elder', 'seal', 'ember_jade', 'freeform',
  'classic', 'aurora', 'amber', 'mint', 'obsidian',
])

export function normalizeOrbStyle(style: string | null | undefined): CoachOrbStyle {
  if (!style || !VALID_ORB_STYLES.has(style as CoachOrbStyle)) return 'lantern'
  if (style === 'classic') return 'lantern'
  return style as CoachOrbStyle
}

export interface OrbAppearance {
  orbName: string | null
  orbAvatarUrl: string | null
  orbStyle: CoachOrbStyle
}

const DEFAULT_APPEARANCE: OrbAppearance = {
  orbName: null,
  orbAvatarUrl: null,
  orbStyle: 'lantern',
}

function parseAppearance(raw: string | null): OrbAppearance {
  try {
    const value = JSON.parse(raw || 'null') as Partial<OrbAppearance> | null
    if (!value || typeof value !== 'object') return DEFAULT_APPEARANCE
    const orbName = typeof value.orbName === 'string' && value.orbName.trim() ? value.orbName.trim().slice(0, 24) : null
    const orbAvatarUrl = typeof value.orbAvatarUrl === 'string' && value.orbAvatarUrl.trim() ? value.orbAvatarUrl.trim() : null
    const orbStyle = normalizeOrbStyle(value.orbStyle)
    return { orbName, orbAvatarUrl, orbStyle }
  } catch {
    return DEFAULT_APPEARANCE
  }
}

function readAppearance(userId: number): OrbAppearance {
  try { return parseAppearance(localStorage.getItem(APPEARANCE_KEY(userId))) } catch { return DEFAULT_APPEARANCE }
}

function writeAppearance(userId: number, value: OrbAppearance) {
  try { localStorage.setItem(APPEARANCE_KEY(userId), JSON.stringify(value)) } catch { /* memory only */ }
}

interface UtteranceContent {
  title: string
  body: string
  route: string | null
  actionLabel: string | null
}

/** A learning prompt with the action appropriate to its source. */
export type Utterance = UtteranceContent & (
  | { kind: 'coach'; nudgeId: string }
  | { kind: 'insight'; insightId: string; patternLabel?: string; quickReplies?: string[]; expiresAt: number }
  | { kind: 'review'; notificationId: number; expiresAt: number }
  | { kind: 'day_completion'; day: string; expiresAt: number; openSummary: () => void }
)

function utteranceId(u: Utterance): string {
  if (u.kind === 'coach') return u.nudgeId
  if (u.kind === 'insight') return `insight:${u.insightId}`
  if (u.kind === 'review') return `review:${u.notificationId}`
  return `day:${u.day}`
}

/** Position of the companion orb. When `x` is omitted, it docks half-hidden at `side` viewport edge. */
export interface OrbPosition {
  side: 'left' | 'right'
  y: number
  /** When set (0..1), companion floats freely at that x-ratio; when undefined, it docks half-hidden at `side` viewport edge. */
  x?: number
}

const DEFAULT_POSITION: OrbPosition = { side: 'right', y: 0.84 }

function readEnabled(): boolean {
  try { return localStorage.getItem(ENABLED_KEY) !== 'false' } catch { return true }
}

/** Nudges this account has already heard, across reloads, newest first. */
function readSaid(userId: number): string[] {
  try {
    const value = JSON.parse(localStorage.getItem(SAID_KEY(userId)) || '[]')
    return Array.isArray(value) ? value.filter((id): id is string => typeof id === 'string').slice(0, MAX_SAID) : []
  } catch { return [] }
}

function writeSaid(userId: number, ids: string[]) {
  try { localStorage.setItem(SAID_KEY(userId), JSON.stringify(ids.slice(0, MAX_SAID))) } catch { /* memory only */ }
}

function rememberSaid(userId: number | null, said: string[], nudgeId: string): string[] {
  if (said.includes(nudgeId)) return said
  const next = [nudgeId, ...said].slice(0, MAX_SAID)
  if (userId !== null) writeSaid(userId, next)
  return next
}

function parsePosition(raw: string | null): OrbPosition | null {
  try {
    const value = JSON.parse(raw || 'null') as Partial<OrbPosition> | null
    if (
      value &&
      (value.side === 'left' || value.side === 'right') &&
      typeof value.y === 'number' &&
      Number.isFinite(value.y) &&
      value.y >= 0 &&
      value.y <= 1
    ) {
      if (typeof value.x === 'number' && Number.isFinite(value.x) && value.x >= 0 && value.x <= 1) {
        return { side: value.side, y: value.y, x: value.x }
      }
      return { side: value.side, y: value.y }
    }
  } catch { /* ignore a malformed value from an older build */ }
  return null
}

function readPosition(): OrbPosition {
  try { return parsePosition(localStorage.getItem(POSITION_KEY)) ?? DEFAULT_POSITION } catch { return DEFAULT_POSITION }
}

export type CompanionMode = 'quick' | 'side'

interface CompanionState {
  enabled: boolean
  open: boolean
  mode: CompanionMode
  sideThreadId: number | null
  context: string | null
  speech: Utterance | null
  /** Important nudges that arrived while another bubble/chat was already active. */
  queue: Utterance[]
  /** The signed-in account; set by the orb. Nudges said to it are remembered across reloads. */
  userId: number | null
  /** Already accepted by the orb (the live presenter and bell feed can report the same nudge). */
  said: string[]
  position: OrbPosition
  orbName: string | null
  orbAvatarUrl: string | null
  orbStyle: CoachOrbStyle
  setUser: (id: number | null) => void
  setEnabled: (v: boolean) => void
  setOpen: (v: boolean) => void
  setMode: (mode: CompanionMode) => void
  setSideThreadId: (id: number | null) => void
  openSideThread: (threadId?: number | null) => void
  setContext: (v: string | null) => void
  setAppearance: (patch: Partial<OrbAppearance>, ownerId?: number | null) => void
  /** Returns false when the orb is disabled or the prompt belongs to a different account. */
  say: (u: Utterance, ownerId?: number) => boolean
  /** Consume the current bubble; the next queued nudge is shown immediately when chat is closed. */
  hush: () => void
  setPosition: (p: OrbPosition) => void
  /** Open the chat about something specific, e.g. the nudge in the bubble. */
  askAbout: (topic: string) => void
}

export const useCompanion = create<CompanionState>((set, get) => ({
  enabled: readEnabled(),
  open: false,
  mode: 'quick',
  sideThreadId: null,
  context: null,
  speech: null,
  queue: [],
  userId: null,
  said: [],
  position: readPosition(),
  ...DEFAULT_APPEARANCE,
  // Pages own the context, so switching accounts leaves it alone; presentation state must never cross accounts.
  setUser: id => {
    if (get().userId === id) return
    const appearance = id === null ? DEFAULT_APPEARANCE : readAppearance(id)
    set({
      userId: id,
      said: id === null ? [] : readSaid(id),
      speech: null,
      queue: [],
      open: false,
      mode: 'quick',
      sideThreadId: null,
      ...appearance,
    })
  },
  setEnabled: v => {
    try { localStorage.setItem(ENABLED_KEY, String(v)) } catch { /* session only */ }
    set({ enabled: v, ...(v ? {} : { open: false, speech: null, queue: [] }) })
  },
  setOpen: v => {
    const state = get()
    if (v) {
      // Clicking the orb while it is speaking counts as consuming that bubble. Queued nudges wait until chat closes.
      set({ open: true, speech: null })
      return
    }
    if (!state.open || state.speech || state.queue.length === 0) {
      set({ open: false })
      return
    }
    const [next, ...queue] = state.queue
    set({ open: false, speech: next, queue })
  },
  setMode: mode => set({ mode }),
  setSideThreadId: sideThreadId => set({ sideThreadId }),
  openSideThread: threadId =>
    set(state => ({
      open: true,
      mode: 'side',
      sideThreadId: threadId !== undefined ? threadId : state.sideThreadId,
      speech: null,
    })),
  setContext: v => set({ context: v }),
  setAppearance: (patch, ownerId) => {
    const state = get()
    const targetUser = ownerId !== undefined ? ownerId : state.userId
    const next: OrbAppearance = {
      orbName: patch.orbName !== undefined
        ? (typeof patch.orbName === 'string' && patch.orbName.trim() ? patch.orbName.trim().slice(0, 24) : null)
        : state.orbName,
      orbAvatarUrl: patch.orbAvatarUrl !== undefined
        ? (typeof patch.orbAvatarUrl === 'string' && patch.orbAvatarUrl.trim() ? patch.orbAvatarUrl.trim() : null)
        : state.orbAvatarUrl,
      orbStyle: patch.orbStyle !== undefined
        ? normalizeOrbStyle(patch.orbStyle)
        : state.orbStyle,
    }
    if (targetUser !== null) writeAppearance(targetUser, next)
    if (ownerId === undefined || ownerId === state.userId) {
      set(next)
    }
  },
  say: (u, ownerId) => {
    const { enabled, open, speech, queue, said, userId } = get()
    if (!enabled || (ownerId !== undefined && userId !== ownerId)) return false
    const id = utteranceId(u)
    if (said.includes(id) || (speech && utteranceId(speech) === id) || queue.some(item => utteranceId(item) === id)) return true
    const remembered = rememberSaid(userId, said, id)
    if (open || speech) {
      set({ queue: [...queue, u], said: remembered })
      return true
    }
    set({ speech: u, said: remembered })
    return true
  },
  hush: () => {
    const { open, queue } = get()
    if (open || queue.length === 0) {
      set({ speech: null })
      return
    }
    const [next, ...rest] = queue
    set({ speech: next, queue: rest })
  },
  setPosition: p => {
    try { localStorage.setItem(POSITION_KEY, JSON.stringify(p)) } catch { /* session only */ }
    set({ position: p })
  },
  // The current bubble is consumed by this explicit action. Other queued nudges wait until chat closes.
  askAbout: topic => set({ open: true, mode: 'quick', speech: null, context: topic }),
}))

/** Keep simple device-level orb preferences in sync across tabs. */
export function syncCompanionAcrossTabs(): () => void {
  const onStorage = (e: StorageEvent) => {
    if (e.key === ENABLED_KEY) {
      const enabled = e.newValue !== 'false'
      useCompanion.setState({ enabled, ...(enabled ? {} : { open: false, speech: null, queue: [] }) })
    }
    if (e.key === POSITION_KEY) {
      const position = parsePosition(e.newValue)
      if (position) useCompanion.setState({ position })
    }
    const uid = useCompanion.getState().userId
    if (uid !== null && e.key === APPEARANCE_KEY(uid)) {
      useCompanion.setState(parseAppearance(e.newValue))
    }
  }
  window.addEventListener('storage', onStorage)
  return () => window.removeEventListener('storage', onStorage)
}
