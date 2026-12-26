import { useEffect, useMemo, useState, type CSSProperties } from 'react'
import { useSearchParams } from 'react-router-dom'
import { JournalList } from './JournalList'
import { LearnerDnaCard } from './LearnerDnaCard'
import { tr, trf } from '../../i18n'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ArrowRight,
  Brain,
  CheckSquare,
  ChevronDown,
  ChevronRight,
  ChevronsDownUp,
  ChevronsUpDown,
  CircleDot,
  Download,
  History,
  Layers,
  Lock,
  LockOpen,
  MoreHorizontal,
  Pencil,
  RotateCcw,
  ScanSearch,
  Sparkles,
  Trash2,
  Undo2,
  X,
} from 'lucide-react'
import { Button, Checkbox, Confirm, Empty, IconButton, Menu, Notice, Skeleton, Tabs, toast, type MenuEntry } from '../../ui'
import {
  batchDeleteMemories,
  deleteMemory,
  exportLearnerDnaSkill,
  getLearnerDna,
  getMemoryCompactionOverview,
  listMemories,
  listMemoryConflicts,
  reviewMemoryCandidate,
  scanMemoryCompaction,
  updateMemory,
  type LearnerDnaResponse,
  type MemoryCompactionScanResponse,
  type MemoryConflict,
  type MemoryItem,
} from '../../services/memoryApi'
import { runAgentMemoryLearning } from '../../services/agentApi'
import { getApiErrorMessage } from '../../services/apiClient'
import { usePageChrome } from '../../app/shell/shellStore'
import { qk } from '../../app/queryClient'
import { shortDate } from '../../lib/dates'
import {
  STATE_META,
  confidenceLabel,
  groupMemories,
  isUserFacing,
  isUserFacingConflict,
  readableMemoryValue,
  sourceLabel,
  stagedWithoutConflicts,
  stateOf,
  viewOf,
  type MemoryView,
} from './memoryModel'
import { EditMemoryDialog, ProvenanceDrawer } from './MemoryPanels'
import { MemoryCompactionPanel } from './MemoryCompactionPanel'
import { CoachInsightsPanel } from './CoachInsightsPanel'
import s from './memory.module.css'

function tabToView(tab: string | null): MemoryView {
  if (tab === 'journal' || tab === 'staged' || tab === 'insights' || tab === 'archive') return tab
  return 'active'
}

