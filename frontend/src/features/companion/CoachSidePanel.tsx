import { type CSSProperties } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useLocation, useNavigate } from 'react-router-dom'
import { SlidersHorizontal, X } from 'lucide-react'
import { IconButton, toast } from '../../ui'
import { useShell } from '../../app/shell/shellStore'
import { createSideThread, listSideThreads, type SideThreadItem } from '../../services/sideThreadsApi'
import { SideThreadDrawer } from '../coach/SideThreadDrawer'
import { syncEngine } from '../../sync/SyncEngine'
import { useCompanion } from './companionStore'
import { CompanionArtwork } from './CompanionArtwork'
import s from './companion.module.css'

export function CoachSidePanel({
  conversationId,
  style,
  showQuickSwitch,
  onSwitchToQuick,
  onClose,
}: {
  conversationId: number | null
  style?: CSSProperties
  showQuickSwitch?: boolean
  onSwitchToQuick?: () => void
  onClose: () => void
}) {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const location = useLocation()
  const sideThreadId = useCompanion(st => st.sideThreadId)
  const setSideThreadId = useCompanion(st => st.setSideThreadId)
  const orbName = useCompanion(st => st.orbName)
  const orbAvatarUrl = useCompanion(st => st.orbAvatarUrl)
  const orbStyle = useCompanion(st => st.orbStyle)
  const cacheKey = ['side-threads', 'all'] as const

  const query = useQuery({
    queryKey: cacheKey,
    queryFn: () => listSideThreads({ limit: 50 }),
    staleTime: 20_000,
  })
  const allThreads = query.data ?? []
  const threads = conversationId != null
    ? [
      ...allThreads.filter(t => t.conversation_id === conversationId),
      ...allThreads.filter(t => t.conversation_id !== conversationId),
    ]
    : allThreads
  const active =
    (sideThreadId != null ? threads.find(t => t.id === sideThreadId) ?? null : null) ??
    threads.find(t => t.status !== 'parked') ??
    null

  const createQuick = async (term: string) => {
    const clean = term.trim().slice(0, 120)
    if (!clean) return
    try {
      const created = await createSideThread({
        term: clean,
        conversation_id: conversationId,
        inject_main_context: true,
      })
      qc.setQueryData<SideThreadItem[]>(cacheKey, prev => [created, ...(prev ?? [])])
      void qc.invalidateQueries({ queryKey: ['side-threads'] })
      setSideThreadId(created.id)
    } catch {
      toast.error('无法发起临时追问，请稍后重试')
    }
  }

  return (
    <section
      className={s.panel}
      data-coach-orb-panel="true"
      style={style}
      role="dialog"
      aria-label="临时追问"
      onKeyDown={e => {
        if (e.key === 'Escape' && !e.defaultPrevented) {
          e.preventDefault()
          onClose()
        }
      }}
    >
      <header className={s.panelHead}>
        <CompanionArtwork
          style={orbStyle}
          avatarUrl={orbAvatarUrl}
          displayName={orbName}
          size="mini"
        />
        <div className={s.modeTabs} role="tablist" aria-label="教练球模式">
          {showQuickSwitch && onSwitchToQuick && (
            <button
              type="button"
              role="tab"
              aria-selected={false}
              className={s.modeTab}
              onClick={onSwitchToQuick}
            >
              随手问
            </button>
          )}
          <button
            type="button"
            role="tab"
            aria-selected={true}
            className={s.modeTab}
            data-active="true"
          >
            临时追问
          </button>
        </div>
        <span style={{ flex: 1 }} />
        <IconButton
          label="自定义教练球"
          size="sm"
          onClick={() => {
            onClose()
            useShell.getState().openSettings('coach')
          }}
        >
          <SlidersHorizontal />
        </IconButton>
        <IconButton label="收起" size="sm" onClick={onClose}>
          <X />
        </IconButton>
      </header>

      <SideThreadDrawer
        open
        embedded
        active={active}
        onReturn={route => {
          onClose()
          setSideThreadId(null)
          if (!route) return
          const dest = new URL(route, window.location.origin)
          if (dest.pathname === location.pathname) {
            if (dest.pathname === '/materials' && new URLSearchParams(location.search).get('id') === dest.searchParams.get('id')) return
            if (dest.pathname.startsWith('/conversations/')) {
              const id = Number(dest.searchParams.get('highlight_msg'))
              if (id) document.querySelector(`[data-message-id="${id}"]`)?.scrollIntoView({ block: 'center' })
              return
            }
          }
          navigate(route)
        }}
        threads={threads}
        onSelect={thread => setSideThreadId(thread.id)}
        onCreateQuick={createQuick}
        onUpdated={next => {
          setSideThreadId(next.id)
          qc.setQueryData<SideThreadItem[]>(cacheKey, prev =>
            (prev ?? []).some(t => t.id === next.id)
              ? (prev ?? []).map(t => (t.id === next.id ? next : t))
              : [next, ...(prev ?? [])],
          )
          void qc.invalidateQueries({ queryKey: ['side-threads'] })
        }}
        onDeleted={id => {
          const remaining = allThreads.filter(t => t.id !== id)
          qc.setQueryData<SideThreadItem[]>(cacheKey, remaining)
          void qc.invalidateQueries({ queryKey: ['side-threads'] })
          setSideThreadId(remaining[0]?.id ?? null)
        }}
        onClose={onClose}
        onAnkiCreated={() => {
          void syncEngine.syncAll()
          void qc.invalidateQueries({ queryKey: ['side-threads', 'pending-anki'] })
        }}
      />
    </section>
  )
}
