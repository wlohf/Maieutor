const { app, BrowserWindow, Menu, Notification, Tray, WebContentsView, dialog, nativeImage, nativeTheme, shell, ipcMain, safeStorage, powerMonitor } = require('electron')
const { spawn } = require('node:child_process')
const fs = require('node:fs')
const path = require('node:path')
const { registerHandoffResume } = require('./handoffResume')
const {
  createAutoUpdateManager,
  readUpdateSettings,
  shouldAutoCheckForUpdates,
  writeUpdateSettings,
} = require('./autoUpdate')

const {
  buildBackendEnv,
  ensureStableSecret,
  getBackendArgs,
  getBackendCwd,
  getBackendExecutable,
  getFrontendDistDir,
} = require('./runtimePaths')
const { createDesktopAuthStore } = require('./desktopAuth')
const { normalizeCoachNotificationPayload } = require('./desktopCoach')
const { createDesktopPreferenceStore } = require('./desktopPreferences')
const { resolveSafeUploadPath, showUploadInFolder } = require('./desktopFiles')
const { createReminderManager } = require('./desktopReminder')
const { isSafeExternalUrl, isTrustedRendererUrl } = require('./desktopSecurity')
const {
  createSplashState,
  getSplashBackgroundColor,
  isFirstRunIntro,
  isTrustedSplashUrl,
  markIntroSeen,
  readSavedSplashThemeMode,
  resolveSplashTheme,
} = require('./desktopSplash')
const { createAppIcon, createTrayIcon } = require('./trayIcon')
const { applyApplicationMenuChrome, applyMainWindowChrome } = require('./windowChrome')
const { stableBackendPort } = require('./stableOrigin')
const {
  createBackendLifecycle,
  createQuitCoordinator,
  waitForBackendHealth,
} = require('./backendLifecycle')
const { RotatingLogWriter } = require('./rotatingLogWriter')

// Keep 'Mnemox' as Electron app name so upgrades preserve existing %APPDATA%\Mnemox\data\study.db.
app.setName('Mnemox')

const SPLASH_HTML_PATH = path.join(__dirname, 'splash.html')

const singleInstanceLock = app.requestSingleInstanceLock()
if (!singleInstanceLock) {
  app.quit()
}

const backendLifecycle = createBackendLifecycle()
let mainWindow = null
let splashView = null
let splashState = null
let splashResizeHandler = null
let backendPort = null
let autoUpdateManager = null
let updateSettingsPath = null
let desktopAuthStore = null
let desktopPreferenceStore = null
let reminderManager = null
let tray = null
let isQuitting = false
let startupReady = false
let pendingShowMainWindow = false
const stopBackend = (options) => backendLifecycle.stop(options)
const quitCoordinator = createQuitCoordinator({
  stopBackend,
  app,
  onBeforeQuit: () => {
    isQuitting = true
    detachSplashView()
    reminderManager?.clearReminder()
  },
})

async function startBackend() {
  backendPort = await stableBackendPort(app.getPath('userData'))
  const resourcesPath = process.resourcesPath
  const appPath = app.getAppPath()
  const frontendDistDir = getFrontendDistDir({
    isPackaged: app.isPackaged,
    resourcesPath,
    appPath,
  })
  const executable = getBackendExecutable({
    isPackaged: app.isPackaged,
    resourcesPath,
    appPath,
  })

  if (!fs.existsSync(executable)) {
    throw new Error(`Backend executable not found: ${executable}`)
  }
  if (!fs.existsSync(path.join(frontendDistDir, 'index.html'))) {
    throw new Error(`Frontend build not found: ${frontendDistDir}`)
  }

  const userData = app.getPath('userData')
  const secretKey = ensureStableSecret(userData)
  const env = buildBackendEnv({
    baseEnv: process.env,
    port: backendPort,
    userData,
    frontendDistDir,
    secretKey,
    appVersion: app.getVersion(),
  })
  const args = [
    ...getBackendArgs({ isPackaged: app.isPackaged, appPath }),
    ...(app.isPackaged ? [] : ['--port', String(backendPort)]),
  ]
  const cwd = getBackendCwd({
    isPackaged: app.isPackaged,
    resourcesPath,
    appPath,
  })

  const backendLogPath = path.join(userData, 'backend.log')
  const logWriter = new RotatingLogWriter({ logPath: backendLogPath })
  const backendProcess = spawn(executable, args, {
    cwd,
    env,
    windowsHide: true,
    stdio: ['ignore', 'pipe', 'pipe'],
  })

  const backendState = backendLifecycle.track(backendProcess, logWriter)

  await waitForBackendHealth({
    port: backendPort,
    backendState,
    logPath: backendLogPath,
  })
}