export function MemoryPage() {
  const qc = useQueryClient()
  const list = useQuery({ queryKey: qk.memories, queryFn: listMemories, staleTime: 30_000 })
  const conflicts = useQuery({ queryKey: qk.memoryConflicts, queryFn: listMemoryConflicts, staleTime: 30_000 })
  const compaction = useQuery({
    queryKey: qk.memoryCompaction,
    queryFn: getMemoryCompactionOverview,
    staleTime: 30_000,
    retry: false,
  })
  const dnaQuery = useQuery<LearnerDnaResponse | null>({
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
  const [search, setSearch] = useSearchParams()
  const [view, setView] = useState<MemoryView>(() => tabToView(search.get('tab')))
  const tabParam = search.get('tab')
  useEffect(() => {
    setView(tabToView(tabParam))
  }, [tabParam])

  const [busy, setBusy] = useState<Record<number, boolean>>({})
  const [provenance, setProvenance] = useState<MemoryItem | null>(null)
  const [editing, setEditing] = useState<MemoryItem | null>(null)
  const [removing, setRemoving] = useState<{ id: number; label?: string } | null>(null)
  const [learning, setLearning] = useState(false)
  const [exportingSkill, setExportingSkill] = useState(false)
  const [scanningCompaction, setScanningCompaction] = useState(false)
  const [scanSummary, setScanSummary] = useState<MemoryCompactionScanResponse | null>(null)
  const [compactionExpanded, setCompactionExpanded] = useState<boolean | null>(null)

  const [selectMode, setSelectMode] = useState(false)
  const [selectedIds, setSelectedIds] = useState<Set<number>>(() => new Set())
  const [batchConfirmOpen, setBatchConfirmOpen] = useState(false)
  const [batchDeleting, setBatchDeleting] = useState(false)

  useEffect(() => {
    setSelectMode(false)
    setSelectedIds(new Set())
  }, [view])

  usePageChrome({ title: '长期记忆' })

  const items = useMemo(() => (list.data ?? []).filter(isUserFacing), [list.data])
  const conflictList = useMemo(
    () => (conflicts.data ?? []).filter(isUserFacingConflict),
    [conflicts.data],
  )
  const staged = useMemo(() => stagedWithoutConflicts(items, conflictList), [items, conflictList])
  const active = useMemo(() => items.filter(m => viewOf(m) === 'active'), [items])
  const archive = useMemo(() => items.filter(m => viewOf(m) === 'archive'), [items])
  const pendingCount = staged.length + conflictList.length
  const pendingCompactionCount = (compaction.data?.proposals ?? []).filter(p => p.status === 'pending').length
  const isCompactionExpanded = compactionExpanded ?? pendingCompactionCount > 0

  const currentTabIds = useMemo(() => {
    if (view === 'active') return active.map(m => m.id)
    if (view === 'archive') return archive.map(m => m.id)
    if (view === 'staged') {
      return [...conflictList.map(c => c.candidate_memory_id), ...staged.map(m => m.id)]
    }
    return []
  }, [view, active, archive, conflictList, staged])

  const selectedCount = useMemo(
    () => currentTabIds.filter(id => selectedIds.has(id)).length,
    [currentTabIds, selectedIds],
  )
  const allSelected = currentTabIds.length > 0 && selectedCount === currentTabIds.length

  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ['memory'] })
    void qc.invalidateQueries({ queryKey: qk.memoryCandidates })
    void qc.invalidateQueries({ queryKey: qk.coreProfile })
  }
  const patch = (m: MemoryItem) =>
    qc.setQueryData<MemoryItem[]>(qk.memories, prev => (prev ?? []).map(x => (x.id === m.id ? { ...x, ...m } : x)))
  const withBusy = async (id: number, fn: () => Promise<void>) => {
    setBusy(b => ({ ...b, [id]: true }))
    try {
      await fn()
    } finally {
      setBusy(b => ({ ...b, [id]: false }))
    }
  }

  const toggleSelectMode = () => {
    setSelectMode(v => !v)
    setSelectedIds(new Set())
  }

  const toggleId = (id: number, checked: boolean) => {
    setSelectedIds(prev => {
      const next = new Set(prev)
      if (checked) next.add(id)
      else next.delete(id)
      return next
    })
  }

  const toggleMany = (ids: number[], checked: boolean) => {
    setSelectedIds(prev => {
      const next = new Set(prev)
      for (const id of ids) {
        if (checked) next.add(id)
        else next.delete(id)
      }
      return next
    })
  }

  const toggleSelectAll = () => {
    if (allSelected) setSelectedIds(new Set())
    else setSelectedIds(new Set(currentTabIds))
  }

  const runBatchDelete = async () => {
    const ids = currentTabIds.filter(id => selectedIds.has(id))
    if (ids.length === 0) return
    setBatchDeleting(true)
    try {
      const res = await batchDeleteMemories(ids)
      if (!res) {
        toast.error(tr('批量删除失败，请稍后重试'))
        throw new Error('batch delete failed')
      }
      const deletedSet = new Set(res.deleted_ids)
      qc.setQueryData<MemoryItem[]>(qk.memories, prev => (prev ?? []).filter(x => !deletedSet.has(x.id)))
      qc.setQueryData<MemoryConflict[]>(
        qk.memoryConflicts,
        prev => (prev ?? []).filter(c => !deletedSet.has(c.candidate_memory_id)),
      )
      setSelectedIds(new Set())
      setSelectMode(false)
      toast.success(trf('已删除 {0} 条记忆', [res.deleted_count]))
      refresh()
    } finally {
      setBatchDeleting(false)
    }
  }

  const review = (id: number, decision: 'confirm' | 'ignore' | 'inaccurate', message: string) =>
    withBusy(id, async () => {
      const r = await reviewMemoryCandidate(id, decision, false)
      if (!r) {
        toast.error('没能处理这条记忆', { description: '它可能已经过期，或者被其他操作更新了。' })
        refresh()
        return
      }
      toast.success(message)
      refresh()
    })

  const setFlag = (m: MemoryItem, patchFields: { status?: string; is_locked?: number }, message: string) =>
    withBusy(m.id, async () => {
      const r = await updateMemory(m.id, {
        memory_value: m.memory_value,
        category: m.category,
        confidence: m.confidence,
        status: patchFields.status ?? m.status ?? 'active',
        is_locked: patchFields.is_locked ?? m.is_locked ?? 0,
      })
      if (!r) {
        toast.error('更新失败')
        return
      }
      patch(r)
      toast.success(message)
    })

  const runLearning = async () => {
    setLearning(true)
    try {
      const r = await runAgentMemoryLearning()
      if (!r) throw new Error('没能完成')
      toast.success(tr('学习活动已整理'), {
        description: trf('分析了 {0} 条学习活动，新增 {1} 条待确认的记忆。', [r.scanned_events ?? 0, r.staged ?? 0]),
      })
      refresh()
    } catch (error) {
      toast.error(getApiErrorMessage(error, '整理失败，请稍后重试'))
    } finally {
      setLearning(false)
    }
  }

  const runCompactionScan = async () => {
    if (view !== 'staged') {
      setView('staged')
      setSearch({ tab: 'staged' }, { replace: true })
    }
    setScanningCompaction(true)
    try {
      const res = await scanMemoryCompaction()
      if (!res) {
        toast.error(tr('记忆精简服务暂不可用，请稍后重试'))
        return
      }
      setScanSummary(res)
      setCompactionExpanded(true)
      qc.setQueryData(qk.memoryCompaction, {
        proposals: res.proposals,
        history: res.history,
        last_scanned_at: res.last_scanned_at,
      })
      refresh()
    } finally {
      setScanningCompaction(false)
    }
  }

  const loading = list.isLoading || conflicts.isLoading

  const compactionPanel = (
    <MemoryCompactionPanel
      overview={compaction.data}
      scanning={scanningCompaction}
      scanSummary={scanSummary}
      expanded={isCompactionExpanded}
      onExpandedChange={setCompactionExpanded}
      onScan={runCompactionScan}
      onMutated={refresh}
    />
  )

  const renderBatchBar = (extraLeft?: React.ReactNode) => {
    if (currentTabIds.length === 0) return null
    return (
      <div className={selectMode ? s.batchBar : s.ledgerToolbar}>
        <div className={s.batchBarLeft}>
          {selectMode ? (
            <>
              <Checkbox
                checked={allSelected}
                indeterminate={selectedCount > 0 && !allSelected}
                onCheckedChange={toggleSelectAll}
                label={allSelected ? tr('取消全选') : tr('全选当前页')}
              />
              <span className={s.batchCount}>{trf('已选 {0} 条', [selectedCount])}</span>
            </>
          ) : (
            extraLeft
          )}
        </div>
        <div className={s.batchBarRight}>
          {selectMode ? (
            <>
              {extraLeft}
              <Button size="sm" variant="ghost" onClick={toggleSelectMode}>
                取消
              </Button>
              <Button
                size="sm"
                variant="danger"
                icon={<Trash2 />}
                disabled={selectedCount === 0}
                loading={batchDeleting}
                onClick={() => setBatchConfirmOpen(true)}
              >
                {selectedCount > 0 ? trf('批量删除 ({0})', [selectedCount]) : tr('批量删除')}
              </Button>
            </>
          ) : (
            <Button size="sm" variant="ghost" icon={<CheckSquare />} onClick={toggleSelectMode}>
              批量管理
            </Button>
          )}
        </div>
      </div>
    )
  }

  return (
    <div className={s.page}>
      <header className={s.head}>
        <div>
          <h1 className={s.title}>长期记忆</h1>
          <p className={s.lead}>
            教练会在日常学习中自动记住你的习惯与偏好；只有影响方向的关键变动或说法冲突，才会请你决定。
            {!loading && !list.isError && (
              <>
                {' '}当前已记住 <strong>{active.length}</strong> 条
                {pendingCount > 0 && (
                  <>
                    ，<strong>{pendingCount}</strong> 项关键变动等你拍板
                  </>
                )}
                。
              </>
            )}
          </p>
        </div>
        <div className={s.headActions}>
          {Boolean(dnaQuery.data?.ready) && (
            <Button
              size="sm"
              variant="secondary"
              icon={<Download />}
              loading={exportingSkill}
              onClick={async () => {
                if (exportingSkill) return
                setExportingSkill(true)
                try {
                  const file = await exportLearnerDnaSkill()
                  toast.success(tr('已导出个人学习 DNA (SKILL.md)'), { description: file })
                } catch (err) {
                  toast.error(getApiErrorMessage(err, tr('导出学习 DNA 失败，请稍后重试')))
                } finally {
                  setExportingSkill(false)
                }
              }}
            >
              {tr('导出学习 DNA')}
            </Button>
          )}
          <Menu
            items={[
              {
                key: 'compaction',
                label: tr('精简合并重复记忆'),
                icon: <Layers />,
                disabled: scanningCompaction,
                onSelect: () => void runCompactionScan(),
              },
              {
                key: 'learn',
                label: tr('整理近期学习习惯'),
                icon: <Sparkles />,
                disabled: learning,
                onSelect: () => void runLearning(),
              },
            ]}
            trigger={
              <IconButton label={tr('更多操作')}>
                <MoreHorizontal />
              </IconButton>
            }
          />
        </div>
      </header>

      <LearnerDnaCard />

      <Tabs
        className={s.tabs}
        value={view}
        onValueChange={v => {
          setView(v)
          setSearch(v === 'active' ? {} : { tab: v }, { replace: true })
        }}
        ariaLabel="记忆视图"
        items={[
          { value: 'active', label: '已记住' },
          { value: 'staged', label: '需决策', count: pendingCount || undefined },
          { value: 'insights', label: '旁观者洞察' },
          { value: 'journal', label: '手记' },
          { value: 'archive', label: '已归档' },
        ]}
      />

      {view === 'insights' ? (
        <CoachInsightsPanel />
      ) : view === 'journal' ? (
        <JournalList />
      ) : loading ? (
        <div className={s.skel} aria-busy="true" aria-label="正在加载记忆">
          {[0, 1, 2, 3].map(i => (
            <Skeleton key={i} height={52} radius={10} />
          ))}
        </div>
      ) : list.isError || (view === 'staged' && conflicts.isError) ? (
        <Notice
          tone="danger"
          title="记忆没能加载"
          actions={
            <Button
              size="sm"
              onClick={() => {
                void list.refetch()
                void conflicts.refetch()
              }}
            >
              重试
            </Button>
          }
        >
          暂时连不上服务器，请稍后重试。
        </Notice>
      ) : view === 'staged' ? (
        <>
          {compactionPanel}
          {pendingCount === 0 && pendingCompactionCount === 0 ? (
            <Empty
              icon={<Brain />}
              title="暂时没有需要你拍板的变动"
              body="常规学习偏好与习惯会自动沉淀生效；只有涉及长期方向变化或新旧说法冲突时，才会出现在这里。"
            />
          ) : pendingCount === 0 ? null : (
            <>
              {renderBatchBar()}
              {conflictList.length > 0 && (
                <section className={s.section} aria-labelledby="conflicts-title">
                  <div className={s.sectionHead}>
                    <h2 id="conflicts-title" className={s.sectionTitle}>
                      说法变了
                    </h2>
                    <span className={s.sectionMeta}>同一件事出现了新旧两种说法，选一个作数</span>
                  </div>
                  {conflictList.map((c, i) => (
                    <ConflictCard
                      key={c.candidate_memory_id}
                      conflict={c}
                      index={i}
                      busy={Boolean(busy[c.candidate_memory_id])}
                      selectMode={selectMode}
                      selected={selectedIds.has(c.candidate_memory_id)}
                      onToggleSelect={checked => toggleId(c.candidate_memory_id, checked)}
                      onAccept={() => void review(c.candidate_memory_id, 'confirm', '已采用新说法，旧的保留在历史里')}
                      onKeep={() => void review(c.candidate_memory_id, 'inaccurate', '已保留原来的说法')}
                      onDelete={() => setRemoving({ id: c.candidate_memory_id })}
                    />
                  ))}
                </section>
              )}
              {staged.length > 0 && (
                <section className={s.section} aria-labelledby="staged-title">
                  <div className={s.sectionHead}>
                    <h2 id="staged-title" className={s.sectionTitle}>
                      新发现
                    </h2>
                    <span className={s.sectionMeta}>确认后教练才会用它</span>
                  </div>
                  <Ledger
                    items={staged}
                    busy={busy}
                    selectMode={selectMode}
                    selectedIds={selectedIds}
                    onToggleSelect={toggleId}
                    onProvenance={setProvenance}
                    renderActions={m => (
                      <>
                        <Button size="sm" variant="primary" loading={busy[m.id]} onClick={() => void review(m.id, 'confirm', '已确认')}>
                          确认
                        </Button>
                        <Button size="sm" variant="ghost" disabled={busy[m.id]} onClick={() => void review(m.id, 'inaccurate', '已标记为不准确')}>
                          不准确
                        </Button>
                        <IconButton label="查看来源" size="sm" onClick={() => setProvenance(m)}>
                          <ScanSearch />
                        </IconButton>
                        <IconButton label="删除" size="sm" disabled={busy[m.id]} onClick={() => setRemoving({ id: m.id })}>
                          <Trash2 />
                        </IconButton>
                      </>
                    )}
                  />
                </section>
              )}
            </>
          )}
        </>
      ) : view === 'active' ? (
        <>
          {active.length === 0 ? (
            <Empty
              icon={<Brain />}
              title="还没有生效的记忆"
              body="和教练多聊几次、完成几轮复习后，它会从中总结出你的目标、偏好和薄弱点，确认后记在这里。"
              actions={
                <Button variant="secondary" icon={<Sparkles />} loading={learning} onClick={() => void runLearning()}>
                  现在整理一次
                </Button>
              }
            />
          ) : (
            <GroupedLedger
              items={active}
              busy={busy}
              selectMode={selectMode}
              selectedIds={selectedIds}
              onToggleSelect={toggleId}
              onToggleGroupSelect={toggleMany}
              renderToolbar={collapseControl => renderBatchBar(collapseControl)}
              onProvenance={setProvenance}
              menuFor={m => [
                ...(m.category === 'agent_feedback' ? [] : [{ key: 'edit', label: '修正', icon: <Pencil />, onSelect: () => setEditing(m) }]),
                m.is_locked
                  ? { key: 'unlock', label: '解除锁定', icon: <LockOpen />, onSelect: () => void setFlag(m, { is_locked: 0 }, '已解除锁定') }
                  : { key: 'lock', label: '锁定，不许自动改写', icon: <Lock />, onSelect: () => void setFlag(m, { is_locked: 1 }, '已锁定') },
                { key: 'source', label: '查看来源', icon: <History />, onSelect: () => setProvenance(m) },
                { key: 'sep', type: 'separator' },
                { key: 'ignore', label: '先不用这条', icon: <X />, onSelect: () => void setFlag(m, { status: 'ignored' }, '教练不会再参考这条') },
                { key: 'delete', label: '删除', icon: <Trash2 />, tone: 'danger', onSelect: () => setRemoving({ id: m.id }) },
              ]}
            />
          )}
        </>
      ) : archive.length === 0 ? (
        <Empty icon={<History />} title="没有归档的记忆" body="被忽略、过期或被新说法取代的记忆会留在这里，随时可以恢复。" />
      ) : (
        <GroupedLedger
          items={archive}
          busy={busy}
          selectMode={selectMode}
          selectedIds={selectedIds}
          onToggleSelect={toggleId}
          onToggleGroupSelect={toggleMany}
          renderToolbar={collapseControl => renderBatchBar(collapseControl)}
          onProvenance={setProvenance}
          menuFor={m => [
            ...(stateOf(m) === 'ignored'
              ? [{ key: 'restore', label: '恢复使用', icon: <Undo2 />, onSelect: () => void setFlag(m, { status: 'active' }, '已恢复') } as MenuEntry]
              : []),
            { key: 'source', label: '查看来源', icon: <History />, onSelect: () => setProvenance(m) },
            { key: 'sep', type: 'separator' },
            { key: 'delete', label: '删除', icon: <Trash2 />, tone: 'danger', onSelect: () => setRemoving({ id: m.id }) },
          ]}
        />
      )}

      <ProvenanceDrawer memory={provenance} onOpenChange={v => !v && setProvenance(null)} />
      <EditMemoryDialog
        memory={editing}
        onOpenChange={v => !v && setEditing(null)}
        onSaved={m => {
          patch(m)
          refresh()
        }}
      />
      <Confirm
        open={Boolean(removing)}
        onOpenChange={v => !v && setRemoving(null)}
        tone="danger"
        title="删除这条记忆？"
        description="删除后教练不再知道这件事，它的变化记录也会一起删除。只是暂时不想用的话，可以选择“先不用这条”。"
        confirmLabel="删除"
        onConfirm={async () => {
          if (!removing) return
          const ok = await deleteMemory(removing.id)
          if (!ok) {
            toast.error('删除失败')
            throw new Error('delete failed')
          }
          qc.setQueryData<MemoryItem[]>(qk.memories, prev => (prev ?? []).filter(x => x.id !== removing.id))
          qc.setQueryData<MemoryConflict[]>(
            qk.memoryConflicts,
            prev => (prev ?? []).filter(c => c.candidate_memory_id !== removing.id),
          )
          setSelectedIds(prev => {
            const next = new Set(prev)
            next.delete(removing.id)
            return next
          })
          toast.success('已删除')
          refresh()
        }}
      />
      <Confirm
        open={batchConfirmOpen}
        onOpenChange={setBatchConfirmOpen}
        tone="danger"
        title={trf('删除选中的 {0} 条记忆？', [selectedCount])}
        description={tr('删除后教练不再知道这些条目，关联的变化记录也会一起清除且不可恢复。')}
        confirmLabel={tr('批量删除')}
        onConfirm={runBatchDelete}
      />
    </div>
  )
}

