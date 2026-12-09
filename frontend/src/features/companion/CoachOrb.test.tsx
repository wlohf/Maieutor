import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { TooltipProvider } from '../../ui'
import { useRightRailObstruction, useShell } from '../../app/shell/shellStore'
import { setApiSessionUser } from '../../services/sessionScope'
import type { UserNotification } from '../../services/notificationApi'
import { CoachOrb, orbBox, snapPosition } from './CoachOrb'
import { useCompanion } from './companionStore'

const coach = vi.hoisted(() => ({
  getCoachPreferences: vi.fn(),
  listCoachInsights: vi.fn(),
  markCoachInsightShown: vi.fn(),
  respondToCoachInsight: vi.fn(),
  startCoachNudgeAction: vi.fn(), recordCoachNudgeFeedback: vi.fn(), markCoachNudgeShown: vi.fn(),
}))
const notes = vi.hoisted(() => ({ getNotificationUnreadCount: vi.fn(), listNotifications: vi.fn(), markNotificationRead: vi.fn() }))
const auth = vi.hoisted(() => ({ user: { id: 7, created_at: '2026-01-01 08:00:00' } as { id: number; created_at: string } | null }))
vi.mock('../../services/coachApi', () => coach)
vi.mock('../../services/notificationApi', () => notes)
vi.mock('../../stores/authStore', () => ({ useAuthStore: (sel: (st: typeof auth) => unknown) => sel(auth) }))
vi.mock('./QuickChat', () => ({
  QuickChat: ({ onClose }: { onClose: () => void }) => {
    const context = useCompanion(st => st.context)
    return <section role="dialog" data-coach-orb-panel="true" aria-label="和教练聊天">{context}<button type="button" onClick={onClose}>收起聊天</button></section>
  },
}))
vi.mock('./CoachSidePanel', () => ({
  CoachSidePanel: ({ onClose, conversationId }: { onClose: () => void; conversationId: number | null }) => (
    <section role="dialog" data-coach-orb-panel="true" aria-label="临时追问" data-conv={conversationId ?? 'none'}>
      <button type="button" onClick={onClose}>收起追问</button>
    </section>
  ),
}))

const VP = { w: 1440, h: 900 }
let root: Root
let host: HTMLDivElement
let client: QueryClient
let feed: UserNotification[]

const coachItem = (patch: Partial<UserNotification> = {}): UserNotification => ({
  id: 1, kind: 'coach', priority: 'high', title: '该复习「极限」了', body: '已经三天没碰。', route: '/review',
  action_label: '开始复习', source_type: 'coach_nudge', source_id: 'cn_feed', created_at: new Date().toISOString(), read: false, ...patch,
})
function Where() {
  const location = useLocation()
  return <output data-location>{location.pathname}{location.search}</output>
}
const settle = () => act(async () => { await new Promise(r => setTimeout(r, 0)) })
async function render(path = '/today') {
  await act(async () => root.render(
    <QueryClientProvider client={client}><MemoryRouter initialEntries={[path]}><TooltipProvider>
      <CoachOrb ready /><Where />
    </TooltipProvider></MemoryRouter></QueryClientProvider>,
  ))
  await settle(); await settle()
}
const orb = () => host.querySelector<HTMLButtonElement>('button[aria-expanded]')
const location = () => host.querySelector('[data-location]')?.textContent
function button(text: string) {
  const found = [...host.querySelectorAll('button')].find(b => b.textContent?.trim() === text)
  expect(found, text).toBeDefined()
  return found!
}
const click = async (el: HTMLElement) => { await act(async () => el.click()); await settle() }

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  Object.assign(window, { innerWidth: VP.w, innerHeight: VP.h })
  localStorage.clear()
  auth.user = { id: 7, created_at: '2026-01-01 08:00:00' }
  setApiSessionUser(7)
  useShell.setState({ immersive: false, asideOpen: false, rightRailCount: 0 })
  useCompanion.setState({ enabled: true, open: false, mode: 'quick', sideThreadId: null, speech: null, queue: [], context: null, userId: null, said: [], position: { side: 'right', y: 0.84 }, orbName: null, orbAvatarUrl: null, orbStyle: 'lantern' })
  feed = []
  notes.markNotificationRead.mockReset().mockResolvedValue({ ok: true, unread_count: 0 })
  notes.getNotificationUnreadCount.mockImplementation(async () => feed.filter(n => !n.read).length)
  notes.listNotifications.mockImplementation(async () => ({ items: feed, has_more: false, unread_count: feed.length }))
  Object.values(coach).forEach(fn => fn.mockReset())
  coach.getCoachPreferences.mockResolvedValue({ orb_name: null, orb_avatar_url: null, orb_style: 'lantern' })
  coach.listCoachInsights.mockResolvedValue(null)
  coach.markCoachInsightShown.mockResolvedValue(true)
  coach.respondToCoachInsight.mockResolvedValue({ ok: true, id: 'ci_1', status: 'discussed', conversation_id: 55 })
  coach.recordCoachNudgeFeedback.mockResolvedValue({ ok: true })
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  host = document.createElement('div'); document.body.append(host); root = createRoot(host)
})
afterEach(() => {
  act(() => root.unmount()); host.remove(); client.clear(); setApiSessionUser(null); vi.restoreAllMocks()
})

