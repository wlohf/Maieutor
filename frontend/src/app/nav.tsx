import type { ReactNode } from 'react'
import { tr } from '../i18n'
import {
  BookOpenCheck,
  Brain,
  CalendarRange,
  ChartNoAxesColumn,
  CircleX,
  Compass,
  FileText,
  Grid3x3,
  Layers,
  Library,
  Lightbulb,
  MessageSquareText,
  Route,
  NotebookPen,
  Sunrise,
  Target,
  Timer,
  Waypoints,
} from 'lucide-react'

/*
 * Navigation model: primary shortcuts for daily work plus topic hubs.
 *   今天 · 教练对话 · 番茄钟               — direct everyday actions
 *   复习  到期复习 · 错题本 · 记忆卡
 *   资料  资料库 · 笔记
 *   计划  学习计划 · 目标
 *   洞察  学习报告 · 掌握度 · 知识图谱 · 长期记忆
 * Each hub is a set of tabs over the existing pages, so every route the
 * backend deep-links to (/review, /goals, /pomodoro …) keeps working as is.
 */

export type BadgeKey = 'reviewDue' | 'memoryPending'

export interface HubTab {
  path: string
  label: string
  icon: ReactNode
  /** extra path prefixes that belong to this tab */
  match?: string[]
  keywords?: string
}

export interface NavEntry {
  key: string
  path: string
  label: string
  icon: ReactNode
  /** extra path prefixes that should mark this entry active */
  match?: string[]
  badgeKey?: BadgeKey
  /** pages grouped under this entry, shown as tabs in the top bar */
  tabs?: HubTab[]
  /** hidden from the sidebar until the learner has something to look at */
  needsData?: boolean
}

// Getters keep labels live without rebuilding these shared arrays. Explicit tr
// calls also prevent the build-time transform from freezing labels at import.
// Phase 4 T4.2: default sidebar shows 4 core entries (今天 / 学习 / 资料 / 复习);
// advanced tools live in HUB_NAV under the collapsible "更多工具" group.
export const PRIMARY_NAV: NavEntry[] = [
  { key: 'today', path: '/today', get label() { return tr('今天') }, icon: <Sunrise />, match: ['/dashboard', '/agent', '/intervention'] },
  { key: 'coach', path: '/', get label() { return tr('学习') }, icon: <MessageSquareText />, match: ['/conversations'] },
  {
    key: 'library', path: '/materials', get label() { return tr('资料') }, icon: <Library />,
    tabs: [
      { path: '/materials', get label() { return tr('资料库') }, icon: <Library />, keywords: 'material pdf 资料 上传' },
      { path: '/roadmap', get label() { return tr('学习路线') }, icon: <Route />, match: ['/progress'], keywords: 'roadmap 路线 进度' },
      { path: '/notes', get label() { return tr('笔记') }, icon: <FileText />, keywords: 'note 笔记 obsidian' },
    ],
  },
  {
    key: 'review', path: '/review', get label() { return tr('复习') }, icon: <BookOpenCheck />, badgeKey: 'reviewDue',
    tabs: [
      { path: '/review', get label() { return tr('到期复习') }, icon: <BookOpenCheck />, keywords: 'review 复习 回忆 变式' },
      { path: '/wrong-questions', get label() { return tr('错题本') }, icon: <CircleX />, keywords: 'wrong 错题' },
      { path: '/anki', get label() { return tr('记忆卡') }, icon: <Layers />, keywords: 'anki card 卡片' },
    ],
  },
]

export const HUB_NAV: NavEntry[] = [
  { key: 'focus', path: '/pomodoro', get label() { return tr('番茄钟') }, icon: <Timer /> },
  {
    key: 'plan', path: '/plans', get label() { return tr('计划') }, icon: <CalendarRange />,
    tabs: [
      { path: '/plans', get label() { return tr('学习计划') }, icon: <CalendarRange />, keywords: 'plan 计划 日程' },
      { path: '/goals', get label() { return tr('目标') }, icon: <Target />, keywords: 'goal 目标 任务' },
    ],
  },
  {
    key: 'insight', path: '/eda', get label() { return tr('洞察') }, icon: <Lightbulb />, badgeKey: 'memoryPending',
    tabs: [
      { path: '/eda', get label() { return tr('学习报告') }, icon: <ChartNoAxesColumn />, match: ['/profile'], keywords: 'report 报告 画像' },
      { path: '/graph', get label() { return tr('知识星图') }, icon: <Waypoints />, match: ['/mastery', '/knowledge-lab'], keywords: 'graph mastery 图谱 掌握 关系 概念' },
      { path: '/memory', get label() { return tr('长期记忆') }, icon: <Brain />, keywords: 'memory 记忆 确认' },
    ],
  },
]

/** The sidebar shows these, in order. */
export const ALL_NAV: NavEntry[] = [...PRIMARY_NAV, ...HUB_NAV]

/** Every page the command palette can jump to: standalone entries plus each hub's tabs. */
export const PAGE_DESTINATIONS: Array<{ path: string; label: string; icon: ReactNode; keywords?: string }> = [
  ...ALL_NAV.flatMap(entry => (entry.tabs && entry.tabs.length > 0 ? entry.tabs : [entry])),
]

/** Secondary destinations reachable from pages and the command palette. */
export const EXTRA_DESTINATIONS: Array<{ path: string; label: string; icon: ReactNode; keywords?: string }> = [
  { path: '/roadmap?tab=materials', get label() { return tr('资料掌握谱') }, icon: <Grid3x3 />, keywords: 'mastery 掌握 章节 热图' },
  { path: '/agent', get label() { return tr('教练工作台') }, icon: <Compass />, keywords: 'agent 自主 建议 kernel' },
  { path: '/eda#profile', get label() { return tr('学习画像') }, icon: <ChartNoAxesColumn />, keywords: 'profile 画像 能力 薄弱' },
  { path: '/eda?tab=intervention', get label() { return tr('今天的状态检查') }, icon: <ChartNoAxesColumn />, keywords: 'intervention 干预 提醒 风险' },
  { path: '/knowledge-lab', label: 'Knowledge Lab', icon: <NotebookPen />, keywords: 'claim 知识 图谱 lab' },
]

function matches(pathname: string, prefix: string): boolean {
  if (prefix === '/') return pathname === '/'
  return pathname === prefix || pathname.startsWith(`${prefix}/`) || pathname.startsWith(`${prefix}?`)
}

export function isTabActive(pathname: string, tab: HubTab): boolean {
  return matches(pathname, tab.path) || (tab.match ?? []).some(p => matches(pathname, p))
}

export function isEntryActive(pathname: string, entry: NavEntry): boolean {
  if (matches(pathname, entry.path)) return true
  if ((entry.match ?? []).some(p => matches(pathname, p))) return true
  return (entry.tabs ?? []).some(tab => isTabActive(pathname, tab))
}

export function findActiveEntry(pathname: string): NavEntry | undefined {
  return ALL_NAV.find(e => isEntryActive(pathname, e))
}

export function findActiveTab(pathname: string, entry: NavEntry | undefined): HubTab | undefined {
  return entry?.tabs?.find(tab => isTabActive(pathname, tab))
}