/* ============================================================================
   Conflict: then vs. now, side by side
   ============================================================================ */
function ConflictCard({
  conflict,
  index,
  busy,
  selectMode,
  selected,
  onToggleSelect,
  onAccept,
  onKeep,
  onDelete,
}: {
  conflict: MemoryConflict
  index: number
  busy: boolean
  selectMode: boolean
  selected: boolean
  onToggleSelect: (checked: boolean) => void
  onAccept: () => void
  onKeep: () => void
  onDelete: () => void
}) {
  return (
    <article
      className={s.conflict}
      data-selected={selected || undefined}
      style={{ '--i': index } as CSSProperties}
      aria-label="说法冲突"
    >
      <div className={s.conflictHead}>
        {selectMode && (
          <Checkbox
            checked={selected}
            onCheckedChange={onToggleSelect}
            label={<span className={s.srOnly}>{conflict.candidate.value}</span>}
          />
        )}
        <RotateCcw aria-hidden />
        <span>
          {sourceLabel(conflict.candidate.source_type)} · {conflict.candidate.observed_at ? shortDate(conflict.candidate.observed_at) : ''}
        </span>
        {!selectMode && (
          <span className={s.conflictHeadRight}>
            <IconButton label={tr('删除这条待决策项')} size="sm" disabled={busy} onClick={onDelete}>
              <Trash2 />
            </IconButton>
          </span>
        )}
      </div>
      <div className={s.versus}>
        <div className={s.side} data-side="old">
          <span className={s.sideLabel}>现在教练相信</span>
          <p className={s.sideValue}>{conflict.current.value}</p>
          <span className={s.sideMeta}>{conflict.current.observed_at ? `${shortDate(conflict.current.observed_at)} 记下` : ''}</span>
        </div>
        <span className={s.arrow} aria-hidden>
          <ArrowRight />
        </span>
        <div className={s.side} data-side="new">
          <span className={s.sideLabel}>最近观察到</span>
          <p className={s.sideValue}>{conflict.candidate.value}</p>
          <span className={s.sideMeta}>{confidenceLabel(conflict.candidate.confidence)}</span>
        </div>
      </div>
      <div className={s.conflictActions}>
        <Button size="sm" variant="ghost" disabled={busy} onClick={onKeep}>
          保留原来的
        </Button>
        <Button size="sm" variant="primary" loading={busy} onClick={onAccept}>
          采用新说法
        </Button>
      </div>
    </article>
  )
}

