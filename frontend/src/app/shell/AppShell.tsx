import { Suspense, lazy, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import * as RDialog from '@radix-ui/react-dialog'
import { useQuery } from '@tanstack/react-query'
import { Outlet, useLocation, useNavigate } from 'react-router-dom'
import { ChevronRight, CloudOff, Maximize2, Menu, Minimize2, NotebookPen, PanelLeft, PanelRight } from 'lucide-react'
import { IconButton, Popover, Skeleton } from '../../ui'
import { useAuthStore } from '../../stores/authStore'
import { useThemeStore } from '../../stores/themeStore'
import { useSyncStatus } from '../../sync/useSyncStatus'
import { findActiveEntry, findActiveTab, type BadgeKey } from '../nav'
import { qk } from '../queryClient'
import { getDueReviewCount } from '../../services/reviewApi'
import { listAgentMemoryCandidates } from '../../services/agentApi'
import { useBackendReady } from '../useBackendReady'
import { ErrorBoundary, clearChunkReloadGuard } from '../ErrorBoundary'
import { useChrome, useShell } from './shellStore'
import { Sidebar } from './Sidebar'
import { RightUtilityRail } from './RightUtilityRail'
import { SplitNotesWorkspace } from './SplitNotesWorkspace'
import { CommandPalette } from './CommandPalette'
import { modKey } from './shortcutKey'
import { BackendWaiting } from './BackendWaiting'
import { useCoachNudges, useOnboardingAutoShow } from './globalBehaviours'
import { NotificationBell } from '../../features/notifications/NotificationBell'
import { CoachOrb } from '../../features/companion/CoachOrb'
import { DayCompletionFeedback } from '../../features/today/DayCompletionFeedback'
import s from './shell.module.css'

const SettingsDialog = lazy(() => import('../../features/settings/SettingsDialog').then(m => ({ default: m.SettingsDialog })))
const GuidedTour = lazy(() => import('../../features/onboarding/GuidedTour').then(m => ({ default: m.GuidedTour })))
const OnboardingDialog = lazy(() => import('../../features/onboarding/OnboardingDialog').then(m => ({ default: m.OnboardingDialog })))
const ConflictDialog = lazy(() => import('../../features/sync/ConflictDialog').then(m => ({ default: m.ConflictDialog })))

function isEditableTarget(t: EventTarget | null) {
  const el = t as HTMLElement | null
  return !!el && (el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName))
}

function useShellShortcuts() {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const st = useShell.getState()
      const mod = e.metaKey || e.ctrlKey
      if (mod && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        st.setCommandOpen(!st.commandOpen)
      } else if (mod && e.key === '\\') {
        e.preventDefault()
        st.toggleSidebar()
      } else if (mod && e.key === '.') {
        e.preventDefault()
        st.toggleAside()
      } else if (mod && e.key === ',') {
        e.preventDefault()
        st.openSettings('appearance')
      } else if (e.key === 'Escape' && !e.defaultPrevented) {
        // Layers (dialogs, menus) handle Escape first and prevent default.
         if (st.mobileNavOpen) return // Radix owns the navigation layer and nested menus.
         else if (st.asideOpen && window.innerWidth <= 1180) st.setAsideOpen(false)
        else if (st.immersive && !isEditableTarget(e.target)) st.setImmersive(false)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])
}

