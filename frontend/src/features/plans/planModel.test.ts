import { describe, expect, it } from 'vitest'
import {
  appendTasks,
  checklistOf,
  dayTitle,
  extractSummaryLines,
  formatCompactRange,
  isMonthKey,
  isPlainDay,
  isWeekKey,
  isoWeekBounds,
  isoWeekKeyForDay,
  mergeGenerated,
  monthBounds,
  monthGrid,
  monthRange,
  monthWeekRows,
  previewOf,
  primaryMonthForWeek,
  shiftMonth,
  statsOf,
  toggleLine,
} from './planModel'

const PLAN = ['# 9月25日', '', '- [ ] 阅读第一章', '- [x] 复习错题', '* [X] 专注 25 分钟', '普通文字', '  - [ ] 缩进的任务'].join('\n')

describe('checklist', () => {
  it('parses every checklist style with its line number', () => {
    expect(checklistOf(PLAN)).toEqual([
      { line: 2, title: '阅读第一章', done: false },
      { line: 3, title: '复习错题', done: true },
      { line: 4, title: '专注 25 分钟', done: true },
      { line: 6, title: '缩进的任务', done: false },
    ])
  })
  it('computes stats', () => {
    expect(statsOf(PLAN)).toEqual({ total: 4, done: 2, ratio: 0.5 })
    expect(statsOf('')).toEqual({ total: 0, done: 0, ratio: 0 })
  })
  it('toggles one line and leaves others untouched', () => {
    const next = toggleLine(PLAN, 2)
    expect(next.split('\n')[2]).toBe('- [x] 阅读第一章')
    expect(toggleLine(next, 2)).toBe(PLAN)
    expect(toggleLine(PLAN, 5)).toBe(PLAN)
  })
  it('appends tasks after existing content', () => {
    expect(appendTasks('# 标题', ['A', ' ', 'B'])).toBe('# 标题\n\n- [ ] A\n- [ ] B\n')
    expect(appendTasks('', ['A'])).toBe('- [ ] A\n')
    expect(appendTasks('x', [])).toBe('x')
  })
  it('previews the first meaningful line', () => {
    expect(previewOf(PLAN)).toBe('阅读第一章')
    expect(previewOf('# 只有标题')).toBe('')
    expect(previewOf('## 早上\n> **先**复习')).toBe('先复习')
  })
  it('extracts concise summary lines for upstream North Star context', () => {
    const lines = extractSummaryLines('## 本月主线\n- [x] 完成第一章\n- [ ] 推进 Agent <!-- task:9:v1 -->\n保持 25 分钟番茄节奏', 5)
    expect(lines).toEqual([
      { kind: 'heading', text: '本月主线' },
      { kind: 'task', text: '完成第一章', done: true },
      { kind: 'task', text: '推进 Agent', done: false },
      { kind: 'text', text: '保持 25 分钟番茄节奏' },
    ])
  })
})

