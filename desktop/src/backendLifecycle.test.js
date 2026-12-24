const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { PassThrough, Writable } = require('node:stream')
const { spawn } = require('node:child_process')
const test = require('node:test')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { createBackendLifecycle, createQuitCoordinator, waitForBackendHealth } = require('./backendLifecycle')

const limits = { graceMs: 10, killMs: 10, flushMs: 20 }
function fixture(onKill = () => {}) {
  const child = new EventEmitter()
  child.pid = 123
  child.stdout = new PassThrough()
  child.stderr = new PassThrough()
  child.signals = []
  child.kill = (signal) => { child.signals.push(signal); onKill(child, signal); return true }
  let text = ''
  const writer = new Writable({ write(chunk, _, cb) { text += chunk; cb() } })
  const errors = []
  const lifecycle = createBackendLifecycle({ onError: (...args) => errors.push(args) })
  const state = lifecycle.track(child, writer)
  return { child, writer, lifecycle, state, errors, text: () => text }
}
function finish(child) {
  child.stdout.end()
  child.stderr.end()
  child.emit('exit', 0, null)
  child.emit('close', 0, null)
}

test('concurrent stop shares one promise and sends one normal signal', async () => {
  const f = fixture((child) => queueMicrotask(() => finish(child)))
  const first = f.lifecycle.stop(limits)
  assert.equal(first, f.lifecycle.stop(limits))
  assert.deepEqual(await first, { ok: true })
  assert.deepEqual(f.child.signals, ['SIGTERM'])
  assert.equal(f.lifecycle.getInstance(), null)
  assert.deepEqual(await f.lifecycle.stop(), { ok: true, alreadyStopped: true })
})

test('exit and close registered at spawn remain observable when child already exited', async () => {
  const f = fixture()
  finish(f.child)
  await f.state.exitPromise
  await f.state.closePromise
  assert.deepEqual(await f.lifecycle.stop(limits), { ok: true })
  assert.deepEqual(f.child.signals, [])
  assert.match(f.text(), /backend exited code=0 signal=null/)
})

test('normal timeout escalates to SIGKILL and waits for close', async () => {
  const f = fixture((child, signal) => {
    if (signal === 'SIGKILL') queueMicrotask(() => finish(child))
  })
  assert.deepEqual(await f.lifecycle.stop(limits), { ok: true })
  assert.deepEqual(f.child.signals, ['SIGTERM', 'SIGKILL'])
})

test('force kill timeout retains child, diagnostics and idempotent failed promise', async () => {
  const f = fixture()
  const promise = f.lifecycle.stop(limits)
  assert.deepEqual(await promise, { ok: false, timedOut: true })
  assert.equal(f.lifecycle.getInstance(), f.state)
  assert.equal(f.state.timedOut, true)
  assert.equal(f.lifecycle.stop(limits), promise)
  assert.equal(f.errors.length, 1)
  assert.deepEqual(f.child.signals, ['SIGTERM', 'SIGKILL'])
  finish(f.child)
})

test('kill errors are diagnosed and still bounded', async () => {
  const f = fixture(() => { throw new Error('access denied') })
  assert.equal((await f.lifecycle.stop(limits)).timedOut, true)
  assert.equal(f.errors.length, 3)
  finish(f.child)
})

test('exit without close is not reported as a completed shutdown', async () => {
  const f = fixture((child) => child.emit('exit', 0, null))
  assert.deepEqual(await f.lifecycle.stop(limits), { ok: false, timedOut: true })
  assert.equal(f.lifecycle.getInstance(), f.state)
  assert.deepEqual(f.child.signals, ['SIGTERM'])
  f.child.emit('close', 0, null)
})

test('flush timeout retains diagnostics even after confirmed process exit', async () => {
  const child = new EventEmitter()
  child.kill = () => finish(child)
  child.stdout = new PassThrough()
  child.stderr = new PassThrough()
  let release
  const writer = new Writable({ write(_, __, cb) { release = cb } })
  const lifecycle = createBackendLifecycle({ onError() {} })
  lifecycle.track(child, writer)
  assert.deepEqual(await lifecycle.stop(limits), { ok: false, timedOut: true })
  assert.ok(lifecycle.getInstance())
  release()
})

test('spawn error followed by close completes without an exit event', async () => {
  const f = fixture()
  delete f.child.pid
  f.child.emit('error', new Error('ENOENT'))
  f.child.emit('close', -2, null)
  assert.equal((await f.lifecycle.stop(limits)).ok, true)
  assert.deepEqual(f.child.signals, [])
})

