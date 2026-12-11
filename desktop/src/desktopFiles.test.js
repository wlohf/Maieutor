const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const test = require('node:test')

const { resolveDataDir, resolveSafeUploadPath, showUploadInFolder } = require('./desktopFiles')

function makeTempEnv() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'mnemox-desktop-files-'))
  const dataDir = path.join(root, 'data')
  const uploadsDir = path.join(dataDir, 'uploads')
  fs.mkdirSync(uploadsDir, { recursive: true })
  const sampleFile = path.join(uploadsDir, 'sample.pdf')
  fs.writeFileSync(sampleFile, '%PDF-1.4\n')
  const outsideFile = path.join(root, 'secret.txt')
  fs.writeFileSync(outsideFile, 'secret')
  return { root, dataDir, uploadsDir, sampleFile, outsideFile }
}

test('resolveDataDir prefers MNEMOX_DATA_DIR and falls back to userData/data', () => {
  const custom = path.join(os.tmpdir(), 'custom-mnemox-data')
  assert.equal(resolveDataDir({ userData: '/tmp/u', env: { MNEMOX_DATA_DIR: custom } }), path.resolve(custom))
  assert.equal(resolveDataDir({ userData: '/tmp/u', env: {} }), path.resolve('/tmp/u', 'data'))
})

test('resolveSafeUploadPath resolves valid data/uploads relative path and blocks traversal', () => {
  const { root, sampleFile, outsideFile } = makeTempEnv()
  try {
    const ok = resolveSafeUploadPath('data/uploads/sample.pdf', { userData: root, env: {} })
    assert.equal(ok.ok, true)
    assert.equal(ok.path, fs.realpathSync(sampleFile))

    const okLogical = resolveSafeUploadPath('/app/data/uploads/sample.pdf', { userData: root, env: {} })
    assert.equal(okLogical.ok, true)
    assert.equal(okLogical.path, fs.realpathSync(sampleFile))

    const traversal = resolveSafeUploadPath('data/uploads/../../secret.txt', { userData: root, env: {} })
    assert.equal(traversal.ok, false)

    const outsideAbs = resolveSafeUploadPath(outsideFile, { userData: root, env: {} })
    assert.equal(outsideAbs.ok, false)

    const missing = resolveSafeUploadPath('data/uploads/missing.pdf', { userData: root, env: {} })
    assert.equal(missing.ok, false)

    const empty = resolveSafeUploadPath('', { userData: root, env: {} })
    assert.equal(empty.ok, false)
  } finally {
    fs.rmSync(root, { recursive: true, force: true })
  }
})

test('showUploadInFolder calls shell.showItemInFolder only for verified files inside uploads', () => {
  const { root, sampleFile } = makeTempEnv()
  try {
    const shown = []
    const shellStub = { showItemInFolder: (p) => shown.push(p) }

    const ok = showUploadInFolder('data/uploads/sample.pdf', { userData: root, env: {}, shellImpl: shellStub })
    assert.equal(ok.ok, true)
    assert.deepEqual(shown, [fs.realpathSync(sampleFile)])

    const blocked = showUploadInFolder('data/uploads/../../secret.txt', { userData: root, env: {}, shellImpl: shellStub })
    assert.equal(blocked.ok, false)
    assert.equal(shown.length, 1)
  } finally {
    fs.rmSync(root, { recursive: true, force: true })
  }
})