function syncSplashBounds() {
  if (!mainWindow || mainWindow.isDestroyed() || !splashView) return
  const { width, height } = mainWindow.getContentBounds()
  splashView.setBounds({ x: 0, y: 0, width, height })
}

function detachSplashView() {
  if (splashResizeHandler && mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.removeListener('resize', splashResizeHandler)
  }
  splashResizeHandler = null
  if (!splashView) return
  const view = splashView
  splashView = null
  try {
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.contentView.removeChildView(view)
    }
  } catch {
    // ignore cleanup failures during shutdown
  }
  try {
    if (view.webContents && !view.webContents.isDestroyed()) {
      view.webContents.close()
    }
  } catch {
    // ignore close failures
  }
}

function attachSplashView() {
  if (!mainWindow || mainWindow.isDestroyed()) return
  detachSplashView()
  splashView = new WebContentsView({
    webPreferences: {
      preload: path.join(__dirname, 'splashPreload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  })
  splashView.setBackgroundColor('#00000000')
  mainWindow.contentView.addChildView(splashView)
  syncSplashBounds()
  splashResizeHandler = () => syncSplashBounds()
  mainWindow.on('resize', splashResizeHandler)

  const blockSplashNavigation = (event, url) => {
    if (!isTrustedSplashUrl(url, SPLASH_HTML_PATH)) {
      event.preventDefault()
    }
  }
  splashView.webContents.on('will-navigate', blockSplashNavigation)
  splashView.webContents.on('will-redirect', blockSplashNavigation)
  splashView.webContents.on('will-attach-webview', (event) => event.preventDefault())
  splashView.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
  void splashView.webContents.loadFile(SPLASH_HTML_PATH).catch(() => {
    detachSplashView()
  })
}

function notifySplashReady() {
  if (!splashState || !splashState.isReady()) return
  if (splashView && splashView.webContents && !splashView.webContents.isDestroyed()) {
    splashView.webContents.send('desktop-splash:ready')
  }
}

function loadMainWindowApp() {
  if (!mainWindow || mainWindow.isDestroyed() || !backendPort) return
  let settled = false
  let fallbackTimer = null
  const markLoaded = () => {
    if (settled) return
    settled = true
    if (fallbackTimer) {
      clearTimeout(fallbackTimer)
      fallbackTimer = null
    }
    if (splashState) {
      splashState.markAppLoaded()
      notifySplashReady()
    }
  }
  mainWindow.webContents.once('did-finish-load', markLoaded)
  mainWindow.webContents.once('did-fail-load', markLoaded)
  fallbackTimer = setTimeout(markLoaded, 4000)
  void mainWindow.loadURL(`http://127.0.0.1:${backendPort}/dashboard`)
}

function createWindow({ withSplash = false, backgroundColor = '#F4F1EA' } = {}) {
  mainWindow = new BrowserWindow({
    width: 1280,
    height: 860,
    minWidth: 960,
    minHeight: 680,
    title: 'Maieutor',
    icon: createAppIcon(nativeImage),
    autoHideMenuBar: true,
    backgroundColor,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  })
  applyMainWindowChrome({ win: mainWindow })

  const preventUntrustedNavigation = (event, url) => {
    if (!isTrustedRendererUrl(url, backendPort)) {
      event.preventDefault()
    }
  }
  mainWindow.webContents.on('will-navigate', preventUntrustedNavigation)
  mainWindow.webContents.on('will-redirect', preventUntrustedNavigation)
  mainWindow.webContents.on('will-attach-webview', (event) => event.preventDefault())
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (isSafeExternalUrl(url)) {
      void shell.openExternal(url).catch(() => {})
    }
    return { action: 'deny' }
  })
  mainWindow.on('close', (event) => {
    if (isQuitting) return
    if (!tray) return
    event.preventDefault()
    mainWindow.hide()
  })
  mainWindow.on('closed', () => {
    detachSplashView()
    mainWindow = null
  })

  if (withSplash) {
    attachSplashView()
  } else {
    loadMainWindowApp()
  }
}

function assertTrustedIpcSender(event) {
  const senderUrl = event?.senderFrame?.url || event?.sender?.getURL?.() || ''
  if (!isTrustedRendererUrl(senderUrl, backendPort)) {
    throw new Error('拒绝来自非 Mnemox 本地页面的桌面请求')
  }
}

function assertTrustedSplashSender(event) {
  const senderUrl = event?.senderFrame?.url || event?.sender?.getURL?.() || ''
  if (!isTrustedSplashUrl(senderUrl, SPLASH_HTML_PATH)) {
    throw new Error('拒绝来自非启动页的桌面请求')
  }
}

function registerSplashIpc() {
  ipcMain.handle('desktop-splash:get-context', (event) => {
    assertTrustedSplashSender(event)
    return splashState ? splashState.getContext() : { isFirstRun: false, theme: 'light', ready: true, error: null }
  })
  ipcMain.handle('desktop-splash:complete', (event) => {
    assertTrustedSplashSender(event)
    if (!splashState || !splashState.complete()) return false
    try {
      markIntroSeen(desktopPreferenceStore)
    } catch {
      // ignore preference persistence errors
    }
    detachSplashView()
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.focus()
    }
    return true
  })
}

function handleTrustedIpc(channel, handler) {
  ipcMain.handle(channel, (event, ...args) => {
    assertTrustedIpcSender(event)
    return handler(...args)
  })
}

function showMainWindow() {
  if (mainWindow && !mainWindow.isDestroyed()) {
    if (mainWindow.isMinimized()) {
      mainWindow.restore()
    }
    mainWindow.show()
    mainWindow.focus()
    return
  }
  if (!startupReady) {
    pendingShowMainWindow = true
    return
  }
  const theme = resolveSplashTheme({
    savedMode: readSavedSplashThemeMode(desktopPreferenceStore),
    shouldUseDarkColors: nativeTheme.shouldUseDarkColors,
  })
  createWindow({ withSplash: false, backgroundColor: getSplashBackgroundColor(theme) })
}

function createTray() {
  if (tray) return
  tray = new Tray(createTrayIcon(nativeImage))
  tray.setToolTip('Maieutor')
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: '打开 Maieutor', click: showMainWindow },
    { type: 'separator' },
    {
      label: '退出',
      click: () => {
        isQuitting = true
        app.quit()
      },
    },
  ]))
  tray.on('double-click', showMainWindow)
}

