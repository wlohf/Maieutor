import { useCallback, useEffect, useState } from 'react'
import {
  AlertTriangle,
  Boxes,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  FlaskConical,
  FolderGit2,
  GitBranch,
  History,
  Lock,
  LockOpen,
  PauseCircle,
  PlayCircle,
  SlidersHorizontal,
  Sparkles,
  X,
} from 'lucide-react'
import { Button, Dialog, Field, IconButton, Input, Textarea, toast } from '../../ui'
import { getApiErrorMessage } from '../../services/apiClient'
import {
  confirmAnchorCaseRevision,
  discardAnchorCaseRevision,
  evolveAnchorCase,
  getGoalAnchorCase,
  updateAnchorCase,
  type AnchorCaseMode,
  type AnchorCaseModule,
  type AnchorCaseOrigin,
  type AnchorCaseView,
  type AnchorModuleCaseStatus,
} from '../../services/anchorCaseApi'
import { tr } from '../../i18n'
import s from './anchorCase.module.css'

const CASE_STATUS_OPTIONS: Array<{ value: AnchorModuleCaseStatus; label: string }> = [
  { value: 'unbuilt', label: '尚未设计' },
  { value: 'assumed', label: '预设具备' },
  { value: 'in_progress', label: '正在设计' },
  { value: 'designed', label: '用户参与设计' },
  { value: 'needs_refactor', label: '待重构' },
]

const MODE_OPTIONS: Array<{ value: AnchorCaseMode; label: string }> = [
  { value: 'evolving_system', label: '持续演进系统' },
  { value: 'problem_chain', label: '核心问题演进链' },
  { value: 'recurring_scenario', label: '核心场景复盘' },
  { value: 'framework_only', label: '仅全局知识框架' },
]

const ORIGIN_OPTIONS: Array<{ value: AnchorCaseOrigin; label: string }> = [
  { value: 'pedagogical_sandbox', label: '教学推演沙盘（非真实项目）' },
  { value: 'user_real_project', label: '用户真实项目' },
]

const CHANGE_KIND_LABEL: Record<string, string> = {
  init: '初始化',
  evolve: '案例演进',
  refactor: '架构重构',
  no_case_change: '原理深化 · 版本不变',
  manual_edit: '手动调整',
}

