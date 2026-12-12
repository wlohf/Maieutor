const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const test = require('node:test')
const { runInNewContext } = require('node:vm')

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
