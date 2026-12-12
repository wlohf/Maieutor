const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const test = require('node:test')
const { runInNewContext } = require('node:vm')
const { registerHandoffResume } = require('./handoffResume')

test('unlock without sleep and resume both notify the current live window', () => {
  const monitor = new EventEmitter()
  const sent = []
  let win = null
  registerHandoffResume(monitor, () => win)
  monitor.emit('resume')
  win = { isDestroyed: () => false, webContents: {
    isDestroyed: () => false, send: (...args) => sent.push(args),
  } }
  monitor.emit('lock-screen')
  monitor.emit('unlock-screen', { private: true })
  monitor.emit('resume')
  win.webContents.isDestroyed = () => true
  monitor.emit('unlock-screen')
  assert.deepEqual(sent, [['desktop-handoff:resume'], ['desktop-handoff:resume']])
})

test('preload forwards a power resume to the app without exposing IPC payloads', () => {
  const ipcRenderer = new EventEmitter()
  const window = new EventTarget()
  const events = []
  window.addEventListener('mnemox:resume', event => events.push(event))
  runInNewContext(readFileSync(join(__dirname, 'preload.js'), 'utf8'), {
    window, Event,
    require: () => ({ ipcRenderer, contextBridge: { exposeInMainWorld() {} } }),
  })
  ipcRenderer.emit('desktop-updater:state', {}, { unrelated: true })
  ipcRenderer.emit('desktop-handoff:resume', { sender: {} }, { unrelated: true })
  assert.equal(events.length, 1)
  assert.equal(events[0].detail, undefined)
})
