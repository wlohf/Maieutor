import { useCallback, useEffect, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useAuthStore } from '../../stores/authStore'
import {
  evaluateCoach,
  getCoachPreferences,
  isSilentPrepNudge,
  markCoachNudgeShown,
  startCoachNudgeAction,
  type CoachChannel,
  type CoachNudge,
} from '../../services/coachApi'
import {
  isDesktopCoachNotificationAvailable,
  onCoachNotificationRoute,
  showDesktopCoachNotification,
} from '../../services/desktopCoach'
import { dismissOnboarding, getOnboardingStatus, checkSystemUpdate } from '../../services/systemApi'
import {
  checkForDesktopUpdate,
  getDesktopUpdateState,
  isDesktopUpdaterAvailable,
} from '../../services/desktopUpdater'
import { qk, queryClient } from '../queryClient'
import { routeWithCoachAttempt, safeInternalRoute } from '../coachRoutes'
import { refreshNotifications } from '../../features/notifications/NotificationBell'
import { useCompanion, type Utterance } from '../../features/companion/companionStore'
import { captureApiSession } from '../../services/sessionScope'
import { markNotificationRead } from '../../services/notificationApi'
import {
  SYS_UPDATE_AUTO_CHECK_KEY,
  SYS_UPDATE_INTERVAL_MIN_KEY,
  SYS_UPDATE_NOTIFIED_VERSION_KEY,
  isAutoUpdateCheckEnabled,
  isBrowserNotificationsEnabled,
  readSystemPref,
  readUpdateIntervalMinutes,
  scopedSystemPrefKey,
  writeSystemPref,
} from '../../services/systemPreferences'
import { useShell } from './shellStore'

/*
 * App-wide behaviours that used to live inside the chat layout. They now run
 * once in the shell, whatever page the learner is on.
 */

const LEGACY_ONBOARDING_DISMISSED_PREFIX = 'mnemox_onboarding_dismissed_'
const QUIET_FIRST_DAYS = 7

/** Account creation times come back as UTC, sometimes without a zone ("2026-10-07 01:25:30"). */
export function accountAgeDays(createdAt: string | null | undefined, now = Date.now()): number | null {
  if (!createdAt) return null
  const iso = /[zZ]$|[+-]\d\d:?\d\d$/.test(createdAt) ? createdAt : `${createdAt.trim().replace(' ', 'T')}Z`
  const created = Date.parse(iso)
  return Number.isFinite(created) ? (now - created) / 86_400_000 : null
}

/** Only an important notification may interrupt, and a new account gets a quiet first week. */
export function shouldInterrupt(priority: string | undefined, createdAt: string | null | undefined, now = Date.now()): boolean {
  if (priority !== 'high') return false
  const age = accountAgeDays(createdAt, now)
  return age === null || age >= QUIET_FIRST_DAYS
}

/* ---------------------------------------------------------------------------
   Coach nudges
--------------------------------------------------------------------------- */
export function useCoachNudges(ready: boolean) {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const accountCreatedAt = useAuthStore(st => st.user?.created_at)
  const userId = useAuthStore(st => st.user?.id)
  const shown = useRef(new Set<string>())
  const prefs = useQuery({ queryKey: qk.coachPreferences, queryFn: getCoachPreferences, enabled: ready, staleTime: 5 * 60_000 })

  // Settings dialog writes this key after saving preferences.
  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key === 'coach_preferences_updated') void qc.invalidateQueries({ queryKey: qk.coachPreferences })
    }
    window.addEventListener('storage', onStorage)
    return () => window.removeEventListener('storage', onStorage)
  }, [qc])

  const present = useCallback((nudge: CoachNudge | null) => {
    if (!userId || !nudge || isSilentPrepNudge(nudge) || shown.current.has(nudge.id)) return
    shown.current.add(nudge.id)
    // Persisted notifications remain in the bell, including the quiet first week.
    refreshNotifications(qc)
    if (!shouldInterrupt(nudge.priority, accountCreatedAt)) return
    const route = safeInternalRoute(nudge.route || nudge.suggested_action?.route)
    const utterance: Utterance = {
      kind: 'coach', nudgeId: nudge.id, title: nudge.title, body: nudge.body,
      route, actionLabel: nudge.suggested_action?.label || null,
    }
    const session = captureApiSession()
    const inApp = () => {
      if (!session.signal.aborted) useCompanion.getState().say(utterance, userId)
    }
    if (document.visibilityState === 'hidden' && nudge.channel === 'desktop_notification'
       && prefs.data?.desktop_notifications_enabled && isDesktopCoachNotificationAvailable()) {
      if (useCompanion.getState().said.includes(nudge.id)) return
      void showDesktopCoachNotification({ id: nudge.id, title: nudge.title, body: nudge.body, route })
        .then(ok => {
          if (session.signal.aborted) return
          if (ok) void markCoachNudgeShown(nudge.id)
          else inApp()
        })
        .catch(inApp)
      return
    }
    inApp()
  }, [accountCreatedAt, prefs.data?.desktop_notifications_enabled, qc, userId])

  const evaluate = useCallback(async (
    eventType: string,
    payload: Record<string, unknown>,
    options: { source?: string; dedupeKey?: string; channel?: CoachChannel } = {},
  ) => {
    const session = captureApiSession()
    const result = await evaluateCoach({
      event: {
        event_type: eventType,
        source: options.source || 'frontend',
        channel: options.channel,
        payload,
        severity: 'info',
        dedupe_key: options.dedupeKey,
      },
      include_recent_notes: false,
      include_memories: true,
    })
    if (!session.signal.aborted) present(result?.nudge ?? null)
  }, [present])

  // Desktop notification click → start the attempt and route there.
  useEffect(() => {
    const unsubscribe = onCoachNotificationRoute(payload => {
      const route = safeInternalRoute(payload?.route)
      if (!route) return
      const id = String(payload?.id || '')
      const reviewId = /^review:(\d+)$/.exec(id)
      if (reviewId) {
        navigate('/review')
        void markNotificationRead(Number(reviewId[1]))
          .then(() => refreshNotifications(qc))
          .catch(() => undefined)
        return
      }
      void startCoachNudgeAction(id).then(started => {
        if (!started) navigate(route)
        else navigate(routeWithCoachAttempt(safeInternalRoute(started.nudge.route) || route, started.attempt, started.nudge.id))
      })
    })
    return () => unsubscribe?.()
  }, [navigate, qc])

  // Routine wakeups belong to AgentRuntimeWorker; browser focus never adds an extra cycle.
  return { evaluate, present }
}

