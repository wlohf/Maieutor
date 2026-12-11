import type { DesktopUpdateSettings, DesktopUpdateState } from './desktopUpdater'

export interface SavedLogin {
  username: string
  password: string
  autoLogin: boolean
}

export interface PomodoroReminderPayload {
  taskName: string
  dueAt: number
  mode: 'focus' | 'break'
  silent?: boolean
}

export interface CoachNotificationPayload {
  id: string
  title: string
  body: string
  route?: string | null
}

export interface CoachNotificationRoutePayload {
  id: string
  route: string
}

export interface DesktopFileResult {
  ok: boolean
  path?: string
  error?: string
}

export interface MnemoxDesktopBridge {
  checkForUpdates?: () => Promise<DesktopUpdateState>
  getUpdateState?: () => Promise<DesktopUpdateState>
  getUpdateSettings?: () => Promise<DesktopUpdateSettings>
  setUpdateSettings?: (settings: DesktopUpdateSettings) => Promise<DesktopUpdateSettings>
  downloadUpdate?: () => Promise<DesktopUpdateState>
  quitAndInstall?: () => Promise<void>
  onUpdateState?: (callback: (state: DesktopUpdateState) => void) => () => void
  getSavedLogin?: () => Promise<SavedLogin | null>
  saveLogin?: (payload: SavedLogin) => Promise<void>
  clearSavedLogin?: () => Promise<void>
  getPreference?: <T = unknown>(key: string) => Promise<T | null>
  setPreference?: <T = unknown>(key: string, value: T) => Promise<T | null>
  setPomodoroReminder?: (payload: PomodoroReminderPayload) => Promise<void>
  clearPomodoroReminder?: () => Promise<void>
  showCoachNotification?: (payload: CoachNotificationPayload) => Promise<void>
  resolveDataFilePath?: (filePath: string) => Promise<DesktopFileResult>
  showDataFileInFolder?: (filePath: string) => Promise<DesktopFileResult>
  onReminderTriggered?: (callback: (payload: PomodoroReminderPayload) => void) => () => void
  onCoachNotificationRoute?: (callback: (payload: CoachNotificationRoutePayload) => void) => () => void
}

declare global {
  interface Window {
    mnemoxDesktop?: MnemoxDesktopBridge
  }
}

export function getDesktopBridge(): MnemoxDesktopBridge | null {
  return window.mnemoxDesktop ?? null
}