it('places docked or freely positioned orbs and snaps only near viewport edges on desktop', () => {
  expect(orbBox({ side: 'right', y: 1 }, VP)).toMatchObject({ left: 1440 - 56, top: 900 - 56 - 20, size: 56 })
  expect(orbBox({ side: 'left', y: 0 }, VP)).toMatchObject({ left: 0, top: 20 })
  expect(orbBox({ side: 'left', x: 0.5, y: 0.5 }, VP)).toMatchObject({ left: Math.round(0.5 * (1440 - 56)) })
  // Near left/right edge (<= 36px) snaps to half-hidden dock (x: undefined)
  expect(snapPosition(20, 450, VP)).toEqual({ side: 'left', y: (450 - 20) / (824 - 20) })
  expect(snapPosition(1360, 5000, VP)).toEqual({ side: 'right', y: 1 })
  // Interior drop keeps free x-ratio on desktop
  expect(snapPosition(300, 450, VP)).toEqual({
    side: 'left',
    x: 300 / (1440 - 56),
    y: (450 - 20) / (824 - 20),
  })
  expect(snapPosition(1000, 5000, VP)).toEqual({
    side: 'right',
    x: 1000 / (1440 - 56),
    y: 1,
  })
  // Narrow mobile stays side-snapped with margin for ergonomics
  expect(orbBox({ side: 'right', y: 1 }, { w: 390, h: 844 })).toMatchObject({ size: 48, narrow: true, left: 390 - 48 - 16 })
  expect(snapPosition(180, 400, { w: 390, h: 844 })).toEqual({ side: 'right', y: (400 - 16) / (780 - 16) })
})

it('shows the redesigned study lantern companion half-hidden at the right edge by default and opens quick chat on click', async () => {
  await render()
  expect(orb()?.getAttribute('aria-label')).toBe('和教练聊天')
  expect(orb()?.getAttribute('data-orb-style')).toBe('lantern')
  expect(orb()?.dataset.peeking).toBe('right')
  expect(orb()?.querySelector('svg')).not.toBeNull()
  await click(orb()!)
  expect(orb()?.dataset.peeking).toBeUndefined()
  expect(host.querySelector('[role="dialog"][aria-label="和教练聊天"]')).not.toBeNull()
  await click(button('收起聊天'))
  expect(host.querySelector('[role="dialog"]')).toBeNull()
  expect(orb()?.dataset.peeking).toBe('right')
})

it.each([['/', '教练对话页', 'none'], ['/conversations/3', '对话详情', '3']])('stays loaded on %s (%s) and opens fused side-thread panel on click', async (path, _label, expectedConv) => {
  await render(path)
  expect(orb()).not.toBeNull()
  await click(orb()!)
  const dialog = host.querySelector('[role="dialog"][aria-label="临时追问"]')
  expect(dialog).not.toBeNull()
  expect(dialog?.getAttribute('data-conv')).toBe(expectedConv)
  // Clicking outside the panel collapses the orb automatically
  await act(async () => {
    document.body.dispatchEvent(new Event('pointerdown', { bubbles: true }))
  })
  expect(host.querySelector('[role="dialog"]')).toBeNull()
})

it('hides in immersive mode and when switched off', async () => {
  useShell.setState({ immersive: true })
  await render()
  expect(orb()).toBeNull()
  await act(async () => { useShell.setState({ immersive: false }); useCompanion.getState().setEnabled(false) })
  expect(orb()).toBeNull()
  expect(localStorage.getItem('mx_orb_enabled')).toBe('false')
})

