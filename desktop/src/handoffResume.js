// Both OS events share the renderer's throttle and the existing queue consumer.
function registerHandoffResume(powerMonitor, getWindow) {
  const notify = () => {
    const win = getWindow()
    if (win && !win.isDestroyed() && !win.webContents.isDestroyed()) {
      win.webContents.send('desktop-handoff:resume')
    }
  }
  powerMonitor.on('resume', notify)
  powerMonitor.on('unlock-screen', notify)
}

module.exports = { registerHandoffResume }
