import { create } from 'zustand'
import { useEffect, useLayoutEffect, type ReactNode } from 'react'

/*
 * Shell UI state: sidebar collapse, the right-hand context panel (evidence /
 * page-specific aside), immersive mode, command palette, and dialogs that any
 * screen may open (settings, onboarding, sync conflicts).
 */

const SIDEBAR_KEY = 'mx_sidebar_collapsed'
const IMMERSIVE_KEY = 'mx_immersive'
const COACH_CHAT_OPEN_KEY = 'mx_sidebar_coach_open'
const SHOW_ALL_NAV_KEY = 'mx_sidebar_show_all_nav'

export type SettingsSection = 'appearance' | 'ai' | 'coach' | 'prompts' | 'skills' | 'motivation' | 'connections' | 'system' | 'account' | 'admin'

export interface AISettingsFocusTarget {
  providerName?: string | null
  model?: string | null
  scenario?: string | null
  title?: string | null
  nonce: number
}

export type OnboardingMode = 'tour' | 'quickstart'

interface ShellState {
  sidebarCollapsed: boolean
  mobileNavOpen: boolean
  asideOpen: boolean
  immersive: boolean
  commandOpen: boolean
  settingsOpen: boolean
  settingsSection: SettingsSection
  settingsArg: string | null
  settingsFocus: AISettingsFocusTarget | null
  onboardingOpen: boolean
  onboardingMode: OnboardingMode
  conflictsOpen: boolean
  coachChatOpen: boolean
  /** True once the user explicitly toggles/persists coachChatOpen instead of following route default. */
  coachChatPinned: boolean
  /** Phase 4 T4.2: default false (4 core entries + "更多工具"); true expands all sidebar menus. */
  showAllNav: boolean
  /** Count of active right-edge rails/sidebars occupying the viewport's right edge. */
  rightRailCount: number
  /** Shared by the desktop rail and the narrow-screen top bar. */
  splitNotesOpen: boolean
  toggleSidebar: () => void
  setSidebarCollapsed: (v: boolean) => void
  setMobileNav: (v: boolean) => void
  setAsideOpen: (v: boolean) => void
  toggleAside: () => void
  setImmersive: (v: boolean) => void
  setCommandOpen: (v: boolean) => void
  openSettings: (section?: SettingsSection, arg?: string | null) => void
  openAISettings: (target?: Omit<AISettingsFocusTarget, 'nonce'>) => void
  clearSettingsFocus: () => void
  closeSettings: () => void
  setOnboardingOpen: (v: boolean) => void
  openOnboardingTour: () => void
  openOnboardingQuickstart: () => void
  setConflictsOpen: (v: boolean) => void
  toggleCoachChatOpen: () => void
  setCoachChatOpen: (v: boolean) => void
  setShowAllNav: (v: boolean) => void
  toggleShowAllNav: () => void
  setSplitNotesOpen: (v: boolean) => void
  registerRightRail: () => () => void
}

const hasStoredKey = (key: string) => {
  try {
    return localStorage.getItem(key) !== null
  } catch {
    return false
  }
}
const readBool = (key: string, fallback = false) => {
  try {
    const raw = localStorage.getItem(key)
    if (raw === null) return fallback
    return raw === 'true'
  } catch {
    return fallback
  }
}
const writeBool = (key: string, v: boolean) => {
  try {
    localStorage.setItem(key, String(v))
  } catch {
    /* storage may be unavailable */
  }
}