it('wears a dot while the bell has unread notifications', async () => {
  feed = [coachItem({ priority: 'normal' })]
  await render()
  expect(orb()?.getAttribute('aria-label')).toBe('和教练聊天（1 条未读通知）')
})

it('says an important server-created coach nudge once, and only that kind', async () => {
  feed = [coachItem({ id: 2, priority: 'normal', source_id: 'cn_quiet', title: '普通建议' }), coachItem()]
  await render()
  expect(host.querySelector('[role="status"]')?.textContent).toContain('该复习「极限」了')
  expect(coach.markCoachNudgeShown).toHaveBeenCalledWith('cn_feed')
  expect(JSON.parse(localStorage.getItem('mx_orb_said:7')!)).toEqual(['cn_feed'])

  await click(host.querySelector<HTMLButtonElement>('[role="status"] button[aria-label="收起"]')!)
  await act(async () => { await client.invalidateQueries({ queryKey: ['notifications'] }) })
  await settle()
  expect(host.querySelector('[role="status"]')).toBeNull() // never repeated
  expect(coach.markCoachNudgeShown).toHaveBeenCalledTimes(1)
})

it('keeps a new account’s first week quiet even for important nudges', async () => {
  auth.user = { id: 7, created_at: new Date(Date.now() - 2 * 86_400_000).toISOString() }
  feed = [coachItem()]
  await render()
  expect(host.querySelector('[role="status"]')).toBeNull()
})

it('queues back-to-back important nudges instead of overwriting the current bubble', async () => {
  await render()
  await act(async () => {
    useCompanion.getState().say({ kind: 'coach', nudgeId: 'cn_a', title: '第一条', body: '', route: null, actionLabel: null })
    useCompanion.getState().say({ kind: 'coach', nudgeId: 'cn_b', title: '第二条', body: '', route: null, actionLabel: null })
  })
  expect(host.querySelector('[role="status"]')?.textContent).toContain('第一条')
  expect(useCompanion.getState().queue).toMatchObject([{ nudgeId: 'cn_b' }])
  await click(host.querySelector<HTMLButtonElement>('[role="status"] button[aria-label="收起"]')!)
  expect(host.querySelector('[role="status"]')?.textContent).toContain('第二条')
  expect(useCompanion.getState().queue).toEqual([])
  expect(useCompanion.getState().said.slice(0, 2)).toEqual(['cn_b', 'cn_a'])
})

it('holds queued nudges while quick chat is open and resumes them when chat closes', async () => {
  await render()
  await act(async () => {
    useCompanion.getState().say({ kind: 'coach', nudgeId: 'cn_chat_a', title: '当前提醒', body: '', route: null, actionLabel: null })
    useCompanion.getState().say({ kind: 'coach', nudgeId: 'cn_chat_b', title: '排队提醒', body: '', route: null, actionLabel: null })
  })
  await click(button('问问教练'))
  expect(host.querySelector('[role="dialog"]')?.textContent).toContain('当前提醒')
  expect(host.querySelector('[role="status"]')).toBeNull()
  await click(button('收起聊天'))
  expect(host.querySelector('[role="status"]')?.textContent).toContain('排队提醒')
})

it('places the speech bubble to the left of a right-docked companion without covering it even on narrow screens', async () => {
  Object.assign(window, { innerWidth: 390, innerHeight: 844 })
  await render()
  await act(async () => useCompanion.getState().say({ kind: 'coach', nudgeId: 'cn_mobile', title: '手机提醒', body: '不会跑出屏幕', route: null, actionLabel: null }))
  const bubble = host.querySelector<HTMLElement>('[role="status"]')!
  expect(bubble.dataset.side).toBe('right')
  // Docked right at left = 390 - 48 - 16 = 326, bubble right offset clears companion + gap
  expect(parseInt(bubble.style.right, 10)).toBeGreaterThanOrEqual(48 + 16 + 10)
  expect(parseInt(bubble.style.maxWidth, 10)).toBeLessThanOrEqual(390 - 48 - 16 - 16)
})

