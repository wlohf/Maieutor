import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { MoreHorizontal, X } from 'lucide-react'
import { Button, IconButton, Menu, toast } from '../../ui'
import { useAuthStore } from '../../stores/authStore'
import { usePomodoroStore } from '../../stores/pomodoroStore'
import { useShell } from '../../app/shell/shellStore'
import { coachInsightDiscussRoute, routeWithCoachAttempt, safeInternalRoute } from '../../app/coachRoutes'
import { shouldInterrupt } from '../../app/shell/globalBehaviours'
import {
  getCoachPreferences,
  listCoachInsights,
  markCoachInsightShown,
  markCoachNudgeShown,
  recordCoachNudgeFeedback,
  respondToCoachInsight,
  startCoachNudgeAction,
} from '../../services/coachApi'
import { qk } from '../../app/queryClient'
import { parseServerTime } from '../../lib/dates'
import { getNotificationUnreadCount, listNotifications, markNotificationRead } from '../../services/notificationApi'
import { captureApiSession } from '../../services/sessionScope'
import { refreshNotifications } from '../notifications/NotificationBell'
import { syncCompanionAcrossTabs, useCompanion, type OrbPosition, type Utterance } from './companionStore'
import { CompanionArtwork } from './CompanionArtwork'
import { parseConversationRouteId } from '../../services/conversationRoute'
import s from './companion.module.css'

const QuickChat = lazy(() => import('./QuickChat').then(m => ({ default: m.QuickChat })))
const CoachSidePanel = lazy(() => import('./CoachSidePanel').then(m => ({ default: m.CoachSidePanel })))

const BUBBLE_MS = 15_000
const DRAG_THRESHOLD = 5
const EDGE_SNAP_PX = 36
const TYPING_IDLE_MS = 30_000

export interface ClientFocusGuardState {
  pomodoroRunning: boolean
  pomodoroPaused: boolean
  pomodoroMode: 'focus' | 'break'
  isActivelyTyping: boolean
  hasUnsubmittedInput: boolean
}

/** Final client-side focus protection check (C16): local state only, never logs keystrokes or screen content. */
export function isClientFocusProtected(state: ClientFocusGuardState): boolean {
  if (state.pomodoroRunning && !state.pomodoroPaused && state.pomodoroMode === 'focus') {
    return true
  }
  return state.isActivelyTyping || state.hasUnsubmittedInput
}

/** Suppress unrelated proactive bubble nudges during active focus/typing without blocking user-initiated chat or save errors. */
export function shouldSuppressOrbUtterance(
  utterance: Utterance | null,
  focusState: ClientFocusGuardState,
): boolean {
  if (!utterance || !isClientFocusProtected(focusState)) return false
  return utterance.kind === 'coach' || utterance.kind === 'insight' || utterance.kind === 'review'
}

export function isExternalEditableElement(target: EventTarget | null): target is HTMLElement {
  if (!target || !(target instanceof HTMLElement)) return false
  if (target.closest('[data-coach-orb-panel]')) return false
  if (target instanceof HTMLTextAreaElement) return true
  if (target instanceof HTMLInputElement) {
    const t = (target.type || 'text').toLowerCase()
    return !['button', 'submit', 'reset', 'checkbox', 'radio', 'hidden', 'file', 'range', 'color'].includes(t)
  }
  return target.isContentEditable
}

export function editableHasContent(el: HTMLElement): boolean {
  if (el instanceof HTMLTextAreaElement || el instanceof HTMLInputElement) {
    return el.value.trim().length > 0
  }
  return (el.textContent ?? '').trim().length > 0
}

