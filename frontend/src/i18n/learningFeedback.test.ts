import { afterEach, expect, it } from 'vitest'
import enUS from './en-US.json'
import { tr, trf, useLocaleStore } from '.'
import { reviewSummary } from '../features/review/reviewFeedback'

afterEach(() => {
  useLocaleStore.getState().setLocale('zh-CN')
  localStorage.removeItem('mx_locale')
})

it('preserves every interpolation slot when translating UI feedback', () => {
  const slots = (text: string) => [...new Set(text.match(/\{\d+\}/g) ?? [])].sort()
  for (const [source, translated] of Object.entries(enUS)) {
    expect(slots(translated), source).toEqual(slots(source))
  }
})

it('keeps remembered-with-effort counts and the practice action accurate in English', () => {
  useLocaleStore.getState().setLocale('en-US')
  expect(reviewSummary([3, 5, 1])).toBe('Self-rating: recalled 2 of 3 (1 with effort), missed 1.')
  expect(tr('记录本次练习')).toBe('Record this practice')
  expect(trf('记下了 · 下次：{0}', ['tomorrow'])).toBe('Saved · Next: tomorrow')
})

it('keeps evaluation references distinct from unverified chapter mastery and preserves user titles', () => {
  useLocaleStore.getState().setLocale('en-US')
  expect(trf('对照了「{0}」的原文', ['向量学习笔记']))
    .toBe('Checked against the text of "向量学习笔记"')
  expect(tr('没有对照资料原文，只看表达是否清楚、完整'))
    .toBe('Not checked against your material; only clarity and completeness were assessed')
  expect(tr('章节掌握情况仍待更多练习与复习验证'))
    .toBe('More practice and review will help verify chapter mastery')
  expect(tr('章节证据不足，暂不合成总进度'))
    .toBe('There is not enough chapter evidence to calculate overall progress')
})