describe('calendar & ISO week periods', () => {
  it('builds a Monday-first six-week grid and grouped week rows', () => {
    const grid = monthGrid('2026-09', '2026-09-25')
    expect(grid).toHaveLength(42)
    expect(grid[0].day).toBe('2026-08-31')
    expect(grid.find(c => c.isToday)?.day).toBe('2026-09-25')
    expect(grid.filter(c => c.inMonth)).toHaveLength(30)

    const rows = monthWeekRows('2026-12', '2026-12-11')
    expect(rows).toHaveLength(6)
    expect(rows[0].cells).toHaveLength(7)
    expect(rows[0].weekKey).toBe('2026-W49')
    expect(rows[1].weekKey).toBe('2026-W50')
    expect(rows[1].cells[0].day).toBe('2026-12-07')
    expect(rows[1].cells[6].day).toBe('2026-12-13')
  })

  it('computes ISO-8601 week keys, bounds, and owning month accurately across year boundaries', () => {
    expect(isoWeekKeyForDay('2026-12-11')).toBe('2026-W50')
    expect(isoWeekKeyForDay('2026-12-31')).toBe('2026-W53')
    expect(isoWeekKeyForDay('2026-01-01')).toBe('2026-W01')

    expect(isoWeekBounds('2026-W50')).toEqual({
      start: '2026-12-07',
      end: '2026-12-13',
      weekNumber: 50,
      isoYear: 2026,
    })
    expect(isWeekKey('2026-W53')).toBe(true)
    expect(isWeekKey('2025-W53')).toBe(false)
    expect(isWeekKey('2026-W00')).toBe(false)
    expect(primaryMonthForWeek('2026-W49')).toBe('2026-12')
    expect(primaryMonthForWeek('2026-W50')).toBe('2026-12')
    expect(formatCompactRange('2026-12-07', '2026-12-13')).toBe('12/07–12/13')
  })

  it('shifts months across years and computes month bounds', () => {
    expect(shiftMonth('2026-12', 1)).toBe('2027-01')
    expect(shiftMonth('2026-01', -1)).toBe('2025-12')
    expect(monthBounds('2026-12')).toEqual({ start: '2026-12-01', end: '2026-12-31' })
    expect(monthBounds('2024-02')).toEqual({ start: '2024-02-01', end: '2024-02-29' })
    expect(isMonthKey('2026-12')).toBe(true)
    expect(isMonthKey('2026-13')).toBe(false)
  })

  it('covers the whole visible grid', () => {
    expect(monthRange('2026-09')).toEqual({ start: '2026-08-31', end: '2026-10-11' })
  })

  it('validates plain calendar days and formats day titles', () => {
    expect(isPlainDay('2026-09-25')).toBe(true)
    expect(isPlainDay('2026-02-30')).toBe(false)
    expect(dayTitle('2026-09-25', '2026-09-25').primary).toBe('今天')
    expect(dayTitle('2026-09-26', '2026-09-25').primary).toBe('明天')
    expect(dayTitle('2026-09-24', '2026-09-25').primary).toBe('昨天')
  })
})

describe('generated plan merge', () => {
  const GENERATED = ['# 今日计划', '', '- [ ] 📖 章节复习：函数与极限', '- [ ] 🎯 做 3 道证明题 <!-- task:12:v3 -->'].join('\n')

  it('hides task markers from titles and previews but keeps them in the content', () => {
    expect(checklistOf(GENERATED).map(t => t.title)).toEqual(['📖 章节复习：函数与极限', '🎯 做 3 道证明题'])
    expect(previewOf('- [ ] 做题 <!-- task:1:v2 -->')).toBe('做题')
    expect(toggleLine(GENERATED, 3).split('\n')[3]).toBe('- [x] 🎯 做 3 道证明题 <!-- task:12:v3 -->')
  })

  it('takes the whole draft for an empty day or non-checklist prose draft', () => {
    expect(mergeGenerated('  \n', GENERATED)).toEqual({ content: GENERATED, added: 2 })
    expect(mergeGenerated('', '# 本月方向\n专注架构设计')).toEqual({
      content: '# 本月方向\n专注架构设计',
      added: 1,
    })
  })

  it('adds only new items after the existing checklist and keeps notes and ticks', () => {
    const current = ['# 今天', '- [x] 📖 章节复习：函数与极限', '- [x] 做 3 道证明题 <!-- task:12:v4 -->', '', '复盘：极限定义终于讲清楚了。'].join('\n')
    const generated = `${GENERATED}\n- [ ] 🎯 新任务 <!-- task:15:v1 -->\n- [ ] 🎯 新任务 <!-- task:15:v1 -->`
    const { content, added } = mergeGenerated(current, generated)
    expect(added).toBe(1)
    expect(content.split('\n')).toEqual([
      '# 今天',
      '- [x] 📖 章节复习：函数与极限',
      '- [x] 做 3 道证明题 <!-- task:12:v4 -->',
      '- [ ] 🎯 新任务 <!-- task:15:v1 -->',
      '',
      '复盘：极限定义终于讲清楚了。',
    ])
  })

  it('appends to a day that only has notes, and reports nothing new', () => {
    expect(mergeGenerated('只有复盘\n\n', '- [ ] A').content).toBe('只有复盘\n\n- [ ] A')
    expect(mergeGenerated('- [ ] a', '- [ ]  A ')).toEqual({ content: '- [ ] a', added: 0 })
  })
})