/** On a hub page (复习 / 资料 / 计划 / 洞察) the top bar shows its tabs; elsewhere the page title. */
function Breadcrumbs({ title, ready }: { title?: ReactNode; ready: boolean }) {
  const { pathname } = useLocation()
  const navigate = useNavigate()
  const entry = findActiveEntry(pathname)
  const tab = findActiveTab(pathname, entry)
  const needsReview = Boolean(ready && entry?.tabs?.some(t => t.badgeKey === 'reviewDue'))
  const needsMemory = Boolean(ready && entry?.tabs?.some(t => t.badgeKey === 'memoryPending'))
  const reviewQuery = useQuery({
    queryKey: qk.reviewDue,
    queryFn: getDueReviewCount,
    enabled: needsReview,
    staleTime: 60_000,
  })
  const memoryQuery = useQuery({
    queryKey: qk.memoryCandidates,
    queryFn: listAgentMemoryCandidates,
    enabled: needsMemory,
    staleTime: 60_000,
  })
  const badgeCount = (key?: BadgeKey): number => {
    if (key === 'reviewDue') return reviewQuery.data ?? 0
    if (key === 'memoryPending') {
      return (memoryQuery.data ?? []).filter(c => (c.review_status ?? c.status) === 'staged').length
    }
    return 0
  }
  if (entry?.tabs && tab) {
    return (
      <nav className={s.hubTabs} aria-label={entry.label}>
        <span className={s.hubLabel}>{entry.label}</span>
        <ChevronRight aria-hidden className={s.hubChevron} />
        {entry.tabs.map(t => {
          const count = badgeCount(t.badgeKey)
          return (
            <button
              key={t.path}
              type="button"
              className={s.hubTab}
              aria-current={t === tab ? 'page' : undefined}
              onClick={() => navigate(t.path)}
            >
              <span>{t.label}</span>
              {count > 0 && (
                <span
                  className={s.hubTabBadge}
                  aria-label={`${count} 项待处理`}
                  title={`${count} 项待处理`}
                >
                  {count > 99 ? '99+' : count}
                </span>
              )}
            </button>
          )
        })}
      </nav>
    )
  }
  return (
    <nav className={s.crumbs} aria-label="位置">
      <strong>{title ?? entry?.label ?? '启问'}</strong>
    </nav>
  )
}

const OFFLINE_FIRST_ROUTES = ['/notes', '/goals', '/anki', '/pomodoro', '/plans'] as const

/** Routes backed by local Dexie / localStorage stores that can open before /health is reachable. */
export function isOfflineFirstRoute(pathname: string): boolean {
  return OFFLINE_FIRST_ROUTES.some(route => pathname === route || pathname.startsWith(`${route}/`))
}

function OfflinePill({ showOffline }: { showOffline: boolean }) {
  const { online } = useSyncStatus()
  if (online && !showOffline) return null
  return (
    <span className={s.offlinePill} role="status">
      <CloudOff aria-hidden />
      离线模式
    </span>
  )
}

function ChromeTopbar({ ready, showOffline, showRail }: { ready: boolean; showOffline: boolean; showRail: boolean }) {
  const [openPanel, setOpenPanel] = useState<string | null>(null)
  const chrome = useChrome()
  const { sidebarCollapsed, setSidebarCollapsed, setMobileNav, asideOpen, toggleAside, immersive, setImmersive, splitNotesOpen, setSplitNotesOpen } = useShell()
  return (
    <div className={s.topbar}>
      <span className={s.mobileOnly}>
         <RDialog.Trigger asChild>
           <IconButton label="打开导航" onClick={() => setMobileNav(true)}>
             <Menu />
           </IconButton>
         </RDialog.Trigger>
      </span>
      {sidebarCollapsed && !immersive && (
        <span className={s.desktopOnly}>
            <IconButton
              label="展开侧栏"
              kbd={[modKey, '\\']}
              data-sidebar-expand-btn="true"
              onClick={() => {
                document.documentElement.dataset.mxSidebarExpandFocus = '1'
                setSidebarCollapsed(false)
              }}
            >
            <PanelLeft />
          </IconButton>
        </span>
      )}
      <Breadcrumbs title={chrome.title} ready={ready} />
      {chrome.titleActions && <div className={s.titleActions}>{chrome.titleActions}</div>}
      <div className={s.topbarEnd}>
        <OfflinePill showOffline={showOffline} />
        <NotificationBell ready={ready} />
        {chrome.actions && <div className={s.topbarSlot}>{chrome.actions}</div>}
        <IconButton
          label={immersive ? '退出沉浸模式' : '进入沉浸模式'}
          aria-pressed={immersive}
          className={s.desktopOnly}
          onClick={() => setImmersive(!immersive)}
        >
          {immersive ? <Minimize2 /> : <Maximize2 />}
        </IconButton>
        {!showRail && (
          <IconButton label="分栏笔记" active={splitNotesOpen} aria-expanded={splitNotesOpen}
            onClick={() => setSplitNotesOpen(!splitNotesOpen)}>
            <NotebookPen />
          </IconButton>
        )}
        {!showRail && chrome.railPanel && (
          <Popover align="end" width="25rem" open={openPanel === chrome.railPanel.id}
            onOpenChange={open => setOpenPanel(open ? chrome.railPanel?.id ?? null : null)}
            trigger={<IconButton label={chrome.railPanel.label}>{chrome.railPanel.icon}</IconButton>}>
            {chrome.railPanel.render(() => setOpenPanel(null))}
          </Popover>
        )}
        {!showRail && chrome.railAction && (
          <IconButton
            label={chrome.railAction.label}
            active={chrome.railAction.active}
            aria-pressed={chrome.railAction.active}
            className={immersive ? undefined : s.mobileOnly}
            onClick={chrome.railAction.onToggle}
          >
            {chrome.railAction.icon}
          </IconButton>
        )}
        {!showRail && chrome.aside && (
          <>
            <span className={immersive ? s.vDivider : `${s.vDivider} ${s.mobileOnly}`} />
            <IconButton
              label={chrome.asideLabel ?? '上下文面板'}
              kbd={[modKey, '.']}
              active={asideOpen}
              className={immersive ? undefined : s.mobileOnly}
              onClick={toggleAside}
            >
              <PanelRight />
            </IconButton>
          </>
        )}
      </div>
    </div>
  )
}