/* ============================================================================
   Ledger (with collapsible category groups & optional batch checkboxes)
   ============================================================================ */
function GroupedLedger({
  items,
  busy,
  selectMode,
  selectedIds,
  onToggleSelect,
  onToggleGroupSelect,
  renderToolbar,
  onProvenance,
  menuFor,
}: {
  items: MemoryItem[]
  busy: Record<number, boolean>
  selectMode: boolean
  selectedIds: Set<number>
  onToggleSelect: (id: number, checked: boolean) => void
  onToggleGroupSelect: (ids: number[], checked: boolean) => void
  renderToolbar: (collapseControl: React.ReactNode) => React.ReactNode
  onProvenance: (m: MemoryItem) => void
  menuFor: (m: MemoryItem) => MenuEntry[]
}) {
  const groups = useMemo(() => groupMemories(items), [items])
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({})

  const allCollapsed = groups.length > 0 && groups.every(g => Boolean(collapsed[g.label]))

  const toggleGroup = (label: string) => {
    setCollapsed(prev => ({ ...prev, [label]: !prev[label] }))
  }

  const toggleAllGroups = () => {
    if (allCollapsed) {
      setCollapsed({})
    } else {
      const next: Record<string, boolean> = {}
      for (const g of groups) next[g.label] = true
      setCollapsed(next)
    }
  }

  const collapseControl = groups.length > 1 ? (
    <Button
      size="sm"
      variant="ghost"
      icon={allCollapsed ? <ChevronsUpDown /> : <ChevronsDownUp />}
      onClick={toggleAllGroups}
    >
      {allCollapsed ? '全部展开' : '全部收起'}
    </Button>
  ) : null

  return (
    <>
      {renderToolbar(collapseControl)}
      {groups.map(g => {
        const isCollapsed = Boolean(collapsed[g.label])
        const groupIds = g.items.map(m => m.id)
        const groupSelectedCount = groupIds.filter(id => selectedIds.has(id)).length
        const groupAllSelected = groupIds.length > 0 && groupSelectedCount === groupIds.length

        return (
          <section key={g.label} className={s.group} aria-label={g.label}>
            <div className={s.groupHeaderBar}>
              {selectMode && (
                <Checkbox
                  checked={groupAllSelected}
                  indeterminate={groupSelectedCount > 0 && !groupAllSelected}
                  onCheckedChange={checked => onToggleGroupSelect(groupIds, checked)}
                  label={<span className={s.srOnly}>{trf('全选「{0}」分组', [g.label])}</span>}
                />
              )}
              <button
                type="button"
                className={s.groupToggle}
                aria-expanded={!isCollapsed}
                onClick={() => toggleGroup(g.label)}
              >
                <span className={s.groupChevron} aria-hidden>
                  {isCollapsed ? <ChevronRight /> : <ChevronDown />}
                </span>
                <span className={s.groupLabel}>{g.label}</span>
                <span className={s.groupCount}>{g.items.length}</span>
                <span className={s.groupHint}>{isCollapsed ? tr('点击展开') : tr('收起')}</span>
              </button>
            </div>
            {!isCollapsed && (
              <Ledger
                items={g.items}
                busy={busy}
                selectMode={selectMode}
                selectedIds={selectedIds}
                onToggleSelect={onToggleSelect}
                onProvenance={onProvenance}
                renderActions={m => (
                  <Menu
                    items={menuFor(m)}
                    trigger={
                      <IconButton label="操作" size="sm" disabled={busy[m.id]}>
                        <MoreHorizontal />
                      </IconButton>
                    }
                  />
                )}
              />
            )}
          </section>
        )
      })}
    </>
  )
}