function createTraySafely() {
  try {
    createTray()
  } catch (error) {
    if (tray) {
      try {
        tray.destroy()
      } catch {
        // ignore tray cleanup failures
      }
      tray = null
    }
    console.error('[desktop] failed to create tray', error)
  }
}

function registerAutoUpdater() {
  autoUpdateManager = createAutoUpdateManager({
    app,
    beforeInstall: async () => {
      const result = await stopBackend()
      if (result.ok) quitCoordinator.markCleanupComplete()
      return result
    },
    onInstallError: async ({ message }) => {
      const { response } = await dialog.showMessageBox({
        type: 'error',
        title: 'Maieutor 更新失败',
        message,
        buttons: ['退出应用'],
        defaultId: 0,
        noLink: true,
      })
      if (response === 0) app.quit()
    },
    onStateChange: (state) => {
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.send('desktop-updater:state', state)
      }
    },
  })

  handleTrustedIpc('desktop-updater:get-state', () => autoUpdateManager.getState())
  handleTrustedIpc('desktop-updater:check', () => autoUpdateManager.checkForUpdates())
  handleTrustedIpc('desktop-updater:download', () => autoUpdateManager.downloadUpdate())
  handleTrustedIpc('desktop-updater:get-settings', () => readUpdateSettings(updateSettingsPath))
  handleTrustedIpc('desktop-updater:set-settings', (settings) => {
    const current = readUpdateSettings(updateSettingsPath)
    const next = {
      autoCheck: settings?.autoCheck !== false,
      intervalMinutes: Number.isFinite(settings?.intervalMinutes) ? settings.intervalMinutes : current.intervalMinutes,
      lastCheckedAt: current.lastCheckedAt,
    }
    writeUpdateSettings(updateSettingsPath, next)
    return next
  })
  handleTrustedIpc('desktop-updater:quit-and-install', async () => {
    await autoUpdateManager.quitAndInstall()
    return null
  })
}

function registerDesktopAuth() {
  desktopAuthStore = createDesktopAuthStore({
    safeStorage,
    fs,
    credentialsPath: path.join(app.getPath('userData'), 'saved-login.bin'),
  })
  handleTrustedIpc('desktop-auth:get-saved-login', () => desktopAuthStore.getSavedLogin())
  handleTrustedIpc('desktop-auth:save-login', (payload) => desktopAuthStore.saveSavedLogin(payload))
  handleTrustedIpc('desktop-auth:clear-saved-login', () => desktopAuthStore.clearSavedLogin())
}

