import { useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode, type RefObject } from 'react'
import { ListTree } from 'lucide-react'
import type { OutlineEntry } from '../features/materials/materialModel'
import { IconButton, Popover } from './index'
import s from './readingChrome.module.css'

export function useOutlineScrollSpy({
  items,
  scrollRoot,
  offsetPx = 96,
}: {
  items: OutlineEntry[]
  scrollRoot: RefObject<HTMLDivElement | null>
  offsetPx?: number
}) {
  const [active, setActive] = useState(0)
  const [progressPct, setProgressPct] = useState(0)

  const headingToOutlineIndex = useMemo(() => {
    const map = new Map<number, number>()
    items.forEach((item, idx) => {
      if (item.headingIndex !== null) map.set(item.headingIndex, idx)
    })
    return map
  }, [items])

  useEffect(() => {
    const root = scrollRoot.current
    if (!root) return
    let raf = 0
    const sync = () => {
      raf = 0
      const maxScroll = Math.max(0, root.scrollHeight - root.clientHeight)
      const pct = maxScroll > 0 ? Math.min(100, Math.max(0, Math.round((root.scrollTop / maxScroll) * 100))) : 0
      setProgressPct(prev => (prev === pct ? prev : pct))

      if (items.length === 0) return
      const hs = root.querySelectorAll<HTMLElement>('h1[id], h2[id], h3[id], h4[id]')
      let currentHeading = -1
      const top = root.getBoundingClientRect().top + offsetPx
      hs.forEach((h, i) => {
        if (h.getBoundingClientRect().top <= top) currentHeading = i
      })
      if (currentHeading >= 0) {
        const mapped = headingToOutlineIndex.get(currentHeading)
        if (mapped !== undefined) setActive(prev => (prev === mapped ? prev : mapped))
      } else {
        setActive(prev => (prev === 0 ? prev : 0))
      }
    }
    const onScroll = () => {
      if (raf) return
      raf = window.requestAnimationFrame(sync)
    }
    root.addEventListener('scroll', onScroll, { passive: true })
    sync()
    return () => {
      root.removeEventListener('scroll', onScroll)
      if (raf) window.cancelAnimationFrame(raf)
    }
  }, [scrollRoot, items, headingToOutlineIndex, offsetPx])

  return { active, setActive, progressPct }
}

function OutlineEntriesList({
  items,
  active,
  onSelect,
}: {
  items: OutlineEntry[]
  active: number
  onSelect: (index: number) => void
}) {
  const minLevel = useMemo(() => (items.length ? Math.min(...items.map(i => i.level)) : 1), [items])
  const activeBtnRef = useRef<HTMLButtonElement | null>(null)

  useEffect(() => {
    activeBtnRef.current?.scrollIntoView?.({ block: 'nearest' })
  }, [active])

  return (
    <ol className={s.outlineList}>
      {items.map((it, i) => {
        const depth = Math.max(0, it.level - minLevel)
        const isActive = i === active
        return (
          <li key={`${it.line}-${i}`}>
            <button
              ref={isActive ? activeBtnRef : undefined}
              type="button"
              className={s.outlineItem}
              data-depth={depth}
              data-active={isActive || undefined}
              style={{ '--indent': depth } as CSSProperties}
              onClick={() => onSelect(i)}
            >
              {it.text}
            </button>
          </li>
        )
      })}
    </ol>
  )
}

export function DocumentOutlineRail({
  items,
  active,
  progressPct,
  onSelect,
  footerCard,
  className,
}: {
  items: OutlineEntry[]
  active: number
  progressPct?: number
  onSelect: (entry: OutlineEntry, index: number) => void
  footerCard?: ReactNode
  className?: string
}) {
  return (
    <aside className={className ? `${s.outlineRail} ${className}` : s.outlineRail} aria-label="目录">
      <nav className={s.outlineCard} aria-label="文档目录">
        <div className={s.outlineHead}>
          <p className={s.outlineTitle}>
            <ListTree strokeWidth={1.6} aria-hidden />
            <span>目录</span>
          </p>
          {typeof progressPct === 'number' && (
            <span className={s.outlinePct}>{progressPct}%</span>
          )}
        </div>
        <OutlineEntriesList
          items={items}
          active={active}
          onSelect={idx => {
            const entry = items[idx]
            if (entry) onSelect(entry, idx)
          }}
        />
      </nav>
      {footerCard}
    </aside>
  )
}

export function CompactOutlinePopover({
  items,
  active,
  progressPct,
  onSelect,
  className,
}: {
  items: OutlineEntry[]
  active: number
  progressPct?: number
  onSelect: (entry: OutlineEntry, index: number) => void
  className?: string
}) {
  const [open, setOpen] = useState(false)
  if (items.length < 2) return null

  return (
    <Popover
      open={open}
      onOpenChange={setOpen}
      align="end"
      width={284}
      trigger={
        <IconButton
          label="文档目录"
          title="文档目录"
          size="sm"
          className={className}
          noTooltip
        >
          <ListTree strokeWidth={1.5} />
        </IconButton>
      }
    >
      <div className={s.compactOutlineBody}>
        <div className={s.outlineHead}>
          <p className={s.outlineTitle}>
            <ListTree strokeWidth={1.6} aria-hidden />
            <span>目录</span>
          </p>
          {typeof progressPct === 'number' && (
            <span className={s.outlinePct}>{progressPct}%</span>
          )}
        </div>
        <OutlineEntriesList
          items={items}
          active={active}
          onSelect={idx => {
            const entry = items[idx]
            if (entry) {
              onSelect(entry, idx)
              setOpen(false)
            }
          }}
        />
      </div>
    </Popover>
  )
}
