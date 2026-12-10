import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { CheckSquare, NotebookPen, Trash2 } from 'lucide-react'
import { Button, Checkbox, Confirm, Empty, toast } from '../../ui'
import {
  batchDeleteCoachJournals,
  deleteCoachJournal,
  listCoachJournals,
  restoreSleepMemory,
  undoSleepMemory,
  type CoachJournal,
  type RememberedMemory,
} from '../../services/coachJournalApi'
import { tr, trf } from '../../i18n'
import { useAuthStore } from '../../stores/authStore'
import s from './journalList.module.css'

export function JournalList() {
  const qc = useQueryClient()
  const userId = useAuthStore(st => st.user?.id)
  const [offset, setOffset] = useState(0)
  const [entries, setEntries] = useState<CoachJournal[]>([])
  const [removing, setRemoving] = useState<CoachJournal | null>(null)
  const [, setBusy] = useState(false)
  const [selectMode, setSelectMode] = useState(false)
  const [selectedIds, setSelectedIds] = useState<Set<number>>(() => new Set())
  const [batchConfirmOpen, setBatchConfirmOpen] = useState(false)
  const [batchDeleting, setBatchDeleting] = useState(false)

  const page = useQuery({
    queryKey: ['coach', 'journal', 'list', userId, offset],
    queryFn: () => listCoachJournals(offset),
    enabled: userId != null,
    staleTime: 30_000,
  })
  const current = page.data?.items ?? []
  const visible = [...entries, ...current].filter((r, i, arr) => arr.findIndex(x => x.id === r.id) === i)
  const visibleIds = visible.map(e => e.id)
  const selectedCount = visibleIds.filter(id => selectedIds.has(id)).length
  const allSelected = visibleIds.length > 0 && selectedCount === visibleIds.length

  const toggleSelectMode = () => {
    setSelectMode(v => !v)
    setSelectedIds(new Set())
  }

  const toggleEntry = (id: number, checked: boolean) => {
    setSelectedIds(prev => {
      const next = new Set(prev)
      if (checked) next.add(id)
      else next.delete(id)
      return next
    })
  }

  const toggleSelectAll = () => {
    if (allSelected) setSelectedIds(new Set())
    else setSelectedIds(new Set(visibleIds))
  }

  const deleteEntry = async () => {
    if (!removing) return
    setBusy(true)
    try {
      await deleteCoachJournal(removing.id)
      setEntries(v => v.filter(x => x.id !== removing.id))
      setSelectedIds(prev => {
        const next = new Set(prev)
        next.delete(removing.id)
        return next
      })
      await qc.invalidateQueries({ queryKey: ['coach', 'journal'] })
      toast.success(tr('手记已删除'))
    } catch {
      toast.error(tr('删除失败，请重试'))
    } finally {
      setRemoving(null)
      setBusy(false)
    }
  }

  const batchDelete = async () => {
    const ids = visibleIds.filter(id => selectedIds.has(id))
    if (ids.length === 0) return
    setBatchDeleting(true)
    try {
      const res = await batchDeleteCoachJournals(ids)
      const deletedSet = new Set(res.deleted_ids)
      setEntries(v => v.filter(x => !deletedSet.has(x.id)))
      setSelectedIds(new Set())
      setSelectMode(false)
      await qc.invalidateQueries({ queryKey: ['coach', 'journal'] })
      toast.success(trf('已删除 {0} 篇手记', [res.deleted_count]))
    } catch {
      toast.error(tr('批量删除失败，请重试'))
      throw new Error('batch delete journals failed')
    } finally {
      setBatchDeleting(false)
    }
  }

  const undo = async (entry: CoachJournal, memory: RememberedMemory) => {
    setEntries(v => [...v.filter(x => x.id !== entry.id), { ...entry, remembered: entry.remembered.filter(m => m.id !== memory.id) }])
    try {
      await undoSleepMemory(memory.id)
      await qc.invalidateQueries({ queryKey: ['coach', 'journal'] })
      toast.success(tr('已撤销，30 天内不会再提这件事'), {
        duration: 5000,
        actions: [{ label: tr('撤回'), onClick: () => void restore(memory, entry.id) }],
      })
    } catch {
      setEntries(v => v.map(x => (x.id === entry.id ? entry : x)))
      toast.error(tr('撤销没成功，请再试一次'))
      await qc.invalidateQueries({ queryKey: ['coach', 'journal'] })
    }
  }

  const restore = async (memory: RememberedMemory, journalId: number) => {
    try {
      await restoreSleepMemory(memory.id)
      setEntries(v => v.map(x => (x.id === journalId ? { ...x, remembered: [...x.remembered, memory] } : x)))
      await qc.invalidateQueries({ queryKey: ['coach', 'journal'] })
    } catch {
      toast.error(tr('恢复失败'))
    }
  }

  if (page.isError) return <p role="alert">{tr('手记加载失败，请重试')} <Button onClick={() => void page.refetch()}>{tr('重试')}</Button></p>
  if (page.isLoading && !entries.length) return <p aria-busy="true">{tr('正在加载手记')}</p>
  if (!visible.length) return <Empty icon={<NotebookPen />} title={tr('还没有手记')} body={tr('完成一天的学习后，教练会在晚上写一段手记。')} />

  return (
    <section className={s.list} aria-label={tr('手记')}>
      <div className={s.toolbar}>
        {selectMode ? (
          <>
            <div className={s.toolbarLeft}>
              <Checkbox
                checked={allSelected}
                indeterminate={selectedCount > 0 && !allSelected}
                onCheckedChange={toggleSelectAll}
                label={allSelected ? tr('取消全选') : tr('全选当前列表')}
              />
              <span className={s.count}>{trf('已选 {0} 条', [selectedCount])}</span>
            </div>
            <div className={s.toolbarRight}>
              <Button size="sm" variant="ghost" onClick={toggleSelectMode}>
                {tr('取消')}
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
            </div>
          </>
        ) : (
          <div className={s.toolbarRight}>
            <Button size="sm" variant="ghost" icon={<CheckSquare />} onClick={toggleSelectMode}>
              {tr('批量管理')}
            </Button>
          </div>
        )}
      </div>

      {visible.map(entry => {
        const checked = selectedIds.has(entry.id)
        return (
          <article className={s.entry} key={entry.id} data-selected={checked || undefined}>
            <header className={s.head}>
              {selectMode && (
                <Checkbox
                  checked={checked}
                  onCheckedChange={v => toggleEntry(entry.id, v)}
                  label={<span className={s.srOnly}>{entry.local_date}</span>}
                />
              )}
              <time dateTime={entry.local_date}>{entry.local_date}</time>
              <span className={s.mode} title={tr('数字和概念都来自你的学习记录')}>
                {entry.mode === 'model' ? tr('AI 润色') : tr('模板')}
              </span>
              {!selectMode && (
                <button type="button" aria-label={tr('删除手记')} className={s.delete} onClick={() => setRemoving(entry)}>
                  <Trash2 size={16} />
                </button>
              )}
            </header>
            <p>{entry.body}</p>
            <div className={s.chips}>
              {(entry.evidence_refs ?? []).slice(0, 8).map(e => (
                <span title={`${e.source} · ${e.version}`} key={`${e.source}:${e.version}`}>
                  {e.label ?? e.source}
                </span>
              ))}
            </div>
            {(entry.remembered?.length > 0 || entry.pending_count > 0) && (
              <div className={s.memories}>
                <strong>{tr('当晚记住了')}</strong>
                <div className={s.chips}>
                  {(entry.remembered ?? []).map(memory => (
                    <span key={memory.id} title={memory.value}>
                      {memory.value}{' '}
                      <button type="button" onClick={() => void undo(entry, memory)} aria-label={tr('不记这条')}>
                        ×
                      </button>
                    </span>
                  ))}
                </div>
                {entry.pending_count > 0 && <small>{entry.pending_count} {tr('条等你确认')}</small>}
              </div>
            )}
          </article>
        )
      })}
      {visible.length < (page.data?.total ?? 0) && (
        <Button variant="secondary" onClick={() => { setEntries(visible); setOffset(v => v + 30) }}>
          {tr('加载更多')}
        </Button>
      )}
      <Confirm
        open={Boolean(removing)}
        onOpenChange={open => !open && setRemoving(null)}
        tone="danger"
        title={tr('删除手记？')}
        description={tr('删除后不可恢复，学习记录本身不受影响。')}
        confirmLabel={tr('删除')}
        onConfirm={() => void deleteEntry()}
      />
      <Confirm
        open={batchConfirmOpen}
        onOpenChange={setBatchConfirmOpen}
        tone="danger"
        title={trf('删除选中的 {0} 篇手记？', [selectedCount])}
        description={tr('删除后不可恢复，学习记录本身不受影响。')}
        confirmLabel={tr('批量删除')}
        onConfirm={batchDelete}
      />
    </section>
  )
}
