const assert = require('node:assert/strict')
const test = require('node:test')

const {
  applyApplicationMenuChrome,
  applyMainWindowChrome,
} = require('./windowChrome')

test('removes default Electron File/Edit/View/Window/Help menu bar on Windows and Linux', () => {
  for (const platform of ['win32', 'linux']) {
    const calls = []
    applyApplicationMenuChrome({
      platform,
      menu: { setApplicationMenu: (value) => calls.push(['appMenu', value]) },
    })
    applyMainWindowChrome({
      platform,
      win: {
        setMenuBarVisibility: (value) => calls.push(['visibility', value]),
        removeMenu: () => calls.push(['removeMenu']),
      },
    })
    assert.deepEqual(calls, [
      ['appMenu', null],
      ['visibility', false],
      ['removeMenu'],
    ])
  }
})

test('preserves native application menu bar on macOS so Cmd edit shortcuts stay active', () => {
  const calls = []
  applyApplicationMenuChrome({
    platform: 'darwin',
    menu: { setApplicationMenu: (value) => calls.push(['appMenu', value]) },
  })
  applyMainWindowChrome({
    platform: 'darwin',
    win: {
      setMenuBarVisibility: (value) => calls.push(['visibility', value]),
      removeMenu: () => calls.push(['removeMenu']),
    },
  })
  assert.deepEqual(calls, [])
})
