import { useEffect, useRef, useState } from 'react'
import { Download, ExternalLink, RefreshCw, RotateCw, X } from 'lucide-react'
import { BrandMark, Button, IconButton, toast } from '../../ui'
import type { SystemUpdateInfo } from '../../services/systemApi'
import {
  checkForDesktopUpdate,
  downloadDesktopUpdate,
  getDesktopUpdateState,
  isDesktopUpdaterAvailable,
  quitAndInstallDesktopUpdate,
  subscribeDesktopUpdateState,
  type DesktopUpdateState,
} from '../../services/desktopUpdater'
import {
  getDisplayedLatestVersion,
  getDisplayedReleaseNotes,
  getUpdateOpenUrl,
  hasDownloadableUpdate,
} from '../../services/updateDisplay'
import { getApiErrorMessage } from '../../services/apiClient'
import { APP_UPDATE_INFO_EVENT } from './globalBehaviours'
import s from './AppUpdatePrompt.module.css'

const UPDATE_LAST_RESULT_KEY = 'sys_update_last'
const DISMISSED_VERSION_KEY = 'maieutor:update-prompt-dismissed'

function readCachedSystemUpdate(): SystemUpdateInfo | null {
  try {
    const raw = localStorage.getItem(UPDATE_LAST_RESULT_KEY)
    return raw ? (JSON.parse(raw) as SystemUpdateInfo) : null
  } catch {
    return null
  }
}

function readDismissedVersion(): string | null {
  try {
    return sessionStorage.getItem(DISMISSED_VERSION_KEY)
  } catch {
    return null
  }
}

function writeDismissedVersion(version: string) {
  try {
    sessionStorage.setItem(DISMISSED_VERSION_KEY, version)
  } catch {
    // ignore restricted storage modes
  }
}