function useViewport() {
  const read = () => ({ w: window.innerWidth, h: window.innerHeight })
  const [vp, setVp] = useState(read)
  useEffect(() => {
    const onResize = () => setVp(read())
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [])
  return vp
}

function geometry(vp: { w: number; h: number }) {
  const narrow = vp.w <= 640
  const size = narrow ? 48 : 56
  const margin = narrow ? 16 : 20
  return { narrow, size, margin, maxTop: Math.max(margin, vp.h - size - margin) }
}

/** Where the orb sits for a stored position. */
export function orbBox(position: OrbPosition, vp: { w: number; h: number }) {
  const g = geometry(vp)
  const top = g.margin + position.y * (g.maxTop - g.margin)
  const left = position.x !== undefined
    ? Math.round(position.x * Math.max(0, vp.w - g.size))
    : position.side === 'left'
      ? (g.narrow ? g.margin : 0)
      : (g.narrow ? vp.w - g.size - g.margin : vp.w - g.size)
  return { ...g, top, left }
}

/** Dock to a viewport edge when released within EDGE_SNAP_PX; otherwise float freely on desktop. */
export function snapPosition(left: number, top: number, vp: { w: number; h: number }): OrbPosition {
  const g = geometry(vp)
  const span = g.maxTop - g.margin
  const y = span > 0 ? Math.min(1, Math.max(0, (top - g.margin) / span)) : 1
  const side: 'left' | 'right' = left + g.size / 2 > vp.w / 2 ? 'right' : 'left'
  if (g.narrow) {
    return { side, y }
  }
  if (left <= EDGE_SNAP_PX) {
    return { side: 'left', y }
  }
  if (left + g.size >= vp.w - EDGE_SNAP_PX) {
    return { side: 'right', y }
  }
  const maxLeft = Math.max(1, vp.w - g.size)
  const x = Math.min(1, Math.max(0, left / maxLeft))
  return { side, x, y }
}

const onCoachPage = (pathname: string) => pathname === '/' || pathname.startsWith('/conversations')

function parseRouteConversationId(pathname: string): number | null {
  const m = /^\/conversations\/([^/]+)/.exec(pathname)
  return m ? parseConversationRouteId(m[1]) : null
}

export function CoachOrb({ ready }: { ready: boolean }) {
  const userId = useAuthStore(st => st.user?.id)
  // A new instance per account: its chat, speech and requests never cross accounts.
  return userId ? <AccountOrb key={userId} userId={userId} ready={ready} /> : null
}

function AccountOrb({ userId, ready }: { userId: number; ready: boolean }) {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const { pathname } = useLocation()
  const immersive = useShell(st => st.immersive)
  const rightRailCount = useShell(st => st.rightRailCount)
  const asideOpen = useShell(st => st.asideOpen)
  const covered = useShell(st => st.settingsOpen || st.onboardingOpen || st.conflictsOpen || st.commandOpen || st.mobileNavOpen)
  const createdAt = useAuthStore(st => st.user?.created_at)
  const { enabled, open, mode, speech, position, orbName, orbAvatarUrl, orbStyle, setUser, setOpen, setMode, hush, setPosition, askAbout, setAppearance } = useCompanion()
  const [avatarFailed, setAvatarFailed] = useState(false)
  const vp = useViewport()
  const box = orbBox(position, vp)
  const [busy, setBusy] = useState(false)
  const [live, setLive] = useState<{ left: number; top: number } | null>(null)
  const liveRef = useRef<{ left: number; top: number } | null>(null)
  const drag = useRef<{ x: number; y: number; left: number; top: number; moved: boolean } | null>(null)
  const suppressClick = useRef(false)
  const inCoach = onCoachPage(pathname)
  const routeConversationId = parseRouteConversationId(pathname)
  const hidden = !ready || (!enabled && !(open && mode === 'side')) || immersive
  const [visible, setVisible] = useState(() => document.visibilityState !== 'hidden')
  const pomodoroRunning = usePomodoroStore(st => st.isRunning)
  const pomodoroPaused = usePomodoroStore(st => st.isPaused)
  const pomodoroMode = usePomodoroStore(st => st.timerMode)
  const [isActivelyTyping, setIsActivelyTyping] = useState(false)
  const [hasUnsubmittedInput, setHasUnsubmittedInput] = useState(() => {
    const active = typeof document !== 'undefined' ? document.activeElement : null
    return isExternalEditableElement(active) && editableHasContent(active)
  })
  const typingTimerRef = useRef<number | null>(null)
  const focusGuardState = useMemo<ClientFocusGuardState>(() => ({
    pomodoroRunning,
    pomodoroPaused,
    pomodoroMode,
    isActivelyTyping,
    hasUnsubmittedInput,
  }), [pomodoroRunning, pomodoroPaused, pomodoroMode, isActivelyTyping, hasUnsubmittedInput])
  const focusProtected = isClientFocusProtected(focusGuardState)
  const canSpeak = visible && !hidden && !open && !covered && !inCoach
  const expired = speech !== null && 'expiresAt' in speech && speech.expiresAt <= Date.now()
  const suppressedByFocus = shouldSuppressOrbUtterance(speech, focusGuardState)
  const prompt = canSpeak && !expired && !suppressedByFocus ? speech : null
  const shown = useRef(new Set<string>())

  useEffect(() => {
    const clearTypingTimer = () => {
      if (typingTimerRef.current !== null) {
        window.clearTimeout(typingTimerRef.current)
        typingTimerRef.current = null
      }
    }
    const onInput = (event: Event) => {
      if (!isExternalEditableElement(event.target)) return
      const hasDraft = editableHasContent(event.target)
      setHasUnsubmittedInput(hasDraft)
      if (hasDraft) {
        setIsActivelyTyping(true)
        clearTypingTimer()
        typingTimerRef.current = window.setTimeout(() => {
          setIsActivelyTyping(false)
          typingTimerRef.current = null
        }, TYPING_IDLE_MS)
      } else {
        setIsActivelyTyping(false)
        clearTypingTimer()
      }
    }
    const onFocusIn = (event: FocusEvent) => {
      if (!isExternalEditableElement(event.target)) return
      setHasUnsubmittedInput(editableHasContent(event.target))
    }
    const onFocusOut = (event: FocusEvent) => {
      if (!isExternalEditableElement(event.target)) return
      clearTypingTimer()
      setIsActivelyTyping(false)
      const next = event.relatedTarget
      setHasUnsubmittedInput(isExternalEditableElement(next) && editableHasContent(next))
    }
    const onSubmit = () => {
      clearTypingTimer()
      setIsActivelyTyping(false)
      setHasUnsubmittedInput(false)
    }
    document.addEventListener('input', onInput, true)
    document.addEventListener('focusin', onFocusIn, true)
    document.addEventListener('focusout', onFocusOut, true)
    document.addEventListener('submit', onSubmit, true)
    return () => {
      clearTypingTimer()
      document.removeEventListener('input', onInput, true)
      document.removeEventListener('focusin', onFocusIn, true)
      document.removeEventListener('focusout', onFocusOut, true)
      document.removeEventListener('submit', onSubmit, true)
    }
  }, [])

  useEffect(() => {
    setUser(userId)
    return () => setUser(null)
  }, [setUser, userId])
  useEffect(() => syncCompanionAcrossTabs(), [])
  useEffect(() => {
    const update = () => setVisible(document.visibilityState !== 'hidden')
    document.addEventListener('visibilitychange', update)
    return () => document.removeEventListener('visibilitychange', update)
  }, [])
  useEffect(() => { if (hidden && open) setOpen(false) }, [hidden, open, setOpen])

  // Clicking outside the orb panel (e.g. back to the main chat thread) collapses it automatically.
  useEffect(() => {
    if (!open) return
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as HTMLElement | null
      if (!target) return
      if (
        target.closest('[data-coach-orb-panel]') ||
        target.closest('[data-coach-orb-trigger]') ||
        target.closest('[data-side-pick-popover]') ||
        target.closest('[data-side-thread-nav]') ||
        target.closest('[data-radix-popper-content-wrapper]') ||
        target.closest('[role="menu"]') ||
        target.closest('[role="listbox"]') ||
        target.closest('[role="dialog"]:not([data-coach-orb-panel])')
      ) {
        return
      }
      setOpen(false)
    }
    document.addEventListener('pointerdown', onPointerDown)
    return () => document.removeEventListener('pointerdown', onPointerDown)
  }, [open, setOpen])

  useEffect(() => {
    setAvatarFailed(false)
  }, [orbAvatarUrl])

  // Sync orb custom name, avatar and style from backend preferences.
  const prefsQuery = useQuery({
    queryKey: qk.coachPreferences,
    queryFn: () => getCoachPreferences(),
    enabled: ready && typeof getCoachPreferences === 'function',
    staleTime: 60_000,
    retry: false,
  })
  useEffect(() => {
    const data = prefsQuery.data
    if (!data) return
    if ('orb_name' in data || 'orb_avatar_url' in data || 'orb_style' in data) {
      setAppearance({
        orbName: data.orb_name ?? null,
        orbAvatarUrl: data.orb_avatar_url ?? null,
        orbStyle: data.orb_style ?? 'classic',
      }, userId)
    }
  }, [prefsQuery.data, setAppearance, userId])

  // The same unread count the bell shows; the orb wears it as a dot.
  const scope = useMemo(() => captureApiSession(), [userId])
  const unread = useQuery({
    queryKey: ['notifications', userId, 'count'],
    queryFn: ({ signal }) => getNotificationUnreadCount(signal, scope),
    enabled: ready && enabled,
    staleTime: 10_000, refetchInterval: 60_000, refetchIntervalInBackground: false, retry: false,
  })
  const count = unread.data ?? 0

  // Important coach nudges created on the server (e.g. the proactive coach) arrive through the bell feed.
  const speakable = useQuery({
    queryKey: ['notifications', userId, 'speakable', count],
    queryFn: ({ signal }) => listNotifications({ limit: 10, unreadOnly: true }, signal, scope),
    enabled: ready && enabled && count > 0,
    staleTime: 30_000, retry: false,
  })
  useEffect(() => {
    if (focusProtected || !shouldInterrupt('high', createdAt)) return
    const item = (speakable.data?.items ?? []).find(n =>
      n.kind === 'coach' && n.priority === 'high' && n.source_type === 'coach_nudge' && n.source_id
      && !useCompanion.getState().said.includes(n.source_id))
    if (!item?.source_id) return
    useCompanion.getState().say({
      kind: 'coach', nudgeId: item.source_id, title: item.title, body: item.body,
      route: item.route, actionLabel: item.action_label,
    }, userId)
  }, [createdAt, focusProtected, speakable.data, userId])

  // Low-disturbance metacognitive whisper: only surface unseen orb_whisper or high-severity insights.
  const insightsQuery = useQuery({
    queryKey: qk.coachInsights('active'),
    queryFn: () => listCoachInsights('active', 5),
    enabled: ready && enabled && typeof listCoachInsights === 'function',
    staleTime: 60_000,
    retry: false,
  })
  useEffect(() => {
    if (focusProtected || !shouldInterrupt('high', createdAt)) return
    const now = Date.now()
    const item = (insightsQuery.data?.items ?? []).find(i => {
      if (i.status !== 'pending') return false
      if (i.delivery_mode !== 'orb_whisper' && i.severity !== 'high') return false
      if (i.expires_at) {
        const exp = parseServerTime(i.expires_at)
        if (!exp || exp.getTime() <= now) return false
      }
      return !useCompanion.getState().said.includes(`insight:${i.id}`)
    })
    if (!item) return
    useCompanion.getState().say({
      kind: 'insight',
      insightId: item.id,
      title: item.title,
      body: item.reflection_question,
      route: null,
      patternLabel: item.pattern_label,
      quickReplies: item.quick_replies?.slice(0, 2),
      actionLabel: '聊聊这个',
      expiresAt: Date.now() + BUBBLE_MS,
    }, userId)
  }, [createdAt, focusProtected, insightsQuery.data, userId])

  // Count a suggestion or whisper as shown only after the bubble can actually appear.
  useEffect(() => {
    if (prompt?.kind === 'coach' && !shown.current.has(prompt.nudgeId)) {
      shown.current.add(prompt.nudgeId)
      void markCoachNudgeShown(prompt.nudgeId)
      return
    }
    if (prompt?.kind === 'insight') {
      const key = `insight:${prompt.insightId}`
      if (shown.current.has(key)) return
      shown.current.add(key)
      if (typeof markCoachInsightShown === 'function') {
        void markCoachInsightShown(prompt.insightId)
      }
    }
  }, [prompt])

  // Hidden tabs, overlays and full-screen learning don't consume the reading time.
  const [holding, setHolding] = useState(false)
  useEffect(() => {
    if (canSpeak && expired) { hush(); return }
    if (!prompt || holding) return
    const delay = 'expiresAt' in prompt
      ? Math.max(0, Math.min(BUBBLE_MS, prompt.expiresAt - Date.now()))
      : BUBBLE_MS
    const timer = window.setTimeout(hush, delay)
    return () => window.clearTimeout(timer)
  }, [canSpeak, expired, holding, hush, prompt])

  const respondInsight = async (
    u: Extract<Utterance, { kind: 'insight' }>,
    action: 'discuss' | 'dismiss',
    replyText?: string,
  ) => {
    hush()
    if (typeof respondToCoachInsight !== 'function') return
    const res = await respondToCoachInsight(u.insightId, {
      action,
      ...(replyText ? { reply_text: replyText } : {}),
    })
    if (scope.signal.aborted) return
    void qc.invalidateQueries({ queryKey: ['coach', 'insights'] })
    if (action === 'discuss') {
      if (res) navigate(coachInsightDiscussRoute(res))
      else toast.error('暂时无法开启反思对话，请稍后再试')
    }
  }

  const start = async (u: Utterance) => {
    if (u.kind === 'insight') {
      await respondInsight(u, 'discuss')
      return
    }
    hush()
    if (u.kind === 'day_completion') {
      u.openSummary()
      return
    }
    if (u.kind === 'review') {
      navigate('/review')
      void markNotificationRead(u.notificationId, scope)
        .then(() => refreshNotifications(qc))
        .catch(() => undefined)
      return
    }
    const started = await startCoachNudgeAction(u.nudgeId)
    if (scope.signal.aborted) return
    refreshNotifications(qc)
    const target = safeInternalRoute(started?.nudge.route) ?? safeInternalRoute(u.route)
    if (started && target) navigate(routeWithCoachAttempt(target, started.attempt, u.nudgeId))
    else if (target) navigate(target)
    else if (!started) toast.error('暂时无法开始这条建议，请稍后再试')
  }
  const feedback = async (u: Extract<Utterance, { kind: 'coach' }>, outcome: 'later' | 'too_disruptive') => {
    hush()
    await recordCoachNudgeFeedback(u.nudgeId, { outcome })
    refreshNotifications(qc)
  }

  const onBusy = useCallback((v: boolean) => setBusy(v), [])
  if (hidden) return null

  const rightObstructed = !box.narrow && position.side === 'right' && (rightRailCount > 0 || asideOpen)
  const peekingSide: 'left' | 'right' | undefined =
    !open && !prompt && !box.narrow && !live && (position.x === undefined || rightObstructed)
      ? position.side
      : undefined
  const effectiveLeft = peekingSide === 'right'
    ? vp.w - box.size
    : peekingSide === 'left'
      ? 0
      : box.left
  const left = live?.left ?? effectiveLeft
  const top = live?.top ?? box.top
  const lower = top + box.size / 2 > vp.h / 2
  const sideGap = box.narrow ? 10 : 14
  const beside: CSSProperties = position.side === 'right'
    ? { right: vp.w - left + sideGap }
    : { left: left + box.size + sideGap }
  // Always keep the speech bubble beside the companion (on its left when docked right) so it never covers the figure.
  const availableBeside = position.side === 'right'
    ? left - box.margin - sideGap
    : vp.w - (left + box.size + sideGap) - box.margin
  const placeBeside = availableBeside >= 180
  const bubbleStyle: CSSProperties = placeBeside
    ? {
      ...beside,
      maxWidth: Math.min(336, availableBeside),
      width: box.narrow ? availableBeside : undefined,
      ...(lower ? { bottom: Math.max(box.margin, vp.h - top - box.size) } : { top: Math.max(box.margin, top) }),
    }
    : {
      left: box.margin,
      right: box.margin,
      width: 'auto',
      ...(lower ? { bottom: vp.h - top + 10 } : { top: top + box.size + 10 }),
    }
  const panelHeight = Math.min(544, vp.h - 32)
  const panelWidth = Math.min(384, vp.w - 32)
  const panelStyle: CSSProperties = {
    left: Math.min(
      Math.max(16, position.side === 'right' ? left - sideGap - panelWidth : left + box.size + sideGap),
      Math.max(16, vp.w - panelWidth - 16),
    ),
    top: Math.min(Math.max(16, lower ? top + box.size - panelHeight : top), Math.max(16, vp.h - panelHeight - 16)),
  }
  const state = busy ? 'thinking' : prompt ? 'speaking' : 'idle'
  const displayName = orbName?.trim() || '教练'
  const showCustomAvatar = Boolean(orbAvatarUrl && !avatarFailed)
  const label = prompt
    ? `${displayName}有话对你说`
    : open
      ? `收起和${displayName}的聊天`
      : `和${displayName}聊天`

  return (
    <>
      {enabled && !(open && box.narrow) && (
        <button
          type="button"
          className={s.orb}
          data-coach-orb-trigger="true"
          data-orb-style={orbStyle}
          data-custom-avatar={showCustomAvatar || undefined}
          data-side={position.side}
          data-peeking={peekingSide}
          style={{ left, top }}
          data-state={state}
          data-focus-protected={focusProtected || undefined}
          data-dragging={drag.current?.moved || undefined}
          aria-label={count ? `${label}（${count} 条未读通知）` : label}
          aria-expanded={open}
          title={orbName ? displayName : undefined}
          onPointerDown={e => {
            if (e.button !== 0) return
            e.currentTarget.setPointerCapture(e.pointerId)
            drag.current = { x: e.clientX, y: e.clientY, left, top, moved: false }
          }}
          onPointerMove={e => {
            const d = drag.current
            if (!d) return
            const dx = e.clientX - d.x
            const dy = e.clientY - d.y
            if (!d.moved && Math.hypot(dx, dy) < DRAG_THRESHOLD) return
            d.moved = true
            const next = {
              left: Math.min(Math.max(0, d.left + dx), vp.w - box.size),
              top: Math.min(Math.max(box.margin, d.top + dy), box.maxTop),
            }
            liveRef.current = next
            setLive(next)
          }}
          onPointerUp={() => {
            const d = drag.current
            const pos = liveRef.current
            drag.current = null
            liveRef.current = null
            if (!d?.moved || !pos) {
              setLive(null)
              return
            }
            suppressClick.current = true
            setPosition(snapPosition(pos.left, pos.top, vp))
            setLive(null)
          }}
          onPointerCancel={() => {
            drag.current = null
            liveRef.current = null
            setLive(null)
          }}
          onClick={() => {
            if (suppressClick.current) { suppressClick.current = false; return }
            if (!open) {
              setMode(inCoach ? 'side' : 'quick')
              setOpen(true)
            } else {
              setOpen(false)
            }
          }}
        >
          <CompanionArtwork
            style={orbStyle}
            state={state}
            avatarUrl={orbAvatarUrl}
            avatarFailed={avatarFailed}
            onAvatarError={() => setAvatarFailed(true)}
            displayName={displayName}
            size="main"
          />
          {orbName && <span className={s.nameTag} aria-hidden>{displayName}</span>}
          {count > 0 && <span className={s.dot} aria-hidden />}
        </button>
      )}

      {prompt && (
        <aside
          className={s.bubble}
          data-side={placeBeside ? position.side : 'vertical'}
          data-anchor={lower ? 'bottom' : 'top'}
          style={bubbleStyle}
          role="status"
          aria-live="polite"
          onPointerEnter={() => setHolding(true)}
          onPointerLeave={() => setHolding(false)}
          onFocus={() => setHolding(true)}
          onBlur={() => setHolding(false)}
        >
          <div className={s.bubbleHeader}>
            <span className={s.bubbleFrom}>{displayName}</span>
            {prompt.kind === 'insight' && prompt.patternLabel && (
              <span className={s.bubblePattern}>{prompt.patternLabel}</span>
            )}
          </div>
          <h3>{prompt.title}</h3>
          {prompt.body && <p>{prompt.body}</p>}
          {prompt.kind === 'insight' && prompt.quickReplies && prompt.quickReplies.length > 0 && (
            <div className={s.bubbleQuickReplies}>
              {prompt.quickReplies.slice(0, 2).map(reply => (
                <button
                  key={reply}
                  type="button"
                  className={s.bubbleQuickBtn}
                  onClick={() => void respondInsight(prompt, 'discuss', reply)}
                >
                  {reply}
                </button>
              ))}
            </div>
          )}
          <span className={s.bubbleClose}>
            <IconButton label="收起" size="sm" onClick={hush}>
              <X />
            </IconButton>
          </span>
          <div className={s.bubbleActions}>
            {prompt.kind === 'insight' ? (
              <>
                <Button size="sm" variant="primary" onClick={() => void respondInsight(prompt, 'discuss')}>
                  {prompt.actionLabel || '聊聊这个'}
                </Button>
                <Button size="sm" variant="ghost" onClick={() => void respondInsight(prompt, 'dismiss')}>
                  暂不聊
                </Button>
              </>
            ) : (
              <>
                <Button size="sm" variant="primary" onClick={() => void start(prompt)}>
                  {prompt.actionLabel || (prompt.kind === 'review' ? '去复习' : '开始')}
                </Button>
                {prompt.kind === 'coach' && <>
                  <Button size="sm" variant="soft" onClick={() => askAbout(prompt.title)}>问问{displayName}</Button>
                  <span className={s.spacer} />
                  <Menu
                    side="top"
                    align="end"
                    trigger={
                      <IconButton label="更多反馈" size="sm" noTooltip>
                        <MoreHorizontal />
                      </IconButton>
                    }
                    items={[
                      { key: 'later', label: '稍后', onSelect: () => void feedback(prompt, 'later') },
                      { key: 'too_disruptive', label: '太打扰', onSelect: () => void feedback(prompt, 'too_disruptive') },
                    ]}
                  />
                </>}
              </>
            )}
          </div>
        </aside>
      )}

      {open && (
        <Suspense fallback={null}>
          {mode === 'side' || inCoach ? (
            <CoachSidePanel
              conversationId={routeConversationId}
              style={panelStyle}
              showQuickSwitch={!inCoach}
              onSwitchToQuick={() => setMode('quick')}
              onClose={() => setOpen(false)}
            />
          ) : (
            <QuickChat
              userId={userId}
              style={panelStyle}
              onBusy={onBusy}
              onSwitchToSide={() => setMode('side')}
              onClose={() => setOpen(false)}
            />
          )}
        </Suspense>
      )}
    </>
  )
}