function Ledger({
  items,
  busy,
  selectMode,
  selectedIds,
  onToggleSelect,
  onProvenance,
  renderActions,
}: {
  items: MemoryItem[]
  busy: Record<number, boolean>
  selectMode: boolean
  selectedIds: Set<number>
  onToggleSelect: (id: number, checked: boolean) => void
  onProvenance: (m: MemoryItem) => void
  renderActions: (m: MemoryItem) => React.ReactNode
}) {
  return (
    <ul className={s.list}>
      {items.map(m => {
        const st = stateOf(m)
        const selected = selectedIds.has(m.id)
        const isCrossChapterAutoHabit =
          st === 'active' &&
          m.confirmed_by === 'auto' &&
          (m.category === 'style' || m.category === 'habit' || m.category === 'preference') &&
          m.memory_type !== 'episodic'
        return (
          <li
            key={m.id}
            className={s.entry}
            data-state={st}
            data-locked={m.is_locked ? true : undefined}
            data-selected={selected || undefined}
            aria-busy={busy[m.id] || undefined}
          >
            {selectMode ? (
              <span className={s.bullet}>
                <Checkbox
                  checked={selected}
                  onCheckedChange={checked => onToggleSelect(m.id, checked)}
                  label={<span className={s.srOnly}>{readableMemoryValue(m)}</span>}
                />
              </span>
            ) : (
              <span className={s.bullet} aria-hidden>
                {m.is_locked ? <Lock /> : <CircleDot />}
              </span>
            )}
            <div>
              <p className={s.value}>{readableMemoryValue(m)}</p>
              <div className={s.meta}>
                {st !== 'active' && <span style={{ fontWeight: 560 }}>{STATE_META[st].label}</span>}
                {isCrossChapterAutoHabit && (
                  <span
                    className={s.autoHabitBadge}
                    title={tr('该习惯已跨章节自动生效，可随时在右侧菜单选择「先不用这条」停用')}
                  >
                    {tr('跨章自动沿用')}
                  </span>
                )}
                <span>{confidenceLabel(m.confidence)}</span>
                <span>{m.source_type === 'sleep_consolidation' ? `睡眠整理 · ${String(m.source_id ?? '').split(':')[1] ?? ''}` : sourceLabel(m.source_type)}</span>
                {m.last_seen_at && <span>{shortDate(m.last_seen_at)}</span>}
                {m.expires_at && <span>到 {shortDate(m.expires_at)} 失效</span>}
                <button
                  type="button"
                  onClick={() => onProvenance(m)}
                  style={{ padding: 0, border: 0, background: 'none', color: 'var(--mx-ink-text)', font: 'inherit', cursor: 'pointer' }}
                >
                  来源
                </button>
              </div>
            </div>
            <span className={s.actions}>{!selectMode && renderActions(m)}</span>
          </li>
        )
      })}
    </ul>
  )
}
