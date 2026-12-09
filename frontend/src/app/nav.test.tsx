import { expect, it } from 'vitest'
import { ALL_NAV, EXTRA_DESTINATIONS, HUB_NAV, PAGE_DESTINATIONS, PRIMARY_NAV, findActiveEntry, findActiveTab } from './nav'

it('keeps the 4 core sidebar entries in PRIMARY_NAV and advanced tools in HUB_NAV', () => {
  expect(PRIMARY_NAV.map(entry => entry.label)).toEqual(['今天', '学习', '资料', '复习'])
  expect(HUB_NAV.map(entry => entry.label)).toEqual(['番茄钟', '计划', '洞察'])
  expect(ALL_NAV.map(entry => entry.label)).toEqual(['今天', '学习', '资料', '复习', '番茄钟', '计划', '洞察'])
  expect(findActiveEntry('/pomodoro')?.key).toBe('focus')
  expect(findActiveEntry('/roadmap')?.key).toBe('library')
})

it.each([
  ['/review', '复习', '到期复习'],
  ['/wrong-questions', '复习', '错题本'],
  ['/anki', '复习', '记忆卡'],
  ['/materials', '资料', '资料库'],
  ['/materials/12', '资料', '资料库'],
  ['/roadmap', '资料', '学习路线'],
  ['/progress', '资料', '学习路线'],
  ['/notes', '资料', '笔记'],
  ['/plans', '计划', '学习计划'],
  ['/goals', '计划', '目标'],
  ['/eda', '洞察', '学习报告'],
  ['/profile', '洞察', '学习报告'],
  ['/mastery', '洞察', '知识星图'],
  ['/graph', '洞察', '知识星图'],
  ['/memory', '洞察', '长期记忆'],
])('keeps every legacy deep link %s working as %s › %s', (path, hub, tab) => {
  const entry = findActiveEntry(path)
  expect(entry?.label).toBe(hub)
  expect(findActiveTab(path, entry)?.label).toBe(tab)
})

it.each([['/today', '今天'], ['/agent', '今天'], ['/', '学习'], ['/conversations/5', '学习'], ['/pomodoro', '番茄钟']])(
  'maps %s to %s without tabs', (path, label) => {
    const entry = findActiveEntry(path)
    expect(entry?.label).toBe(label)
    expect(findActiveTab(path, entry)).toBeUndefined()
  })

it('keeps every page reachable from the command palette with unique paths', () => {
  const paths = PAGE_DESTINATIONS.map(d => d.path)
  for (const path of ['/today', '/', '/review', '/wrong-questions', '/anki', '/materials', '/notes', '/plans', '/goals',
    '/pomodoro', '/roadmap', '/eda', '/graph', '/memory']) {
    expect(paths).toContain(path)
  }
  expect(new Set(paths).size).toBe(paths.length)
})

it('shows insight hub to newcomers and omits redundant /progress from EXTRA_DESTINATIONS', () => {
  const insight = HUB_NAV.find(entry => entry.key === 'insight')
  expect(insight?.needsData).toBeFalsy()
  expect(EXTRA_DESTINATIONS.some(d => d.path === '/progress')).toBe(false)
})