it('syncs orb position when another tab moves it', async () => {
  await render()
  await act(async () => window.dispatchEvent(new StorageEvent('storage', {
    key: 'mx_orb_position', newValue: JSON.stringify({ side: 'left', y: 0.25 }),
  })))
  expect(useCompanion.getState().position).toEqual({ side: 'left', y: 0.25 })
  expect(orb()!.style.left).toBe('0px')
  expect(orb()?.dataset.peeking).toBe('left')

  await act(async () => window.dispatchEvent(new StorageEvent('storage', {
    key: 'mx_orb_position', newValue: JSON.stringify({ side: 'right', x: 0.65, y: 0.4 }),
  })))
  expect(useCompanion.getState().position).toEqual({ side: 'right', x: 0.65, y: 0.4 })
  expect(orb()?.dataset.peeking).toBeUndefined()
})

it('starts the suggested action from the bubble, carrying the attempt into the page', async () => {
  coach.startCoachNudgeAction.mockResolvedValue({ nudge: { id: 'cn_1', route: '/review' }, attempt: { id: 'att_9' } })
  await render()
  await act(async () => { useCompanion.getState().say({ kind: 'coach', nudgeId: 'cn_1', title: '先复习三张卡', body: '', route: '/review', actionLabel: '开始复习' }) })
  expect(orb()?.dataset.state).toBe('speaking')
  await click(button('开始复习'))
  expect(coach.startCoachNudgeAction).toHaveBeenCalledWith('cn_1')
  expect(location()).toBe('/review?coach_attempt=att_9&coach_nudge=cn_1')
  expect(useCompanion.getState().speech).toBeNull()
})

it('records 稍后 / 太打扰 as feedback via the compact nudge overflow menu', async () => {
  const selectFeedback = async (label: string) => {
    const trigger = host.querySelector<HTMLButtonElement>('[role="status"] button[aria-label="更多反馈"]')!
    expect(trigger).not.toBeNull()
    await act(async () => {
      trigger.focus()
      trigger.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true, cancelable: true }))
    })
    const item = [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')].find(el => el.textContent?.trim() === label)
    expect(item, label).toBeDefined()
    await click(item!)
  }
  await render()
  await act(async () => { useCompanion.getState().say({ kind: 'coach', nudgeId: 'cn_2', title: 'A', body: '', route: null, actionLabel: null }) })
  await selectFeedback('太打扰')
  expect(coach.recordCoachNudgeFeedback).toHaveBeenCalledWith('cn_2', { outcome: 'too_disruptive' })
  await act(async () => { useCompanion.getState().say({ kind: 'coach', nudgeId: 'cn_3', title: 'B', body: '', route: null, actionLabel: null }) })
  await selectFeedback('稍后')
  expect(coach.recordCoachNudgeFeedback).toHaveBeenCalledWith('cn_3', { outcome: 'later' })
})

it('opens the chat about the nudge when asked', async () => {
  await render()
  await act(async () => { useCompanion.getState().say({ kind: 'coach', nudgeId: 'cn_4', title: '补一补「链式法则」', body: '', route: null, actionLabel: null }) })
  await click(button('问问教练'))
  expect(host.querySelector('[role="dialog"]')?.textContent).toContain('补一补「链式法则」')
})

it('opens the review route and reads the real notification without calling a coach nudge', async () => {
  await render()
  await act(async () => useCompanion.getState().say({
    kind: 'review', notificationId: 42, expiresAt: Date.now() + 10_000,
    title: '还有两项复习', body: '', route: '/review', actionLabel: '去复习',
  }, 7))
  expect(host.querySelector('[role="status"]')?.textContent).toContain('还有两项复习')
  await click(button('去复习'))
  expect(location()).toBe('/review')
  expect(notes.markNotificationRead).toHaveBeenCalledWith(42, expect.objectContaining({ userId: 7 }))
  expect(coach.startCoachNudgeAction).not.toHaveBeenCalled()
  expect(coach.markCoachNudgeShown).not.toHaveBeenCalled()
})

it('does not spend the reading time or mark a nudge shown while the window is hidden', async () => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
  feed = [coachItem()]
  await render()
  vi.useFakeTimers()
  try {
    await act(async () => vi.advanceTimersByTimeAsync(20_000))
    expect(host.querySelector('[role="status"]')).toBeNull()
    expect(coach.markCoachNudgeShown).not.toHaveBeenCalled()
    visibility.mockReturnValue('visible')
    await act(async () => document.dispatchEvent(new Event('visibilitychange')))
    expect(host.querySelector('[role="status"]')?.textContent).toContain('该复习「极限」了')
    expect(coach.markCoachNudgeShown).toHaveBeenCalledTimes(1)
  } finally { vi.useRealTimers() }
})

