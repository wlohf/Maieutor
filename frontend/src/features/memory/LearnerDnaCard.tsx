import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ChevronDown,
  ChevronUp,
  Loader2,
  Pencil,
  RefreshCw,
  RotateCcw,
  Save,
  Sparkles,
  X,
} from 'lucide-react'
import { tr } from '../../i18n'
import { getApiErrorMessage } from '../../services/apiClient'
import {
  getLearnerDna,
  refreshLearnerDna,
  revertLearnerDna,
  updateLearnerDna,
  type LearnerDnaResponse,
} from '../../services/memoryApi'
import { Button, toast } from '../../ui'
import s from './learnerDnaCard.module.css'

export function LearnerDnaCard() {
  const qc = useQueryClient()
  const [expanded, setExpanded] = useState(false)
  const [editing, setEditing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [reverting, setReverting] = useState(false)

  const [draftAbsorption, setDraftAbsorption] = useState('')
  const [draftTone, setDraftTone] = useState('')
  const [draftAvoid, setDraftAvoid] = useState('')
  const [draftVisual, setDraftVisual] = useState('')
  const [draftRhythm, setDraftRhythm] = useState('')

  const query = useQuery<LearnerDnaResponse | null>({
    queryKey: ['memory', 'learner-dna'],
    enabled: typeof getLearnerDna === 'function',
    queryFn: async () => {
      if (typeof getLearnerDna !== 'function') return null
      return getLearnerDna()
    },
    staleTime: 15_000,
    refetchInterval: q => {
      const st = q.state.data?.job_status
      return st === 'pending' || st === 'running' ? 4_000 : false
    },
  })

  if (query.isLoading || !query.data) return null

  const { ready, item, job_status: jobStatus } = query.data
  const dna = item?.dna
  const isActive = jobStatus === 'pending' || jobStatus === 'running'

  // Option A: hide completely until DNA exists or background auto-distillation is active.
  if ((!ready || !dna) && !isActive) return null

  if (!ready || !dna) {
    return (
      <div className={s.card} data-state="distilling" role="region" aria-label={tr('我的学习 DNA')}>
        <div className={s.header}>
          <div className={s.titleRow}>
            <Loader2 size={15} strokeWidth={1.5} className={s.spin} aria-hidden />
            <span>{tr('我的学习 DNA')}</span>
            <span className={s.badge} data-tone="active">
              {jobStatus === 'running' ? tr('提纯中…') : tr('后台静默提纯中')}
            </span>
          </div>
        </div>
        <p className={s.quietNote}>
          {tr('已达到互动门槛，系统正在后台静默提纯你的学习偏好、盲区与思维升级线索，完成后将自动展示。')}
        </p>
      </div>
    )
  }

  const startEdit = () => {
    if (!dna) return
    setDraftAbsorption(dna.absorption_style || '')
    setDraftTone(dna.voice_and_boundaries?.preferred_tone || '')
    setDraftAvoid((dna.voice_and_boundaries?.avoid || []).join('；'))
    setDraftVisual(dna.voice_and_boundaries?.visual_preference || '')
    setDraftRhythm(dna.study_rhythm || '')
    setExpanded(true)
    setEditing(true)
  }

  const handleSave = async () => {
    if (saving || typeof updateLearnerDna !== 'function') return
    setSaving(true)
    try {
      const avoidList = draftAvoid
        .split(/[；;,，\n]+/)
        .map(x => x.trim())
        .filter(Boolean)
      const next = await updateLearnerDna({
        absorption_style: draftAbsorption.trim(),
        voice_and_boundaries: {
          preferred_tone: draftTone.trim(),
          avoid: avoidList,
          visual_preference: draftVisual.trim(),
        },
        study_rhythm: draftRhythm.trim(),
      })
      qc.setQueryData(['memory', 'learner-dna'], next)
      setEditing(false)
      toast.success(tr('学习 DNA 已保存（保留上一版快照，随时可撤回）'))
    } catch (err) {
      toast.error(getApiErrorMessage(err, tr('保存学习 DNA 失败')))
    } finally {
      setSaving(false)
    }
  }

  const handleRevert = async () => {
    if (reverting || typeof revertLearnerDna !== 'function') return
    setReverting(true)
    try {
      const next = await revertLearnerDna()
      qc.setQueryData(['memory', 'learner-dna'], next)
      setEditing(false)
      toast.success(tr('已无损撤回上一版学习 DNA'))
    } catch (err) {
      toast.error(getApiErrorMessage(err, tr('撤回学习 DNA 失败')))
    } finally {
      setReverting(false)
    }
  }

  const handleRefresh = async () => {
    if (refreshing || typeof refreshLearnerDna !== 'function') return
    setRefreshing(true)
    try {
      const next = await refreshLearnerDna()
      qc.setQueryData(['memory', 'learner-dna'], next)
      toast.info(tr('已加入后台提纯队列，通常十几秒内完成并自动刷新'))
    } catch (err) {
      toast.error(getApiErrorMessage(err, tr('触发学习 DNA 刷新失败')))
    } finally {
      setRefreshing(false)
    }
  }

  return (
    <div className={s.card} role="region" aria-label={tr('我的学习 DNA')}>
      <div className={s.header}>
        <div className={s.titleRow}>
          {isActive ? (
            <Loader2 size={15} strokeWidth={1.5} className={s.spin} aria-hidden />
          ) : (
            <Sparkles size={15} strokeWidth={1.5} aria-hidden />
          )}
          <span>{tr('我的学习 DNA')}</span>
          <span className={s.badge} data-tone={isActive ? 'active' : 'ready'}>
            {isActive
              ? jobStatus === 'running'
                ? tr('提纯中…')
                : tr('后台静默提纯中')
              : `v${item.version ?? dna.version ?? 1} · ${tr('已自动注入教练')}`}
          </span>
        </div>

        <div className={s.actions}>
          {ready && dna && !editing && (
            <Button
              size="sm"
              variant="ghost"
              onClick={() => setExpanded(v => !v)}
            >
              {expanded ? (
                <ChevronUp size={13} strokeWidth={1.5} aria-hidden />
              ) : (
                <ChevronDown size={13} strokeWidth={1.5} aria-hidden />
              )}
              <span>{expanded ? tr('收起详情') : tr('查看详情')}</span>
            </Button>
          )}
          {ready && dna && !editing && (
            <Button size="sm" variant="ghost" onClick={startEdit}>
              <Pencil size={12} strokeWidth={1.5} aria-hidden />
              <span>{tr('微调')}</span>
            </Button>
          )}
          {ready && item?.can_revert && !editing && (
            <Button
              size="sm"
              variant="ghost"
              loading={reverting}
              onClick={() => void handleRevert()}
            >
              <RotateCcw size={12} strokeWidth={1.5} aria-hidden />
              <span>{tr('撤回上一版')}</span>
            </Button>
          )}
          {ready && dna && !editing && (
            <Button
              size="sm"
              variant="secondary"
              loading={refreshing}
              disabled={isActive}
              onClick={() => void handleRefresh()}
            >
              <RefreshCw size={12} strokeWidth={1.5} aria-hidden />
              <span>{tr('重新提纯')}</span>
            </Button>
          )}
        </div>
      </div>

      <p className={s.summary}>{dna.absorption_style}</p>

      {editing && dna && (
        <div className={s.form}>
          <div className={s.field}>
            <label htmlFor="dna-absorption">{tr('认知吸收方式')}</label>
            <textarea
              id="dna-absorption"
              className={s.textarea}
              rows={2}
              value={draftAbsorption}
              onChange={e => setDraftAbsorption(e.target.value)}
            />
          </div>
          <div className={s.field}>
            <label htmlFor="dna-tone">{tr('沟通基调')}</label>
            <input
              id="dna-tone"
              className={s.input}
              value={draftTone}
              onChange={e => setDraftTone(e.target.value)}
            />
          </div>
          <div className={s.field}>
            <label htmlFor="dna-avoid">{tr('避免表达（用分号分隔）')}</label>
            <input
              id="dna-avoid"
              className={s.input}
              value={draftAvoid}
              onChange={e => setDraftAvoid(e.target.value)}
            />
          </div>
          <div className={s.field}>
            <label htmlFor="dna-visual">{tr('呈现偏好（仅常规讲解生效，复测自动禁用）')}</label>
            <input
              id="dna-visual"
              className={s.input}
              value={draftVisual}
              onChange={e => setDraftVisual(e.target.value)}
            />
          </div>
          <div className={s.field}>
            <label htmlFor="dna-rhythm">{tr('学习节奏参考')}</label>
            <input
              id="dna-rhythm"
              className={s.input}
              value={draftRhythm}
              onChange={e => setDraftRhythm(e.target.value)}
            />
          </div>
          <div className={s.formActions}>
            <Button size="sm" variant="ghost" onClick={() => setEditing(false)}>
              <X size={13} aria-hidden />
              <span>{tr('取消')}</span>
            </Button>
            <Button size="sm" variant="primary" loading={saving} onClick={() => void handleSave()}>
              <Save size={13} aria-hidden />
              <span>{tr('保存修改')}</span>
            </Button>
          </div>
        </div>
      )}

      {expanded && !editing && ready && dna && (
        <div className={s.details}>
          {dna.voice_and_boundaries?.preferred_tone && (
            <div className={s.block}>
              <span className={s.blockTitle}>{tr('沟通基调')}</span>
              <p className={s.blockBody}>{dna.voice_and_boundaries.preferred_tone}</p>
            </div>
          )}
          {(dna.voice_and_boundaries?.avoid?.length ?? 0) > 0 && (
            <div className={s.block}>
              <span className={s.blockTitle}>{tr('避坑雷区（教练主动回避）')}</span>
              <div className={s.pills}>
                {dna.voice_and_boundaries!.avoid!.map((item, i) => (
                  <span key={i} className={s.avoidPill}>{item}</span>
                ))}
              </div>
            </div>
          )}
          {(dna.recurring_blind_spots?.length ?? 0) > 0 && (
            <div className={s.block}>
              <span className={s.blockTitle}>{tr('近期反复踩坑盲区')}</span>
              <ul className={s.list}>
                {dna.recurring_blind_spots!.map((b, i) => (
                  <li key={i}>
                    {b.pattern}
                    {b.scope ? `（${b.scope}）` : ''}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {(dna.mental_model_shifts?.length ?? 0) > 0 && (
            <div className={`${s.block} ${s.shiftBlock}`}>
              <span className={s.blockTitle}>{tr('思维模型潜移默化升级')}</span>
              <ul className={s.shiftList}>
                {dna.mental_model_shifts!.map((shift, i) => (
                  <li key={i} className={s.shiftItem}>
                    <div className={s.shiftHabit}>
                      <span className={s.shiftHabitText}>{shift.current_habit}</span>
                      {shift.scope && <span className={s.shiftScope}>{shift.scope}</span>}
                    </div>
                    <span className={s.shiftArrow} aria-hidden>
                      →
                    </span>
                    <span className={s.shiftTarget}>{shift.gentle_shift}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {dna.voice_and_boundaries?.visual_preference && (
            <div className={s.block}>
              <span className={s.blockTitle}>{tr('呈现偏好（复测自动屏蔽）')}</span>
              <p className={s.blockBody}>{dna.voice_and_boundaries.visual_preference}</p>
            </div>
          )}
          {dna.study_rhythm && (
            <div className={s.block}>
              <span className={s.blockTitle}>{tr('学习节奏参考')}</span>
              <p className={s.blockBody}>{dna.study_rhythm}</p>
            </div>
          )}
          {(dna.honest_limits?.length ?? 0) > 0 && (
            <div className={s.block}>
              <span className={s.blockTitle}>{tr('诚实边界（Honest Limits）')}</span>
              <ul className={s.list}>
                {dna.honest_limits!.map((lim, i) => (
                  <li key={i}>{lim}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
