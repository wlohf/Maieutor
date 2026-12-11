const fs = require('node:fs')
const path = require('node:path')

function resolveDataDir({ userData, env = process.env } = {}) {
  const configured = String(env?.MNEMOX_DATA_DIR || '').trim()
  if (configured) {
    return path.resolve(configured)
  }
  if (!userData) {
    throw new Error('缺少桌面数据目录配置')
  }
  return path.resolve(path.join(userData, 'data'))
}

function stripLogicalDataPrefix(rawPath) {
  const normalized = String(rawPath || '').trim().replace(/\\/g, '/')
  for (const prefix of ['/app/data/', '/data/', 'app/data/', 'data/']) {
    if (normalized.startsWith(prefix)) {
      return normalized.slice(prefix.length)
    }
  }
  return normalized
}

function isStrictlyInside(rootDir, targetPath) {
  const rel = path.relative(rootDir, targetPath)
  if (!rel || rel === '.') return false
  if (rel.startsWith('..') || path.isAbsolute(rel)) return false
  return true
}

function resolveSafeUploadPath(rawFilePath, { userData, env = process.env, fsImpl = fs } = {}) {
  if (typeof rawFilePath !== 'string' || !rawFilePath.trim()) {
    return { ok: false, error: '该资料没有关联的本地文件' }
  }
  if (rawFilePath.includes('\0')) {
    return { ok: false, error: '无效的文件路径' }
  }

  const dataDir = resolveDataDir({ userData, env })
  const uploadsRoot = path.resolve(dataDir, 'uploads')

  const trimmed = rawFilePath.trim()
  let candidate
  if (path.isAbsolute(trimmed) && !trimmed.replace(/\\/g, '/').startsWith('/app/data/') && !trimmed.replace(/\\/g, '/').startsWith('/data/')) {
    candidate = path.resolve(trimmed)
  } else {
    const stripped = stripLogicalDataPrefix(trimmed)
    candidate = path.resolve(dataDir, stripped)
  }

  if (!isStrictlyInside(uploadsRoot, candidate)) {
    return { ok: false, error: '拒绝访问数据目录之外的路径' }
  }

  if (!fsImpl.existsSync(candidate)) {
    return { ok: false, error: '本地文件不存在或已被移除' }
  }

  let realRoot = uploadsRoot
  let realTarget = candidate
  if (typeof fsImpl.realpathSync === 'function') {
    try {
      realRoot = fsImpl.realpathSync(uploadsRoot)
      realTarget = fsImpl.realpathSync(candidate)
    } catch {
      return { ok: false, error: '无法解析本地文件路径' }
    }
    if (!isStrictlyInside(realRoot, realTarget)) {
      return { ok: false, error: '拒绝访问数据目录之外的路径' }
    }
  }

  return { ok: true, path: realTarget }
}

function showUploadInFolder(rawFilePath, { userData, env = process.env, fsImpl = fs, shellImpl } = {}) {
  const resolved = resolveSafeUploadPath(rawFilePath, { userData, env, fsImpl })
  if (!resolved.ok) {
    return resolved
  }
  if (!shellImpl || typeof shellImpl.showItemInFolder !== 'function') {
    return { ok: false, error: '当前环境不支持打开系统资源管理器' }
  }
  try {
    shellImpl.showItemInFolder(resolved.path)
    return { ok: true, path: resolved.path }
  } catch (error) {
    return { ok: false, error: error && error.message ? error.message : '打开系统资源管理器失败' }
  }
}

module.exports = {
  resolveDataDir,
  resolveSafeUploadPath,
  showUploadInFolder,
}