export const useShell = create<ShellState>(set => ({
  sidebarCollapsed: readBool(SIDEBAR_KEY),
  mobileNavOpen: false,
  asideOpen: false,
  immersive: readBool(IMMERSIVE_KEY),
  commandOpen: false,
  settingsOpen: false,
  settingsSection: 'appearance',
  settingsArg: null,
  settingsFocus: null,
  onboardingOpen: false,
  onboardingMode: 'tour',
  conflictsOpen: false,
  coachChatOpen: readBool(COACH_CHAT_OPEN_KEY, false),
  coachChatPinned: hasStoredKey(COACH_CHAT_OPEN_KEY),
  showAllNav: readBool(SHOW_ALL_NAV_KEY, false),
  rightRailCount: 0,
  splitNotesOpen: false,
  toggleSidebar: () =>
    set(s => {
      writeBool(SIDEBAR_KEY, !s.sidebarCollapsed)
      return { sidebarCollapsed: !s.sidebarCollapsed }
    }),
  setSidebarCollapsed: v => {
    writeBool(SIDEBAR_KEY, v)
    set({ sidebarCollapsed: v })
  },
  setMobileNav: v => set({ mobileNavOpen: v }),
  setAsideOpen: v => set({ asideOpen: v }),
  toggleAside: () => set(s => ({ asideOpen: !s.asideOpen })),
  setImmersive: v => {
    writeBool(IMMERSIVE_KEY, v)
    set({ immersive: v })
  },
  setCommandOpen: v => set({ commandOpen: v }),
  // An explicit settings action wins over an automatic guide, even before its lazy dialog mounts.
  openSettings: (section, arg = null) => set({ settingsOpen: true, onboardingOpen: false, settingsSection: section ?? 'appearance', settingsArg: arg, settingsFocus: null }),
  openAISettings: target => set({
    settingsOpen: true,
    onboardingOpen: false,
    settingsSection: 'ai',
    settingsArg: null,
    settingsFocus: target ? { ...target, nonce: Date.now() } : null,
  }),
  clearSettingsFocus: () => set({ settingsFocus: null }),
  closeSettings: () => set({ settingsOpen: false, settingsFocus: null }),
  setOnboardingOpen: v => set(s => ({ onboardingOpen: v, onboardingMode: v ? s.onboardingMode : 'tour' })),
  openOnboardingTour: () => set({ onboardingOpen: true, onboardingMode: 'tour', settingsOpen: false, mobileNavOpen: false }),
  openOnboardingQuickstart: () => set({ onboardingOpen: true, onboardingMode: 'quickstart', settingsOpen: false, mobileNavOpen: false }),
  setConflictsOpen: v => set({ conflictsOpen: v }),
  toggleCoachChatOpen: () =>
    set(s => {
      writeBool(COACH_CHAT_OPEN_KEY, !s.coachChatOpen)
      return { coachChatOpen: !s.coachChatOpen, coachChatPinned: true }
    }),
  setCoachChatOpen: v => {
    writeBool(COACH_CHAT_OPEN_KEY, v)
    set({ coachChatOpen: v, coachChatPinned: true })
  },
  setShowAllNav: v => {
    writeBool(SHOW_ALL_NAV_KEY, v)
    set({ showAllNav: v })
  },
  toggleShowAllNav: () =>
    set(s => {
      writeBool(SHOW_ALL_NAV_KEY, !s.showAllNav)
      return { showAllNav: !s.showAllNav }
    }),
  setSplitNotesOpen: v => set({ splitNotesOpen: v }),
  registerRightRail: () => {
    set(s => ({ rightRailCount: s.rightRailCount + 1 }))
    let released = false
    return () => {
      if (released) return
      released = true
      set(s => ({ rightRailCount: Math.max(0, s.rightRailCount - 1) }))
    }
  },
}))

/** Declare that the current view renders a right-edge rail/panel so floating controls tuck aside. */
export function useRightRailObstruction(active: boolean) {
  useEffect(() => {
    if (!active) return
    return useShell.getState().registerRightRail()
  }, [active])
}

/* ---------------------------------------------------------------------------
   Page chrome slots: a page declares its title, top-bar actions and aside
   panel; the shell renders them. Stored outside React tree state so updating
   the chrome re-renders only the top bar / aside, never the page itself.
--------------------------------------------------------------------------- */

export interface RailAction {
  id: string
  label: string
  icon: ReactNode
  active: boolean
  onToggle: () => void
}

export interface PageChrome {
  title?: ReactNode
  /** Actions visually owned by the page title/secondary navigation. */
  titleActions?: ReactNode
  /** Global page actions rendered at the far right of the shell top bar. */
  actions?: ReactNode
  /** Page-contextual tool icon pinned to the top cluster of the desktop right utility rail. */
  railAction?: RailAction
  railPanel?: {
    id: string
    label: string
    icon: ReactNode
    badge?: number
    render: (close: () => void) => ReactNode
  }
  aside?: ReactNode
  asideLabel?: string
  /** Page manages its own scrolling (chat, editors). */
  bare?: boolean
}

export const useChrome = create<PageChrome>(() => ({}))

/** Close transient dialogs/drawers and clear session-specific shell chrome on account switch or sign-out. */
export function resetShellSession(): void {
  useShell.setState({
    mobileNavOpen: false,
    asideOpen: false,
    commandOpen: false,
    settingsOpen: false,
    settingsSection: 'appearance',
    settingsArg: null,
    settingsFocus: null,
    onboardingOpen: false,
    onboardingMode: 'tour',
    conflictsOpen: false,
    splitNotesOpen: false,
  })
  useChrome.setState({}, true)
}

function sameRailAction(a?: RailAction, b?: RailAction): boolean {
  if (a === b) return true
  if (!a || !b) return false
  return (
    a.id === b.id
    && a.label === b.label
    && a.active === b.active
    && Object.is(a.icon, b.icon)
    && Object.is(a.onToggle, b.onToggle)
  )
}

function sameChrome(a: PageChrome, b: PageChrome): boolean {
  return (
    Object.is(a.title, b.title)
    && Object.is(a.titleActions, b.titleActions)
    && Object.is(a.actions, b.actions)
    && sameRailAction(a.railAction, b.railAction)
    && Object.is(a.railPanel, b.railPanel)
    && Object.is(a.aside, b.aside)
    && Object.is(a.asideLabel, b.asideLabel)
    && Object.is(a.bare, b.bare)
  )
}

/** Register page chrome for the lifetime of the calling page. */
export function usePageChrome(chrome: PageChrome) {
  useLayoutEffect(() => {
    if (!sameChrome(useChrome.getState(), chrome)) {
      useChrome.setState(chrome, true)
    }
  })
  useLayoutEffect(() => () => useChrome.setState({}, true), [])
}