/** Routes that are one screen (e.g. every conversation) share a key so they don't remount. */
function routeKey(pathname: string) {
  if (pathname === '/' || pathname.startsWith('/conversations/')) return 'coach'
  return pathname
}

function RouteFallback() {
  return (
    <div style={{ maxWidth: 1088, margin: '0 auto', padding: '28px 40px' }} aria-busy="true" aria-label="正在加载">
      <Skeleton width={120} height={12} />
      <Skeleton width={280} height={28} style={{ marginTop: 12 }} />
      <Skeleton height={180} radius={12} style={{ marginTop: 28 }} />
    </div>
  )
}

export function AppShell() {
  const { ready } = useBackendReady()
  const location = useLocation()
  const chrome = useChrome()
  const offlineSession = useAuthStore(st => st.offlineSession)
  const revalidateOfflineSession = useAuthStore(st => st.revalidateOfflineSession)
  const {
    sidebarCollapsed,
    asideOpen,
    setAsideOpen,
    mobileNavOpen,
    setMobileNav,
    immersive,
    settingsOpen,
    onboardingOpen,
    onboardingMode,
    conflictsOpen,
  } = useShell()
  const bgImage = useThemeStore(st => st.bgImage)
  const bgOpacity = useThemeStore(st => st.bgOpacity)
  const [mobile, setMobile] = useState(() => window.innerWidth <= 820)
  const [hasOpenedSettings, setHasOpenedSettings] = useState(settingsOpen)
  const [hasOpenedOnboarding, setHasOpenedOnboarding] = useState(onboardingOpen)
  const [hasOpenedConflicts, setHasOpenedConflicts] = useState(conflictsOpen)
  const shellRef = useRef<HTMLDivElement>(null)
  const navOpen = mobile && mobileNavOpen
  const allowOfflineRoute = isOfflineFirstRoute(location.pathname)
  const showOfflinePill = Boolean(offlineSession || (!ready && allowOfflineRoute))

  useEffect(() => {
    if (settingsOpen) setHasOpenedSettings(true)
  }, [settingsOpen])
  useEffect(() => {
    if (onboardingOpen) setHasOpenedOnboarding(true)
  }, [onboardingOpen])
  useEffect(() => {
    if (conflictsOpen) setHasOpenedConflicts(true)
  }, [conflictsOpen])

  useEffect(() => {
    if (ready && offlineSession) {
      void revalidateOfflineSession?.()
    }
  }, [ready, offlineSession, revalidateOfflineSession])

  useEffect(() => {
    const media = window.matchMedia('(max-width: 820px)')
    const update = () => {
      setMobile(media.matches)
      if (!media.matches) setMobileNav(false)
    }
    update()
    media.addEventListener('change', update)
    return () => media.removeEventListener('change', update)
  }, [setMobileNav])

  useLayoutEffect(() => {
    if (!navOpen) return
    // Never inert body/root: Radix menus and dialogs portal outside these regions.
    const regions = [...(shellRef.current?.querySelectorAll<HTMLElement>('[data-nav-background]') ?? [])]
    const previous = regions.map(el => el.inert)
    regions.forEach(el => { el.inert = true })
    return () => regions.forEach((el, index) => { el.inert = previous[index] })
  }, [navOpen])

  useShellShortcuts()
  useCoachNudges(ready)
  useEffect(() => {
    if (!ready) return
    const id = window.setTimeout(clearChunkReloadGuard, 15_000)
    return () => window.clearTimeout(id)
  }, [ready])
  useOnboardingAutoShow(ready)

  // Close transient layers on navigation.
  useEffect(() => {
    setMobileNav(false)
  }, [location.pathname, setMobileNav])

  // A page without an aside can't leave the panel open.
  useEffect(() => {
    if (!chrome.aside && asideOpen) setAsideOpen(false)
  }, [chrome.aside, asideOpen, setAsideOpen])

  const hasAside = Boolean(chrome.aside)
  const showRightRail = !mobile && !immersive
  return (
    <RDialog.Root open={navOpen} onOpenChange={setMobileNav}>
    <div
      ref={shellRef}
      className={s.shell}
      data-sidebar={!mobile && sidebarCollapsed ? 'collapsed' : undefined}
      data-evidence={hasAside && asideOpen ? 'open' : undefined}
      data-mobile-nav={mobileNavOpen ? 'open' : undefined}
      data-immersive={immersive || undefined}
    >
      {bgImage && (
        <div className={s.bgImage} aria-hidden style={{ backgroundImage: `url(${bgImage})`, opacity: bgOpacity }} />
      )}
      {(!mobile || navOpen) && <Sidebar ready={ready} inert={!mobile && immersive} mobile={mobile} />}

      <main className={s.main} id="mx-main" data-nav-background>
        <ChromeTopbar ready={ready} showOffline={showOfflinePill} showRail={showRightRail} />
        <SplitNotesWorkspace>
          <div className={s.scroll} data-bare={chrome.bare || undefined} id="mx-scroll">
            {ready || allowOfflineRoute ? (
              <ErrorBoundary key={routeKey(location.pathname)} scope="page">
                <Suspense fallback={<RouteFallback />}>
                  <div className={s.routeView} data-bare={chrome.bare || undefined}>
                    <Outlet />
                  </div>
                </Suspense>
              </ErrorBoundary>
            ) : (
              <BackendWaiting />
            )}
          </div>
        </SplitNotesWorkspace>
      </main>

      <div className={s.companionRegion} data-nav-background>
        <CoachOrb ready={ready} />
        {ready && <DayCompletionFeedback />}
      </div>

      <aside data-nav-background className={s.aside} aria-label={chrome.asideLabel ?? '上下文'} aria-hidden={!(hasAside && asideOpen)}>
        <div className={s.asideInner}>{chrome.aside}</div>
      </aside>

      {showRightRail && <RightUtilityRail ready={ready} />}

      <div
        className={s.scrim}
        onClick={() => {
          setMobileNav(false)
          setAsideOpen(false)
        }}
        aria-hidden
      />

      <CommandPalette />
      <Suspense fallback={null}>
        {(settingsOpen || hasOpenedSettings) && <SettingsDialog />}
        {(onboardingOpen || hasOpenedOnboarding) && (onboardingMode === 'tour' ? <GuidedTour /> : <OnboardingDialog />)}
        {(conflictsOpen || hasOpenedConflicts) && <ConflictDialog />}
      </Suspense>
    </div>
    </RDialog.Root>
  )
}
