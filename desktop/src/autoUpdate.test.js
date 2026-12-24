const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const test = require('node:test')

const {
  createAutoUpdateManager,
  defaultUpdateSettings,
  readUpdateSettings,
  reduceUpdateState,
  writeUpdateSettings,
  shouldAutoCheckForUpdates,
} = require('./autoUpdate')
const { EventEmitter } = require('node:events')
const { createQuitCoordinator } = require('./backendLifecycle')

function managerFixture(options = {}) {
  const updater = new EventEmitter()
  let installs = 0
  updater.quitAndInstall = () => { installs++ }
  updater.downloadUpdate = async () => { updater.emit('update-downloaded', { version: '3.0.0' }) }
  const manager = createAutoUpdateManager({ app: { getVersion: () => '2.0.0' }, updater, ...options })
  return { manager, updater, installs: () => installs }
}

test('automatic download and concurrent manual install use exactly one awaited stop/install', async () => {
  let stops = 0
  let release
  const f = managerFixture({ beforeInstall: () => {
    stops++
    return new Promise((resolve) => { release = resolve })
  } })
  const download = f.manager.downloadUpdate()
  const manual = f.manager.quitAndInstall()
  assert.equal(manual, f.manager.install())
  await Promise.resolve()
  assert.equal(stops, 1)
  assert.equal(f.installs(), 0)
  release({ ok: true })
  await Promise.all([download, manual])
  await f.manager.quitAndInstall()
  assert.equal(f.installs(), 1)
  assert.equal(stops, 1)
})

test('downloaded event itself automatically invokes unified install', async () => {
  const f = managerFixture({ beforeInstall: async () => ({ ok: true }) })
  f.updater.emit('update-downloaded', { version: '3.0.0' })
  assert.equal((await f.manager.install()).ok, true)
  assert.equal(f.installs(), 1)
})

for (const failure of [false, { ok: false, timedOut: true }, new Error('stop failed')]) {
  test(`failed beforeInstall (${String(failure)}) aborts install with error state`, async () => {
    let prompts = 0
    const f = managerFixture({
      beforeInstall: async () => { if (failure instanceof Error) throw failure; return failure },
      onInstallError: () => prompts++,
    })
    assert.equal((await f.manager.quitAndInstall()).ok, false)
    assert.equal(f.installs(), 0)
    assert.equal(f.manager.getState().phase, 'error')
    assert.match(f.manager.getState().message, /已中止更新安装/)
    assert.equal(prompts, 0)
  })
}

test('installer exception after successful stop sets error and requests native recovery prompt once', async () => {
  const prompts = []
  const f = managerFixture({ beforeInstall: async () => ({ ok: true }), onInstallError: (error) => prompts.push(error) })
  let calls = 0
  f.updater.quitAndInstall = () => { calls++; throw new Error('installer failed') }
  const result = await f.manager.install()
  assert.equal(result.ok, false)
  assert.equal(f.manager.getState().phase, 'error')
  assert.equal(f.manager.getState().message, '更新未能启动，本地服务已停止，请退出后重新打开应用')
  assert.equal(prompts.length, 1)
  assert.equal(prompts[0].message, f.manager.getState().message)
  await f.manager.quitAndInstall()
  assert.equal(calls, 1)
  assert.equal(prompts.length, 1)
})

test('successful update cleanup passes updater-owned before-quit through without a second stop', async () => {
  let stops = 0
  let quits = 0
  const coordinator = createQuitCoordinator({
    stopBackend: async () => { stops++; return { ok: true } },
    app: { quit() { assert.fail('normal quit must not race updater') } },
  })
  const f = managerFixture({ beforeInstall: async () => {
    stops++
    coordinator.markCleanupComplete()
    return { ok: true }
  } })
  f.updater.quitAndInstall = () => {
    quits++
    coordinator.beforeQuit({ preventDefault() { assert.fail('updater quit intercepted') } })
  }
  assert.equal((await f.manager.install()).ok, true)
  assert.equal(stops, 1)
  assert.equal(quits, 1)
})

test('reduceUpdateState reports available update metadata', () => {
  const next = reduceUpdateState(
    { phase: 'idle', progressPercent: 0, message: '' },
    {
      type: 'update-available',
      payload: {
        version: '1.0.1',
        releaseDate: '2026-05-18T12:00:00Z',
        releaseNotes: 'Bug fixes',
      },
    },
  )

  assert.equal(next.phase, 'available')
  assert.equal(next.version, '1.0.1')
  assert.equal(next.releaseNotes, 'Bug fixes')
})

test('reduceUpdateState tracks download progress and downloaded state', () => {
  const downloading = reduceUpdateState(
    { phase: 'available', progressPercent: 0, message: '' },
    {
      type: 'download-progress',
      payload: { percent: 42.4, transferred: 420, total: 1000 },
    },
  )
  assert.equal(downloading.phase, 'downloading')
  assert.equal(downloading.progressPercent, 42)

  const downloaded = reduceUpdateState(downloading, {
    type: 'update-downloaded',
    payload: { version: '1.0.1' },
  })
  assert.equal(downloaded.phase, 'downloaded')
  assert.equal(downloaded.version, '1.0.1')
})

test('shouldAutoCheckForUpdates honors enabled flag and minimum interval', () => {
  const now = Date.now()
  assert.equal(shouldAutoCheckForUpdates(true, null, 30, now), true)
  assert.equal(shouldAutoCheckForUpdates(false, null, 30, now), false)
  assert.equal(shouldAutoCheckForUpdates(true, now - 5 * 60 * 1000, 30, now), false)
  assert.equal(shouldAutoCheckForUpdates(true, now - 31 * 60 * 1000, 30, now), true)
})

test('readUpdateSettings falls back to defaults and writeUpdateSettings persists values', () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'mnemox-updater-'))
  const settingsPath = path.join(tmpDir, 'desktop-update-settings.json')

  assert.deepEqual(readUpdateSettings(settingsPath), defaultUpdateSettings())

  writeUpdateSettings(settingsPath, {
    autoCheck: false,
    intervalMinutes: 90,
    lastCheckedAt: 123,
  })

  assert.deepEqual(readUpdateSettings(settingsPath), {
    autoCheck: false,
    intervalMinutes: 90,
    lastCheckedAt: 123,
  })
})

test('concurrent checkForUpdates calls coalesce into a single updater check', async () => {
  let checkCalls = 0
  let releaseCheck
  const updater = new EventEmitter()
  updater.checkForUpdates = () => {
    checkCalls += 1
    return new Promise((resolve) => {
      releaseCheck = () => {
        updater.emit('update-available', { version: '2.5.1' })
        resolve()
      }
    })
  }
  updater.downloadUpdate = async () => {}
  updater.quitAndInstall = () => {}

  const manager = createAutoUpdateManager({ app: { getVersion: () => '2.5.0' }, updater })
  const first = manager.checkForUpdates()
  const second = manager.checkForUpdates()
  assert.equal(checkCalls, 1)
  releaseCheck()
  const [s1, s2] = await Promise.all([first, second])
  assert.equal(s1.phase, 'available')
  assert.equal(s2.version, '2.5.1')
})