test('ordinary quit prevents concurrent quits, diagnoses timeout and permits second before-quit', async () => {
  let stopCalls = 0
  let prepared = 0
  let prevented = 0
  let quits = 0
  let resolveStop
  const errors = []
  const coordinator = createQuitCoordinator({
    stopBackend: () => { stopCalls++; return new Promise((resolve) => { resolveStop = resolve }) },
    onBeforeQuit: () => prepared++,
    onError: (...args) => errors.push(args),
    app: { quit() { quits++; coordinator.beforeQuit({ preventDefault() { throw new Error('second quit blocked') } }) } },
  })
  const event = { preventDefault() { prevented++ } }
  const pending = coordinator.beforeQuit(event)
  assert.equal(coordinator.beforeQuit(event), pending)
  assert.equal(coordinator.isQuitting, true)
  await Promise.resolve()
  resolveStop({ ok: false, timedOut: true })
  await pending
  assert.equal(stopCalls, 1)
  assert.equal(prepared, 1)
  assert.equal(prevented, 2)
  assert.equal(quits, 1)
  assert.equal(errors.length, 1)
})

test('quit stop rejection still releases application', async () => {
  let quits = 0
  const errors = []
  const coordinator = createQuitCoordinator({
    stopBackend: async () => { throw new Error('failed') },
    app: { quit() { quits++ } },
    onError: (...args) => errors.push(args),
  })
  await coordinator.beforeQuit({ preventDefault() {} })
  assert.equal(quits, 1)
  assert.equal(errors.length, 1)
})

test('update quit marked complete bypasses quit interception and never uses app.exit', () => {
  let prepared = 0
  const coordinator = createQuitCoordinator({
    stopBackend() { assert.fail('already stopped') },
    onBeforeQuit() { prepared++ },
    app: { quit() { assert.fail('updater owns quit') }, exit() { assert.fail('no app.exit') } },
  })
  coordinator.markCleanupComplete()
  coordinator.beforeQuit({ preventDefault() { assert.fail('update intercepted') } })
  assert.equal(prepared, 1)
  assert.equal(coordinator.isQuitting, true)
})

test('real spawned child drains both pipes and ends writer after close', async () => {
  const child = spawn(process.execPath, ['-e', 'process.stdout.write("out"); process.stderr.write("err")'])
  let text = ''
  const writer = new Writable({ write(chunk, _, cb) { text += chunk; cb() } })
  const lifecycle = createBackendLifecycle()
  const state = lifecycle.track(child, writer)
  await state.closePromise
  assert.equal((await lifecycle.stop({ flushMs: 1000 })).ok, true)
  assert.match(text, /out/)
  assert.match(text, /err/)
  assert.match(text, /backend exited/)
})

test('waitForBackendHealth fails fast on early backend crash and includes backend.log tail', async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'maieutor-health-'))
  const logPath = path.join(tmpDir, 'backend.log')
  const { RotatingLogWriter } = require('./rotatingLogWriter')
  const logWriter = new RotatingLogWriter({ logPath })
  const child = spawn(process.execPath, [
    '-e',
    'console.error("UnicodeDecodeError: gbk codec cannot decode"); process.exit(1)',
  ])
  const lifecycle = createBackendLifecycle()
  const backendState = lifecycle.track(child, logWriter)

  const startedAt = Date.now()
  await assert.rejects(
    () =>
      waitForBackendHealth({
        port: 19999,
        timeoutMs: 15000,
        pollIntervalMs: 500,
        fetchImpl: async () => {
          throw new TypeError('fetch failed')
        },
        backendState,
        logPath,
      }),
    (error) => {
      assert.match(error.message, /提前退出（code=1）/)
      assert.match(error.message, /日志文件：/)
      assert.match(error.message, /UnicodeDecodeError: gbk codec cannot decode/)
      return true
    },
  )
  assert.ok(Date.now() - startedAt < 4000, 'should fail fast instead of waiting full timeout')
  fs.rmSync(tmpDir, { recursive: true, force: true })
})

test('waitForBackendHealth resolves as soon as /health returns 200', async () => {
  let attempts = 0
  await waitForBackendHealth({
    port: 19998,
    timeoutMs: 3000,
    pollIntervalMs: 10,
    fetchImpl: async (url) => {
      assert.equal(url, 'http://127.0.0.1:19998/health')
      attempts += 1
      if (attempts < 2) throw new TypeError('fetch failed')
      return { ok: true, status: 200 }
    },
  })
  assert.equal(attempts, 2)
})