it('supports free dragging into the interior and snaps back to half-hidden dock near left or right edge', async () => {
  await render()
  const el = orb()!
  el.setPointerCapture = () => {}
  const pointer = (type: string, x: number, y: number) => act(async () => {
    el.dispatchEvent(new PointerEvent(type, { bubbles: true, clientX: x, clientY: y, button: 0, pointerId: 1 }))
  })
  // Default docked right position peeks half-hidden
  expect(el.dataset.peeking).toBe('right')

  // Drag into interior: stores free x ratio, disables edge peeking, and is not a click
  await pointer('pointerdown', 1400, 700)
  await pointer('pointermove', 600, 400)
  await pointer('pointerup', 600, 400)
  await click(el)
  expect(host.querySelector('[role="dialog"]')).toBeNull()
  const interiorPos = useCompanion.getState().position
  expect(interiorPos.x).toBeGreaterThan(0.1)
  expect(interiorPos.x).toBeLessThan(0.9)
  expect(JSON.parse(localStorage.getItem('mx_orb_position')!).x).toBeCloseTo(interiorPos.x!, 4)
  expect(orb()?.dataset.peeking).toBeUndefined()

  // Drag near left edge -> snaps to left half-hidden dock (x: undefined)
  await pointer('pointerdown', 600, 400)
  await pointer('pointermove', 5, 400)
  await pointer('pointerup', 5, 400)
  expect(useCompanion.getState().position.side).toBe('left')
  expect(useCompanion.getState().position.x).toBeUndefined()
  expect(JSON.parse(localStorage.getItem('mx_orb_position')!).x).toBeUndefined()
  expect(orb()!.style.left).toBe('0px')
  expect(orb()?.dataset.peeking).toBe('left')

  // Drag near right edge -> snaps back to right half-hidden dock (x: undefined)
  await pointer('pointerdown', 10, 400)
  await pointer('pointermove', 1420, 400)
  await pointer('pointerup', 1420, 400)
  expect(useCompanion.getState().position.side).toBe('right')
  expect(useCompanion.getState().position.x).toBeUndefined()
  expect(orb()!.style.left).toBe(`${1440 - 56}px`)
  expect(orb()?.dataset.peeking).toBe('right')
})

it('suppresses click even after a brief drag within the same render frame', async () => {
  await render()
  const el = orb()!
  el.setPointerCapture = () => {}
  await act(async () => {
    el.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, clientX: 1390, clientY: 850, button: 0, pointerId: 1 }))
    el.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, clientX: 1378, clientY: 842, button: 0, pointerId: 1 }))
    el.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, clientX: 1378, clientY: 842, button: 0, pointerId: 1 }))
    el.click()
  })
  await settle()
  expect(host.querySelector('[role="dialog"]')).toBeNull()
})

it('applies custom orb name, uploaded avatar image, and dynamic style from preferences', async () => {
  coach.getCoachPreferences.mockResolvedValue({
    orb_name: '小启',
    orb_avatar_url: '/api/uploads/images/7/avatar.png',
    orb_style: 'aurora',
  })
  await render()
  expect(orb()?.getAttribute('aria-label')).toBe('和小启聊天')
  expect(orb()?.getAttribute('data-orb-style')).toBe('aurora')
  expect(orb()?.getAttribute('data-custom-avatar')).toBe('true')
  const img = orb()?.querySelector('img')
  expect(img?.getAttribute('src')).toContain('/api/uploads/images/7/avatar.png')
  expect(orb()?.textContent).toContain('小启')
  await act(async () => {
    useCompanion.getState().say({ kind: 'coach', nudgeId: 'cn_custom', title: '复习时间到了', body: '', route: null, actionLabel: null })
  })
  expect(host.querySelector('[role="status"]')?.textContent).toContain('小启')
  expect(host.querySelector('[role="status"]')?.textContent).toContain('问问小启')
})