function registerDesktopPreferences() {
  desktopPreferenceStore = createDesktopPreferenceStore({
    fs,
    preferencesPath: path.join(app.getPath('userData'), 'desktop-preferences.json'),
  })
  handleTrustedIpc('desktop-preferences:get', (key) => desktopPreferenceStore.get(key))
  handleTrustedIpc('desktop-preferences:set', (key, value) => desktopPreferenceStore.set(key, value))
}

function registerDesktopReminder() {
  reminderManager = createReminderManager({
    notify: ({ title, body, silent }) => {
      const notice = new Notification({
        title,
        body,
        silent: silent === true,
      })
      notice.on('click', showMainWindow)
      notice.show()
      if (!silent) shell.beep()
    },
    emit: (channel, payload) => {
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.send(channel, payload)
      }
    },
  })
  handleTrustedIpc('desktop-reminder:set', (payload) => reminderManager.setReminder(payload))
  handleTrustedIpc('desktop-reminder:clear', () => reminderManager.clearReminder())
}

function registerDesktopCoachNotifications() {
  handleTrustedIpc('desktop-coach:notify', (payload) => {
    const normalized = normalizeCoachNotificationPayload(payload)
    if (!normalized) return null
    const notice = new Notification({
      title: normalized.title,
      body: normalized.body,
      silent: false,
    })
    notice.on('click', () => {
      showMainWindow()
      if (normalized.route && mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.send('desktop-coach:open-route', {
          id: normalized.id,
          route: normalized.route,
        })
      }
    })
    notice.show()
    return null
  })
}

function registerDesktopFiles() {
  const options = { userData: app.getPath('userData') }
  handleTrustedIpc('desktop-files:resolve-path', (filePath) => resolveSafeUploadPath(filePath, options))
  handleTrustedIpc('desktop-files:show-in-folder', (filePath) =>
    showUploadInFolder(filePath, { ...options, shellImpl: shell }),
  )
}

async function maybeAutoCheckForUpdates() {
  if (!app.isPackaged) {
    return
  }
  const { autoCheck, intervalMinutes, lastCheckedAt } = readUpdateSettings(updateSettingsPath)

  if (!shouldAutoCheckForUpdates(autoCheck, lastCheckedAt, intervalMinutes)) {
    return
  }

  try {
    await autoUpdateManager.checkForUpdates()
    writeUpdateSettings(updateSettingsPath, {
      autoCheck,
      intervalMinutes,
      lastCheckedAt: Date.now(),
    })
  } catch {
    // ignore background update failures
  }
}

if (singleInstanceLock) {
  app.whenReady().then(async () => {
    try {
      applyApplicationMenuChrome({ menu: Menu })
      registerHandoffResume(powerMonitor, () => mainWindow)
      updateSettingsPath = path.join(app.getPath('userData'), 'desktop-update-settings.json')
      registerDesktopPreferences()
      const splashTheme = resolveSplashTheme({
        savedMode: readSavedSplashThemeMode(desktopPreferenceStore),
        shouldUseDarkColors: nativeTheme.shouldUseDarkColors,
      })
      splashState = createSplashState({
        isFirstRun: isFirstRunIntro(desktopPreferenceStore),
        theme: splashTheme,
      })
      registerSplashIpc()
      createWindow({
        withSplash: true,
        backgroundColor: getSplashBackgroundColor(splashTheme),
      })

      await startBackend()
      registerAutoUpdater()
      registerDesktopAuth()
      registerDesktopFiles()
      registerDesktopReminder()
      registerDesktopCoachNotifications()
      splashState.markBackendReady()
      loadMainWindowApp()
      startupReady = true
      createTraySafely()
      if (pendingShowMainWindow) {
        pendingShowMainWindow = false
        showMainWindow()
      }
      void maybeAutoCheckForUpdates()
    } catch (error) {
      if (splashState) splashState.markError(error?.message || '启动失败')
      if (splashView && splashView.webContents && !splashView.webContents.isDestroyed()) {
        splashView.webContents.send('desktop-splash:error', '启动失败')
      }
      const detail =
        error && typeof error.message === 'string' && error.message.includes('日志文件：')
          ? error.message
          : String(error && error.stack ? error.stack : error)
      await dialog.showMessageBox({
        type: 'error',
        title: 'Maieutor 启动失败',
        message: 'Maieutor 启动失败',
        detail,
      })
      detachSplashView()
      app.quit()
    }
  })

  app.on('second-instance', showMainWindow)

  app.on('window-all-closed', () => {
    if (process.platform !== 'darwin' && tray) {
      // Keep the tray process alive so desktop reminders still fire.
      return
    }
    app.quit()
  })

  app.on('before-quit', quitCoordinator.beforeQuit)
}
