function applyApplicationMenuChrome({ menu, platform = process.platform }) {
  if (platform !== 'darwin' && typeof menu?.setApplicationMenu === 'function') {
    menu.setApplicationMenu(null)
  }
}

function applyMainWindowChrome({ win, platform = process.platform }) {
  if (platform !== 'darwin') {
    if (typeof win?.setMenuBarVisibility === 'function') {
      win.setMenuBarVisibility(false)
    }
    if (typeof win?.removeMenu === 'function') {
      win.removeMenu()
    }
  }
}

module.exports = {
  applyApplicationMenuChrome,
  applyMainWindowChrome,
}