it('tucks to peeking mode when a right rail or aside obstructs a freely placed right-side orb', async () => {
  function RailProbe({ active }: { active: boolean }) {
    useRightRailObstruction(active)
    return null
  }
  const renderWithRail = async (active: boolean) => {
    await act(async () => root.render(
      <QueryClientProvider client={client}><MemoryRouter initialEntries={['/today']}><TooltipProvider>
        <RailProbe active={active} />
        <CoachOrb ready />
      </TooltipProvider></MemoryRouter></QueryClientProvider>,
    ))
    await settle()
  }

  // Place freely on the right half (no edge peeking by itself)
  useCompanion.getState().setPosition({ side: 'right', x: 0.72, y: 0.5 })
  await renderWithRail(false)
  expect(orb()?.dataset.peeking).toBeUndefined()

  await renderWithRail(true)
  expect(useShell.getState().rightRailCount).toBe(1)
  expect(orb()?.dataset.peeking).toBe('right')

  // Speaking or opening chat brings the orb back out.
  await act(async () => {
    useCompanion.getState().say({ kind: 'coach', nudgeId: 'cn_peek', title: '提醒', body: '', route: null, actionLabel: null })
  })
  expect(orb()?.dataset.peeking).toBeUndefined()
  await act(async () => useCompanion.getState().hush())
  expect(orb()?.dataset.peeking).toBe('right')

  // Left-side freely positioned orb never peeks on right-rail obstruction.
  await act(async () => useCompanion.getState().setPosition({ side: 'left', x: 0.25, y: 0.5 }))
  expect(orb()?.dataset.peeking).toBeUndefined()
  await act(async () => useCompanion.getState().setPosition({ side: 'right', x: 0.72, y: 0.5 }))
  expect(orb()?.dataset.peeking).toBe('right')

  // Releasing obstruction restores normal state; cleanup is idempotent & clamped >= 0.
  await renderWithRail(false)
  expect(useShell.getState().rightRailCount).toBe(0)
  expect(orb()?.dataset.peeking).toBeUndefined()

  const release = useShell.getState().registerRightRail()
  expect(useShell.getState().rightRailCount).toBe(1)
  release()
  release()
  expect(useShell.getState().rightRailCount).toBe(0)

  // asideOpen also triggers peeking.
  await act(async () => useShell.setState({ asideOpen: true }))
  expect(orb()?.dataset.peeking).toBe('right')
})

it('whispers unseen orb_whisper metacognitive insights gently and launches GROW dialogue on quick reply', async () => {
  coach.listCoachInsights.mockResolvedValue({
    items: [
      {
        id: 'ci_silent_only',
        pattern_type: 'rhythm_mismatch',
        pattern_label: '节奏偏移',
        severity: 'gentle',
        title: '仅看板展示',
        observation: '不应弹窗',
        reflection_question: '安静放看板',
        quick_replies: [],
        evidence_refs: [],
        delivery_mode: 'silent_board',
        status: 'pending',
        created_at: new Date().toISOString(),
      },
      {
        id: 'ci_whisper_1',
        pattern_type: 'hint_dependency',
        pattern_label: '提示依赖',
        severity: 'high',
        title: '连续 3 题都在看过提示后才作答',
        observation: '最近三次变式题都先点了提示。',
        reflection_question: '下一次遇到卡壳时，你愿意先停 30 秒写下自己的第一直觉吗？',
        quick_replies: ['愿意先试 30 秒', '想聊聊我为什么总想看提示'],
        evidence_refs: [],
        delivery_mode: 'orb_whisper',
        status: 'pending',
        created_at: new Date().toISOString(),
      },
    ],
  })
  coach.respondToCoachInsight.mockResolvedValue({
    ok: true,
    id: 'ci_whisper_1',
    status: 'discussed',
    conversation_id: 77,
    route: '/conversations/77',
  })

  let path = ''
  function PathProbe() {
    const loc = useLocation()
    path = `${loc.pathname}${loc.search}`
    return null
  }
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/materials']}>
          <TooltipProvider>
            <CoachOrb ready />
            <PathProbe />
          </TooltipProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    )
  })
  await act(async () => { await new Promise(r => setTimeout(r, 30)) })

  expect(host.textContent).toContain('提示依赖')
  expect(host.textContent).toContain('连续 3 题都在看过提示后才作答')
  expect(host.textContent).toContain('愿意先试 30 秒')
  expect(host.textContent).not.toContain('仅看板展示')
  expect(coach.markCoachInsightShown).toHaveBeenCalledWith('ci_whisper_1')

  const quickBtn = Array.from(host.querySelectorAll('button')).find(b => b.textContent?.trim() === '愿意先试 30 秒')!
  await act(async () => { quickBtn.click() })
  await act(async () => { await new Promise(r => setTimeout(r, 20)) })

  expect(coach.respondToCoachInsight).toHaveBeenCalledWith('ci_whisper_1', {
    action: 'discuss',
    reply_text: '愿意先试 30 秒',
  })
  expect(path).toBe('/conversations/77')
})
