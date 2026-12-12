import { dayDiff, shortDate } from '../../lib/dates'
import { tr, trf } from '../../i18n'

export function reviewCounts(qualities: number[]) {
  return {
    remembered: qualities.filter(q => q >= 3).length,
    effort: qualities.filter(q => q === 3).length,
    missed: qualities.filter(q => q < 3).length,
  }
}

export function reviewSummary(qualities: number[]) {
  const { remembered, effort, missed } = reviewCounts(qualities)
  return trf('自评：{0} 项中想起了 {1} 项（其中 {2} 项比较吃力），没想起 {3} 项。',
    [qualities.length, remembered, effort, missed])
}

/** Only use a persisted server due date; offline reviews must say pending. */
export function nextReviewLabel(due?: string | null) {
  if (!due) return tr('等待同步后更新')
  const days = dayDiff(due)
  if (days === 1) return tr('明天')
  if (days !== null && days > 1) return trf('{0} 天后', [days])
  return shortDate(due)
}