function formatSummaryLine(rawNotes: string | null): string | null {
  if (!rawNotes) return null
  const lines = rawNotes
    .split(/\r?\n/)
    .map(line =>
      line
        .replace(/^#+\s*/, '')
        .replace(/^[-*•]\s*/, '')
        .replace(/\*\*(.*?)\*\*/g, '$1')
        .replace(/`([^`]+)`/g, '$1')
        .trim(),
    )
    .filter(Boolean)
  const first = lines[0]
  if (!first) return null
  return first.length > 96 ? `${first.slice(0, 95)}…` : first
}

function formatTransferSpeed(bytesPerSecond?: number): string {
  if (!bytesPerSecond || bytesPerSecond <= 0) return ''
  if (bytesPerSecond >= 1024 * 1024) {
    return `${(bytesPerSecond / (1024 * 1024)).toFixed(1)} MB/s`
  }
  return `${Math.max(1, Math.round(bytesPerSecond / 1024))} KB/s`
}

export function AppUpdatePrompt({ authenticated }: { authenticated: boolean }) {
  const desktop = isDesktopUpdaterAvailable()
  const [systemInfo, setSystemInfo] = useState<SystemUpdateInfo | null>(() => readCachedSystemUpdate())
  const [desktopState, setDesktopState] = useState<DesktopUpdateState | null>(null)
  const [dismissedVersion, setDismissedVersion] = useState<string | null>(() => readDismissedVersion())
  const [busy, setBusy] = useState(false)
  const [localError, setLocalError] = useState<string | null>(null)
  const userInitiatedRef = useRef(false)

  useEffect(() => {
    if (!authenticated) return

    const onUpdateInfo = (event: Event) => {
      const detail = (event as CustomEvent<SystemUpdateInfo | null>).detail
      if (detail) setSystemInfo(detail)
    }
    const onStorage = (event: StorageEvent) => {
      if (event.key !== UPDATE_LAST_RESULT_KEY) return
      setSystemInfo(readCachedSystemUpdate())
    }
    window.addEventListener(APP_UPDATE_INFO_EVENT, onUpdateInfo)
    window.addEventListener('storage', onStorage)

    let offDesktop: (() => void) | null = null
    if (desktop) {
      void getDesktopUpdateState()
        .then(state => {
          setDesktopState(state)
        })
        .catch(() => undefined)
      offDesktop = subscribeDesktopUpdateState(nextState => {
        setDesktopState(nextState)
        if (nextState.phase === 'downloading' || nextState.phase === 'downloaded') {
          setLocalError(null)
        }
      })
    }

    return () => {
      window.removeEventListener(APP_UPDATE_INFO_EVENT, onUpdateInfo)
      window.removeEventListener('storage', onStorage)
      offDesktop?.()
    }
  }, [authenticated, desktop])

  if (!authenticated) return null

  const staleManifestAfterUpgrade = Boolean(
    desktopState?.currentVersion &&
    systemInfo?.latest_version &&
    systemInfo.latest_version === desktopState.currentVersion,
  )
  const effectiveSystemInfo =
    staleManifestAfterUpgrade || desktopState?.phase === 'not-available'
      ? null
      : systemInfo

  const phase = desktopState?.phase
  const isDownloading = phase === 'downloading'
  const isDownloaded = phase === 'downloaded'
  const isUserError = Boolean(localError || (userInitiatedRef.current && phase === 'error'))
  const hasUpdate = hasDownloadableUpdate(effectiveSystemInfo, desktopState) || isDownloading || isDownloaded
  const latestVersion =
    getDisplayedLatestVersion(effectiveSystemInfo, desktopState) ||
    (isUserError ? desktopState?.version || null : null)
  const openUrl = getUpdateOpenUrl(effectiveSystemInfo)

  // Web mode only prompts when there is a safe HTTPS release/download URL to open.
  const canPresent = isDownloading || isDownloaded || isUserError || (hasUpdate && (desktop || Boolean(openUrl)))
  if (!canPresent || !latestVersion) return null
  if (!isDownloading && !isDownloaded && !isUserError && dismissedVersion === latestVersion) {
    return null
  }

  const releaseSummary = formatSummaryLine(getDisplayedReleaseNotes(effectiveSystemInfo, desktopState))
  const progressPercent = Math.max(0, Math.min(100, Math.round(desktopState?.progressPercent ?? 0)))
  const speedText = formatTransferSpeed(desktopState?.bytesPerSecond)
  const errorText = localError || desktopState?.error || desktopState?.message || '下载更新失败，请稍后重试'

  const handleDismiss = () => {
    userInitiatedRef.current = false
    setLocalError(null)
    setDismissedVersion(latestVersion)
    writeDismissedVersion(latestVersion)
  }

  const handleOneClickUpdate = async () => {
    if (!desktop) {
      if (openUrl) window.open(openUrl, '_blank', 'noopener,noreferrer')
      return
    }
    userInitiatedRef.current = true
    setLocalError(null)
    setBusy(true)
    try {
      let current = desktopState
      if (current?.phase === 'downloaded') {
        await quitAndInstallDesktopUpdate()
        return
      }
      if (current?.phase !== 'available') {
        current = await checkForDesktopUpdate()
        setDesktopState(current)
      }
      if (current?.phase === 'downloaded') {
        await quitAndInstallDesktopUpdate()
        return
      }
      if (current?.phase === 'not-available') {
        toast.success('当前已是最新版本')
        handleDismiss()
        return
      }
      if (current?.phase !== 'available') {
        setLocalError(current?.error || current?.message || '未能连接到桌面更新源，可稍后重试或前往下载页手动安装')
        return
      }
      const next = await downloadDesktopUpdate()
      setDesktopState(next)
    } catch (error) {
      setLocalError(getApiErrorMessage(error, '下载更新失败，请稍后重试'))
    } finally {
      setBusy(false)
    }
  }

  const handleRestartInstall = async () => {
    setBusy(true)
    setLocalError(null)
    try {
      await quitAndInstallDesktopUpdate()
    } catch (error) {
      setLocalError(getApiErrorMessage(error, '重启安装失败，请退出应用后重试'))
    } finally {
      setBusy(false)
    }
  }

  const title = isDownloaded
    ? '更新已就绪，准备重启'
    : isDownloading
      ? '正在下载更新'
      : isUserError
        ? '更新未能完成'
        : '发现新版本'

  const bodyText = isDownloaded
    ? '安装包已下载完成，正在关闭本地服务并自动重启安装。'
    : isDownloading
      ? '下载完成后将自动重启软件并安装，请提前保存正在编辑的内容。'
      : isUserError
        ? errorText
        : releaseSummary || (desktop ? '点击一键下载并自动重启安装，保留原有全部本地学习数据。' : '查看本次版本更新说明并获取安装包。')

  return (
    <aside className={s.root} role="status" aria-live="polite" aria-label="应用更新提示">
      <div className={s.header}>
        <span className={s.emblem} aria-hidden="true">
          <BrandMark size={17} spark sparkTone="live" live={isDownloading} />
        </span>
        <div className={s.heading}>
          <h3 className={s.title}>{title}</h3>
          <span className={s.versionPill}>v{latestVersion}</span>
        </div>
        {!isDownloading && !isDownloaded && (
          <IconButton label="关闭更新提示" size="sm" onClick={handleDismiss}>
            <X />
          </IconButton>
        )}
      </div>

      <p className={isUserError ? `${s.summary} ${s.summaryError}` : s.summary}>{bodyText}</p>

      {isDownloading && (
        <div className={s.progressBlock}>
          <div
            className={s.progressTrack}
            role="progressbar"
            aria-valuenow={progressPercent}
            aria-valuemin={0}
            aria-valuemax={100}
          >
            <div className={s.progressFill} style={{ width: `${progressPercent}%` }} />
          </div>
          <div className={s.progressMeta}>
            <span>下载进度 {progressPercent}%</span>
            <span>{speedText || '连接更新源…'}</span>
          </div>
        </div>
      )}

      <div className={s.actions}>
        {isDownloaded ? (
          <Button
            size="sm"
            variant="primary"
            icon={<RotateCw />}
            loading={busy}
            onClick={() => void handleRestartInstall()}
          >
            立即重启安装
          </Button>
        ) : isDownloading ? (
          <>
            <Button size="sm" variant="primary" loading disabled>
              下载中 {progressPercent}%
            </Button>
            <span className={s.hint}>完成后自动重启</span>
          </>
        ) : isUserError ? (
          <>
            <Button
              size="sm"
              variant="primary"
              icon={<RefreshCw />}
              loading={busy}
              onClick={() => void handleOneClickUpdate()}
            >
              重试更新
            </Button>
            {openUrl && (
              <Button
                size="sm"
                variant="secondary"
                icon={<ExternalLink />}
                onClick={() => window.open(openUrl, '_blank', 'noopener,noreferrer')}
              >
                手动下载
              </Button>
            )}
          </>
        ) : desktop ? (
          <>
            <Button
              size="sm"
              variant="primary"
              icon={<Download />}
              loading={busy}
              onClick={() => void handleOneClickUpdate()}
            >
              一键更新
            </Button>
            <Button size="sm" variant="ghost" onClick={handleDismiss}>
              稍后提醒
            </Button>
          </>
        ) : (
          <>
            <Button
              size="sm"
              variant="primary"
              icon={<ExternalLink />}
              onClick={() => {
                if (openUrl) window.open(openUrl, '_blank', 'noopener,noreferrer')
              }}
            >
              查看更新
            </Button>
            <Button size="sm" variant="ghost" onClick={handleDismiss}>
              稍后提醒
            </Button>
          </>
        )}
      </div>
    </aside>
  )
}
