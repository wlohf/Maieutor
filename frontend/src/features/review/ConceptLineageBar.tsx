import { useState } from 'react'
import { ArrowRight, GitBranch } from 'lucide-react'
import { tr } from '../../i18n'
import type { ConceptLineage, ConceptLineageNode, HonestReviewStatus } from '../../services/reviewApi'
import s from './review.module.css'

export const HONEST_STATUS_META: Record<
  HonestReviewStatus,
  { label: string; tone: 'success' | 'warning' | 'evidence' }
> = {
  independent_mastered: { label: '已独立掌握', tone: 'success' },
  assisted_correct: { label: '提示后答对', tone: 'warning' },
  pending_independent_retest: { label: '待 48h 独立复测', tone: 'evidence' },
}

export function honestMetaOf(
  honestStatus?: string | null,
  masteryStatus?: string | null,
): { label: string; tone: 'success' | 'warning' | 'evidence' } {
  if (honestStatus && honestStatus in HONEST_STATUS_META) {
    return HONEST_STATUS_META[honestStatus as HonestReviewStatus]
  }
  if (masteryStatus === 'mastered') return HONEST_STATUS_META.independent_mastered
  if (masteryStatus === 'partial') return HONEST_STATUS_META.assisted_correct
  return HONEST_STATUS_META.pending_independent_retest
}

export function ConceptLineageBar({ lineage }: { lineage?: ConceptLineage | null }) {
  const [selected, setSelected] = useState<{ title: string; detail: string } | null>(null)
  if (!lineage?.current?.name) return null

  const toggleNode = (title: string, detail: string) => {
    setSelected(prev => (prev?.title === title ? null : { title, detail }))
  }

  const renderNode = (node: ConceptLineageNode, key: string, kind: 'pre' | 'rel') => {
    const detail =
      node.relation_hint
      || node.description
      || (kind === 'pre'
        ? tr('这是理解当前概念的前置基础节点。')
        : tr('这是与当前概念直接关联或易混的下游节点。'))
    const active = selected?.title === node.name
    return (
      <button
        key={key}
        type="button"
        className={s.lineageNode}
        data-kind={kind}
        data-active={active ? 'true' : undefined}
        aria-expanded={active}
        onClick={() => toggleNode(node.name, detail)}
      >
        <span>{node.name}</span>
      </button>
    )
  }

  const currentDetail =
    lineage.current.description || tr('当前正在做跨日脉络+变式复测的核心概念。')
  const currentActive = selected?.title === lineage.current.name

  return (
    <section className={s.lineageBar} aria-label={tr('知识脉络定位条')}>
      <div className={s.lineageHead}>
        <GitBranch size={13} aria-hidden />
        <span>{tr('知识脉络定位（点击任意节点查看关联）')}</span>
      </div>
      <div className={s.lineageTrack}>
        {lineage.prerequisites.length > 0 ? (
          <>
            <div className={s.lineageGroup}>
              {lineage.prerequisites.map((node, i) => renderNode(node, `pre-${node.id ?? i}`, 'pre'))}
            </div>
            <ArrowRight size={13} className={s.lineageArrow} aria-hidden />
          </>
        ) : null}

        <button
          type="button"
          className={`${s.lineageNode} ${s.lineageCurrent}`}
          data-active={currentActive ? 'true' : undefined}
          aria-expanded={currentActive}
          onClick={() => toggleNode(lineage.current.name, currentDetail)}
        >
          <span>{lineage.current.name}</span>
        </button>

        {lineage.related_or_next.length > 0 ? (
          <>
            <ArrowRight size={13} className={s.lineageArrow} aria-hidden />
            <div className={s.lineageGroup}>
              {lineage.related_or_next.map((node, i) => renderNode(node, `rel-${node.id ?? i}`, 'rel'))}
            </div>
          </>
        ) : null}
      </div>

      {selected && (
        <div className={s.lineageDetail} role="region" aria-label={selected.title}>
          <strong>{selected.title}：</strong>
          <span>{selected.detail}</span>
        </div>
      )}
    </section>
  )
}