/* ---------------------------------------------------------------------------
   First-run onboarding (server-persisted "seen" flag)
--------------------------------------------------------------------------- */
export function useOnboardingAutoShow(ready: boolean) {
  const userId = useAuthStore(st => st.user?.id)
  const setOpen = useShell(st => st.setOnboardingOpen)
  const status = useQuery({ queryKey: qk.onboarding, queryFn: getOnboardingStatus, enabled: ready && !!userId, staleTime: 60_000 })
  const handled = useRef(false)
  useEffect(() => {
    const st = status.data
    if (!st || !userId || handled.current) return
    handled.current = true
    if (st.auto_show_seen) return
    const legacyDismissed = localStorage.getItem(`${LEGACY_ONBOARDING_DISMISSED_PREFIX}${userId}`) === 'true'
    void dismissOnboarding().catch(() => undefined)
    // Status arrives asynchronously. Respect an interaction the learner has
    // already started instead of stacking a second modal and trapping focus.
    // The guide remains available from the account menu after this auto-show.
    const shell = useShell.getState()
    const busy = shell.settingsOpen || shell.commandOpen || shell.conflictsOpen
      || shell.onboardingOpen || shell.mobileNavOpen
      || document.querySelector('[role="dialog"], [role="alertdialog"], [role="menu"]') !== null
    if (!legacyDismissed && st.stage !== 'loop_ready' && !busy) setOpen(true)
  }, [setOpen, status.data, userId])
}

/* ---------------------------------------------------------------------------
   Update check (web + desktop share the backend manifest)
--------------------------------------------------------------------------- */
const UPDATE_LAST_RESULT_KEY = 'sys_update_last'
export const APP_UPDATE_INFO_EVENT = 'maieutor:update-info'

export function useUpdateCheck(authenticated: boolean, userId?: number | null) {
  // Runs in App, above the query provider, so it uses the app's client directly.
  const qc = queryClient
  useEffect(() => {
    if (!authenticated) return
    let destroyed = false
    let timer = 0
    const enabled = () => isAutoUpdateCheckEnabled(userId)
    const intervalMs = () => readUpdateIntervalMinutes(userId) * 60_000
    const run = async () => {
      const desktopTask = isDesktopUpdaterAvailable()
        ? getDesktopUpdateState()
            .then(state => {
              if (state.phase === 'available' || state.phase === 'downloading' || state.phase === 'downloaded') {
                return state
              }
              return checkForDesktopUpdate()
            })
            .catch(() => null)
        : Promise.resolve(null)
      const [result] = await Promise.all([
        checkSystemUpdate({ quiet: true }).catch(() => null),
        desktopTask,
      ])
      if (destroyed || !result) return
      const payload = JSON.stringify(result)
      localStorage.setItem(UPDATE_LAST_RESULT_KEY, payload)
      window.dispatchEvent(new StorageEvent('storage', { key: UPDATE_LAST_RESULT_KEY, newValue: payload }))
      window.dispatchEvent(new CustomEvent(APP_UPDATE_INFO_EVENT, { detail: result }))
      if (!result.has_update || !result.latest_version) return
      if (readSystemPref(SYS_UPDATE_NOTIFIED_VERSION_KEY, userId) === result.latest_version) return
      writeSystemPref(SYS_UPDATE_NOTIFIED_VERSION_KEY, result.latest_version, userId)
      // The server put the release in the bell; only the system notification the user granted still fires.
      refreshNotifications(qc)
      if (isBrowserNotificationsEnabled(userId) && 'Notification' in window && Notification.permission === 'granted') {
        const n = new Notification('启问发现新版本', { body: `v${result.latest_version} 已发布，可在系统设置中更新。` })
        n.onclick = () => window.focus()
      }
    }
    const schedule = () => {
      if (destroyed || !enabled()) return
      timer = window.setTimeout(async () => {
        await run()
        schedule()
      }, intervalMs())
    }
    if (enabled()) {
      void run()
      schedule()
    }
    const autoCheckKey = scopedSystemPrefKey(SYS_UPDATE_AUTO_CHECK_KEY, userId)
    const intervalKey = scopedSystemPrefKey(SYS_UPDATE_INTERVAL_MIN_KEY, userId)
    const onStorage = (e: StorageEvent) => {
      if (
        e.key !== autoCheckKey
        && e.key !== intervalKey
        && e.key !== SYS_UPDATE_AUTO_CHECK_KEY
        && e.key !== SYS_UPDATE_INTERVAL_MIN_KEY
      ) return
      window.clearTimeout(timer)
      if (enabled()) {
        void run()
        schedule()
      }
    }
    window.addEventListener('storage', onStorage)
    return () => {
      destroyed = true
      window.clearTimeout(timer)
      window.removeEventListener('storage', onStorage)
    }
  }, [authenticated, userId, qc])
}