export function AnchorCaseCard({
  goalId,
  compact = false,
}: {
  goalId: number
  goalTitle?: string
  compact?: boolean
}) {
  const [anchorCase, setAnchorCase] = useState<AnchorCaseView | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadFailed, setLoadFailed] = useState(false)
  const [expanded, setExpanded] = useState(!compact)
  const [busy, setBusy] = useState(false)

  // Low-frequency override dialog (hidden behind settings icon; daily flow is 100% auto-routed)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [editTitle, setEditTitle] = useState('')
  const [editMode, setEditMode] = useState<AnchorCaseMode>('evolving_system')
  const [editOrigin, setEditOrigin] = useState<AnchorCaseOrigin>('pedagogical_sandbox')

  // Manual evolution / deepening dialog state
  const [evolveOpen, setEvolveOpen] = useState(false)
  const [changeKind, setChangeKind] = useState<'evolve' | 'refactor' | 'no_case_change'>('evolve')
  const [triggerProblem, setTriggerProblem] = useState('')
  const [targetModuleKey, setTargetModuleKey] = useState('')
  const [targetModuleStatus, setTargetModuleStatus] = useState<AnchorModuleCaseStatus>('designed')
  const [targetDecision, setTargetDecision] = useState('')
  const [userSummary, setUserSummary] = useState('')

  const reloadCase = useCallback(async () => {
    try {
      const next = await getGoalAnchorCase(goalId, true)
      setAnchorCase(next)
      setLoadFailed(false)
    } catch {
      setLoadFailed(true)
    } finally {
      setLoading(false)
    }
  }, [goalId])

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setLoadFailed(false)
    void getGoalAnchorCase(goalId, true)
      .then(next => {
        if (!cancelled) {
          setAnchorCase(next)
          setLoadFailed(false)
        }
      })
      .catch(() => {
        if (!cancelled) setLoadFailed(true)
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [goalId])

  function setCachedCase(next: AnchorCaseView) {
    setAnchorCase(next)
    setLoadFailed(false)
  }

  function openSettingsDialog() {
    if (!anchorCase) return
    setEditTitle(anchorCase.title)
    setEditMode(anchorCase.anchor_mode)
    setEditOrigin(anchorCase.origin)
    setSettingsOpen(true)
  }

  async function handleSaveSettings() {
    if (!anchorCase) return
    setBusy(true)
    try {
      const updated = await updateAnchorCase(anchorCase.id, {
        title: editTitle.trim() || anchorCase.title,
        anchor_mode: editMode,
        origin: editOrigin,
        expected_revision: anchorCase.revision,
      })
      setCachedCase(updated)
      setSettingsOpen(false)
      toast.success(tr('主线案例设置已更新'))
    } catch (err) {
      toast.error(getApiErrorMessage(err, tr('更新主线案例设置失败')))
      void reloadCase()
    } finally {
      setBusy(false)
    }
  }

  async function handleTogglePause(nextStatus: 'active' | 'paused') {
    if (!anchorCase) return
    setBusy(true)
    try {
      const updated = await updateAnchorCase(anchorCase.id, {
        status: nextStatus,
        expected_revision: anchorCase.revision,
      })
      setCachedCase(updated)
      setSettingsOpen(false)
      toast.info(nextStatus === 'paused' ? tr('已暂停本目标的主线案例自动跟随') : tr('已恢复主线案例自动跟随'))
    } catch (err) {
      toast.error(getApiErrorMessage(err, tr('更新主线案例状态失败')))
      void reloadCase()
    } finally {
      setBusy(false)
    }
  }

  async function handleModulePatch(
    mod: AnchorCaseModule,
    patch: Partial<Pick<AnchorCaseModule, 'case_status' | 'user_locked'>>,
  ) {
    if (!anchorCase) return
    setBusy(true)
    try {
      const nextModules = anchorCase.modules.map(item =>
        item.key === mod.key
          ? {
              key: item.key,
              name: item.name,
              case_status: patch.case_status ?? item.case_status,
              design_decision: item.design_decision,
              alternatives_considered: item.alternatives_considered,
              concept_names: item.concept_names,
              user_locked: patch.user_locked ?? item.user_locked,
              updated_version: item.updated_version,
            }
          : {
              key: item.key,
              name: item.name,
              case_status: item.case_status,
              design_decision: item.design_decision,
              alternatives_considered: item.alternatives_considered,
              concept_names: item.concept_names,
              user_locked: item.user_locked,
              updated_version: item.updated_version,
            },
      )
      const updated = await updateAnchorCase(anchorCase.id, {
        expected_revision: anchorCase.revision,
        blueprint: {
          modules: nextModules,
          open_tensions: anchorCase.open_tensions,
          refactored_decisions: anchorCase.refactored_decisions,
        },
      })
      setCachedCase(updated)
    } catch (err) {
      toast.error(getApiErrorMessage(err, tr('更新案例模块失败')))
      void reloadCase()
    } finally {
      setBusy(false)
    }
  }

  async function handleConfirmDraft(revisionId: number) {
    if (!anchorCase) return
    setBusy(true)
    try {
      const updated = await confirmAnchorCaseRevision(anchorCase.id, revisionId)
      setCachedCase(updated)
      toast.success(tr('已采纳主线案例演进'))
    } catch (err) {
      toast.error(getApiErrorMessage(err, tr('采纳演进草案失败')))
    } finally {
      setBusy(false)
    }
  }

  async function handleDiscardDraft(revisionId: number) {
    if (!anchorCase) return
    setBusy(true)
    try {
      const updated = await discardAnchorCaseRevision(anchorCase.id, revisionId)
      setCachedCase(updated)
      toast.info(tr('已忽略该演进草案'))
    } catch (err) {
      toast.error(getApiErrorMessage(err, tr('忽略草案失败')))
    } finally {
      setBusy(false)
    }
  }

  function openEvolveDialog() {
    if (!anchorCase) return
    const firstActive =
      anchorCase.modules.find(m => m.case_status === 'in_progress' || m.case_status === 'needs_refactor') ??
      anchorCase.modules[0]
    setChangeKind('evolve')
    setTriggerProblem('')
    setTargetModuleKey(firstActive?.key ?? '')
    setTargetModuleStatus('designed')
    setTargetDecision(firstActive?.design_decision ?? '')
    setUserSummary('')
    setEvolveOpen(true)
  }

  async function handleSubmitEvolution() {
    if (!anchorCase) return
    setBusy(true)
    try {
      const moduleUpdates =
        changeKind === 'no_case_change' || !targetModuleKey
          ? undefined
          : [
              {
                key: targetModuleKey,
                case_status: targetModuleStatus,
                ...(targetDecision.trim() ? { design_decision: targetDecision.trim() } : {}),
              },
            ]
      const res = await evolveAnchorCase(anchorCase.id, {
        change_kind: changeKind,
        trigger_problem: triggerProblem.trim(),
        module_updates: moduleUpdates,
        user_summary: userSummary.trim(),
        expected_revision: anchorCase.revision,
      })
      setCachedCase(res.case)
      setEvolveOpen(false)
      toast.success(
        changeKind === 'no_case_change'
          ? tr('已记录原理深化（案例版本保持不变）')
          : tr('主线案例演进已保存'),
      )
    } catch (err) {
      toast.error(getApiErrorMessage(err, tr('记录案例演进失败')))
    } finally {
      setBusy(false)
    }
  }

  // Zero-config: active goals are auto-routed by backend; archived/completed/missing goals render nothing.
  if (loading || loadFailed || !anchorCase) return null

  if (anchorCase.status === 'paused') {
    return (
      <section className={s.pausedBar} data-compact={compact ? 'true' : undefined} aria-label={tr('主线演进案例')}>
        <span className={s.pausedInfo}>
          <PauseCircle size={14} strokeWidth={1.5} aria-hidden="true" />
          <span>{tr('本目标的主线演进案例已暂停自动跟随')}</span>
        </span>
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => void handleTogglePause('active')}>
          <PlayCircle size={14} strokeWidth={1.5} aria-hidden="true" /> {tr('恢复自动跟随')}
        </Button>
      </section>
    )
  }

  const isFrameworkOnly = anchorCase.anchor_mode === 'framework_only' && anchorCase.modules.length === 0

  return (
    <section className={s.card} data-compact={compact ? 'true' : undefined} aria-label={tr('主线演进案例蓝图')}>
      <div className={s.head}>
        <div className={s.headLeft}>
          <div className={s.titleRow}>
            <Boxes size={16} strokeWidth={1.5} aria-hidden="true" />
            <h3 className={s.title}>{anchorCase.title}</h3>
            {!isFrameworkOnly && <span className={s.versionPill}>{anchorCase.version_label}</span>}
            {!isFrameworkOnly && (
              <span className={s.originBadge} data-origin={anchorCase.origin}>
                {anchorCase.is_hypothetical_sandbox ? (
                  <FlaskConical size={12} strokeWidth={1.5} aria-hidden="true" />
                ) : (
                  <FolderGit2 size={12} strokeWidth={1.5} aria-hidden="true" />
                )}
                {anchorCase.is_hypothetical_sandbox
                  ? tr('教学沙盘 · 非真实项目')
                  : tr('用户真实项目')}
              </span>
            )}
            <span className={s.modeTag}>
              <Sparkles size={11} strokeWidth={1.5} aria-hidden="true" style={{ marginRight: 4 }} />
              {tr('自动路由')} · {tr(anchorCase.anchor_mode_label)}
            </span>
          </div>
          {anchorCase.goal_summary && <p className={s.goalSummary}>{anchorCase.goal_summary}</p>}
        </div>

        <div className={s.headActions}>
          {!isFrameworkOnly && (
            <Button size="sm" variant="secondary" onClick={openEvolveDialog} disabled={busy}>
              <GitBranch size={14} strokeWidth={1.5} aria-hidden="true" /> {tr('记录演进')}
            </Button>
          )}
          <IconButton label={tr('调整主线模式')} title={tr('调整主线模式')} size="sm" noTooltip onClick={openSettingsDialog} disabled={busy}>
            <SlidersHorizontal size={14} strokeWidth={1.5} aria-hidden="true" />
          </IconButton>
          {compact && !isFrameworkOnly && (
            <Button size="sm" variant="ghost" onClick={() => setExpanded(v => !v)}>
              {expanded ? (
                <>
                  <ChevronUp size={14} strokeWidth={1.5} aria-hidden="true" /> {tr('收起蓝图')}
                </>
              ) : (
                <>
                  <ChevronDown size={14} strokeWidth={1.5} aria-hidden="true" /> {tr('展开蓝图')}
                </>
              )}
            </Button>
          )}
        </div>
      </div>

      {isFrameworkOnly ? (
        <p className={s.frameworkNote}>
          {tr('教练默认按全局知识框架与概念关联组织讲解，不强行编造案例；若后续对话适合演进系统、问题链或场景复盘，教练会自动切换。')}
        </p>
      ) : (
        <>
          {/* Dual-dimension progress summary */}
          <div className={s.summaryStrip}>
            <div className={s.metricGroup}>
              <span className={s.metricItem}>
                {tr('案例已设计')}
                <strong>
                  {anchorCase.summary.case_designed}/{anchorCase.summary.total_modules}
                </strong>
              </span>
              {anchorCase.summary.case_assumed > 0 && (
                <span className={s.metricItem}>
                  {tr('预设具备')}
                  <strong>{anchorCase.summary.case_assumed}</strong>
                </span>
              )}
              {anchorCase.summary.case_needs_refactor > 0 && (
                <span className={s.metricItem}>
                  {tr('待重构')}
                  <strong>{anchorCase.summary.case_needs_refactor}</strong>
                </span>
              )}
              <span className={s.metricItem}>
                <CheckCircle2 size={13} strokeWidth={1.5} aria-hidden="true" />
                {tr('我的独立验证')}
                <strong>
                  {anchorCase.summary.user_verified}/{anchorCase.summary.total_modules}
                </strong>
              </span>
            </div>
            <span className={s.separationNote}>{tr('案例预设/已推演 ≠ 本人已独立掌握')}</span>
          </div>

          {/* Pending AI Drafts requiring explicit confirmation */}
          {anchorCase.pending_drafts.length > 0 && (
            <div className={s.draftStack}>
              {anchorCase.pending_drafts.map(draft => (
                <div key={draft.id} className={s.draftBanner} role="region" aria-label={tr('待确认案例演进草案')}>
                  <div className={s.draftText}>
                    <div className={s.draftHeader}>
                      <AlertTriangle size={14} strokeWidth={1.5} aria-hidden="true" />
                      <span>
                        {tr(CHANGE_KIND_LABEL[draft.change_kind] ?? '演进草案')} → {draft.to_version_label}
                      </span>
                    </div>
                    {draft.trigger_problem && (
                      <p className={s.draftBody}>
                        {tr('触发问题')}：{draft.trigger_problem}
                      </p>
                    )}
                    {draft.user_summary && <p className={s.draftBody}>{draft.user_summary}</p>}
                  </div>
                  <div className={s.draftActions}>
                    <Button
                      size="sm"
                      variant="primary"
                      disabled={busy}
                      onClick={() => void handleConfirmDraft(draft.id)}
                    >
                      <Check size={13} strokeWidth={1.5} aria-hidden="true" /> {tr('采纳演进')}
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={busy}
                      onClick={() => void handleDiscardDraft(draft.id)}
                    >
                      <X size={13} strokeWidth={1.5} aria-hidden="true" /> {tr('忽略')}
                    </Button>
                  </div>
                </div>
              ))}
            </div>
          )}

          {expanded && (
            <>
              <div className={s.tableWrap}>
                <table className={s.table}>
                  <thead>
                    <tr>
                      <th>{tr('系统模块与设计决策')}</th>
                      <th>{tr('案例状态（教学沙盘）')}</th>
                      <th>{tr('我的掌握（真实证据）')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {anchorCase.modules.map(mod => (
                      <tr key={mod.key}>
                        <td>
                          <div className={s.moduleCell}>
                            <div className={s.moduleNameRow}>
                              <span className={s.moduleName}>{mod.name}</span>
                              <button
                                type="button"
                                className={s.lockBtn}
                                data-locked={mod.user_locked ? 'true' : undefined}
                                disabled={busy}
                                title={
                                  mod.user_locked
                                    ? tr('已锁定：AI 不可静默覆盖你的设计决策（点击解锁）')
                                    : tr('点击锁定该模块设计，防止 AI 静默覆盖')
                                }
                                aria-label={mod.user_locked ? tr('解锁模块设计') : tr('锁定模块设计')}
                                onClick={() => void handleModulePatch(mod, { user_locked: !mod.user_locked })}
                              >
                                {mod.user_locked ? (
                                  <Lock size={13} strokeWidth={1.5} aria-hidden="true" />
                                ) : (
                                  <LockOpen size={13} strokeWidth={1.5} aria-hidden="true" />
                                )}
                              </button>
                            </div>
                            {mod.design_decision && <p className={s.decisionText}>{mod.design_decision}</p>}
                          </div>
                        </td>
                        <td>
                          <select
                            className={s.statusSelect}
                            data-status={mod.case_status}
                            aria-label={`${mod.name} ${tr('案例状态')}`}
                            value={mod.case_status}
                            disabled={busy}
                            onChange={e =>
                              void handleModulePatch(mod, {
                                case_status: e.target.value as AnchorModuleCaseStatus,
                              })
                            }
                          >
                            {CASE_STATUS_OPTIONS.map(opt => (
                              <option key={opt.value} value={opt.value}>
                                {tr(opt.label)}
                              </option>
                            ))}
                          </select>
                        </td>
                        <td>
                          <div className={s.masteryCell}>
                            <span className={s.masteryPill} data-mastery={mod.user_mastery_status}>
                              {tr(mod.user_mastery_label)}
                            </span>
                            <span className={s.evidenceSub}>
                              {mod.direct_evidence_count > 0
                                ? `${tr('直接证据')} ${mod.direct_evidence_count} · ${tr('跨日')} ${mod.independent_days}`
                                : tr('尚无独立证据')}
                            </span>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              {anchorCase.open_tensions.length > 0 && (
                <div className={s.tensionsBox}>
                  <div className={s.tensionsLabel}>
                    <AlertTriangle size={13} strokeWidth={1.5} aria-hidden="true" />
                    <span>{tr('当前暴露痛点 / 下章演进钩子')}</span>
                  </div>
                  <ul className={s.tensionList}>
                    {anchorCase.open_tensions.map((item, idx) => (
                      <li key={`${idx}-${item}`}>{item}</li>
                    ))}
                  </ul>
                </div>
              )}

              {anchorCase.history.length > 0 && (
                <details className={s.historyDetails}>
                  <summary className={s.historySummary}>
                    <History size={13} strokeWidth={1.5} aria-hidden="true" />
                    <span>
                      {tr('演进与深化记录')}（{anchorCase.history.length}）
                    </span>
                  </summary>
                  <ul className={s.historyList}>
                    {anchorCase.history.map(rev => (
                      <li key={rev.id} className={s.historyItem}>
                        <div className={s.historyItemHead}>
                          <span className={s.versionPill}>{rev.to_version_label}</span>
                          <span className={s.historyKind} data-kind={rev.change_kind}>
                            {tr(CHANGE_KIND_LABEL[rev.change_kind] ?? rev.change_kind)}
                          </span>
                          <span className={s.historyMeta}>
                            {rev.created_at ? rev.created_at.slice(0, 10) : ''}
                          </span>
                        </div>
                        {rev.trigger_problem && <p className={s.historyDesc}>{rev.trigger_problem}</p>}
                        {rev.user_summary && <p className={s.historyDesc}>{rev.user_summary}</p>}
                      </li>
                    ))}
                  </ul>
                </details>
              )}
            </>
          )}
        </>
      )}

      {/* Low-frequency manual override dialog (normally auto-routed by system & coach) */}
      <Dialog
        open={settingsOpen}
        onOpenChange={setSettingsOpen}
        width={32}
        title={tr('调整主线模式与偏好')}
        description={tr('默认由系统与教练根据目标和对话自动路由，仅在你想手动覆盖时调整。')}
        footer={
          <div className={s.settingsFooter}>
            <Button
              size="sm"
              variant="ghost"
              disabled={busy}
              onClick={() => void handleTogglePause('paused')}
            >
              <PauseCircle size={13} strokeWidth={1.5} aria-hidden="true" /> {tr('暂停自动跟随')}
            </Button>
            <div className={s.settingsFooterRight}>
              <Button size="sm" variant="ghost" onClick={() => setSettingsOpen(false)}>
                {tr('取消')}
              </Button>
              <Button size="sm" variant="primary" onClick={() => void handleSaveSettings()} loading={busy}>
                {tr('保存')}
              </Button>
            </div>
          </div>
        }
      >
        <div className={s.formStack}>
          <Field label={tr('案例名称')}>
            <Input value={editTitle} onChange={e => setEditTitle(e.target.value)} />
          </Field>
          <Field label={tr('主线模式')}>
            <select
              className={s.nativeSelect}
              value={editMode}
              onChange={e => setEditMode(e.target.value as AnchorCaseMode)}
            >
              {MODE_OPTIONS.map(opt => (
                <option key={opt.value} value={opt.value}>
                  {tr(opt.label)}
                </option>
              ))}
            </select>
          </Field>
          <Field label={tr('案例性质')}>
            <select
              className={s.nativeSelect}
              value={editOrigin}
              onChange={e => setEditOrigin(e.target.value as AnchorCaseOrigin)}
            >
              {ORIGIN_OPTIONS.map(opt => (
                <option key={opt.value} value={opt.value}>
                  {tr(opt.label)}
                </option>
              ))}
            </select>
          </Field>
        </div>
      </Dialog>

      <Dialog
        open={evolveOpen}
        onOpenChange={setEvolveOpen}
        width={34}
        title={tr('记录主线案例演进或原理深化')}
        description={tr('可升级案例版本、重构旧设计，或在仅深化原理理解时保持当前版本不变。')}
        footer={
          <>
            <Button size="sm" variant="ghost" onClick={() => setEvolveOpen(false)}>
              {tr('取消')}
            </Button>
            <Button size="sm" variant="primary" onClick={() => void handleSubmitEvolution()} loading={busy}>
              {tr('保存记录')}
            </Button>
          </>
        }
      >
        <div className={s.formStack}>
          <Field label={tr('本次变化类型')}>
            <select
              className={s.nativeSelect}
              value={changeKind}
              onChange={e => setChangeKind(e.target.value as 'evolve' | 'refactor' | 'no_case_change')}
            >
              <option value="evolve">{tr('案例演进（升级架构版本）')}</option>
              <option value="refactor">{tr('架构重构（修正旧设计）')}</option>
              <option value="no_case_change">{tr('原理深化（案例版本保持不变）')}</option>
            </select>
          </Field>

          <Field label={tr('触发问题或深化主题')}>
            <Input
              value={triggerProblem}
              onChange={e => setTriggerProblem(e.target.value)}
              placeholder={tr('例如：长对话导致前缀频繁变化，Prompt Cache 命中率下降')}
            />
          </Field>

          {changeKind !== 'no_case_change' && (
            <>
              <div className={s.twoCol}>
                <Field label={tr('关联模块')}>
                  <select
                    className={s.nativeSelect}
                    value={targetModuleKey}
                    onChange={e => {
                      const nextKey = e.target.value
                      setTargetModuleKey(nextKey)
                      const found = anchorCase.modules.find(m => m.key === nextKey)
                      if (found) setTargetDecision(found.design_decision)
                    }}
                  >
                    {anchorCase.modules.map(m => (
                      <option key={m.key} value={m.key}>
                        {m.name}
                      </option>
                    ))}
                  </select>
                </Field>
                <Field label={tr('演进后案例状态')}>
                  <select
                    className={s.nativeSelect}
                    value={targetModuleStatus}
                    onChange={e => setTargetModuleStatus(e.target.value as AnchorModuleCaseStatus)}
                  >
                    {CASE_STATUS_OPTIONS.map(opt => (
                      <option key={opt.value} value={opt.value}>
                        {tr(opt.label)}
                      </option>
                    ))}
                  </select>
                </Field>
              </div>
              <Field label={tr('新的设计决策')} optional>
                <Textarea
                  rows={2}
                  value={targetDecision}
                  onChange={e => setTargetDecision(e.target.value)}
                  placeholder={tr('记录选型理由与权衡条件，例如：固定系统提示词前缀 + 尾部动态注入摘要')}
                />
              </Field>
            </>
          )}

          <Field label={tr('我的理解总结')} optional>
            <Textarea
              rows={2}
              value={userSummary}
              onChange={e => setUserSummary(e.target.value)}
              placeholder={tr('用自己的话总结这轮对系统或底层原理的认知变化')}
            />
          </Field>
        </div>
      </Dialog>
    </section>
  )
}
