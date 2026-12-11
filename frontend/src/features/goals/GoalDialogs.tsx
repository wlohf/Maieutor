import { useEffect, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Plus, Trash2 } from 'lucide-react'
import { Button, Dialog, Field, IconButton, Input, Notice, Select, Skeleton, Textarea, toast } from '../../ui'
import type { OfflineGoalItem } from '../../hooks/useOfflineGoals'
import type { OfflineGoalTaskItem } from '../../hooks/useOfflineGoalTasks'
import { listMaterials } from '../../services/materialApi'
import { createGoalPlan, createGoalTask } from '../../services/goalApi'
import { getApiErrorMessage } from '../../services/apiClient'
import { qk } from '../../app/queryClient'
import { TASK_TYPES, taskTypeLabel } from './taskTree'
import s from './goals.module.css'

const NO_MATERIAL = '__none__'
const FOLDER_PREFIX = 'folder:'
const FILE_PREFIX = 'file:'
const NO_PARENT = '__root__'

function normalizeFolderPath(raw: string): string {
  return raw
    .replace(/\\/g, '/')
    .split('/')
    .map(seg => seg.trim())
    .filter(Boolean)
    .join('/')
}

function extractFolderChoices(materials: Array<{ title: string }>): Array<{ path: string; count: number }> {
  const counts = new Map<string, number>()
  for (const item of materials) {
    const parts = item.title
      .replace(/\\/g, '/')
      .split('/')
      .map(seg => seg.trim())
      .filter(Boolean)
    if (parts.length <= 1) continue
    const folderParts = parts.slice(0, -1)
    for (let depth = 1; depth <= folderParts.length; depth++) {
      const prefix = folderParts.slice(0, depth).join('/')
      counts.set(prefix, (counts.get(prefix) ?? 0) + 1)
    }
  }
  return [...counts.entries()]
    .map(([path, count]) => ({ path, count }))
    .sort((a, b) => a.path.localeCompare(b.path, 'zh-Hans-CN', { numeric: true }))
}

/* ============================================================================
   Goal — create or edit
   ========================================================================== */
export interface GoalDraft {
  title: string
  description?: string
  deadline?: string
  material_id?: number | null
  folder_path?: string | null
}

export function GoalDialog({
  open,
  onOpenChange,
  goal,
  onSubmit,
}: {
  open: boolean
  onOpenChange: (v: boolean) => void
  goal?: OfflineGoalItem | null
  onSubmit: (draft: GoalDraft) => Promise<void>
}) {
  const editing = Boolean(goal)
  const [title, setTitle] = useState('')
  const [description, setDescription] = useState('')
  const [deadline, setDeadline] = useState('')
  const [material, setMaterial] = useState(NO_MATERIAL)
  const [touched, setTouched] = useState(false)
  const [busy, setBusy] = useState(false)
  const materials = useQuery({
    queryKey: qk.materials,
    queryFn: () => listMaterials(500),
    enabled: open,
    staleTime: 60_000,
  })

  const folderChoices = useMemo(
    () => extractFolderChoices(materials.data ?? []),
    [materials.data],
  )

  useEffect(() => {
    if (!open) return
    setTitle(goal?.title ?? '')
    setDescription(goal?.description ?? '')
    setDeadline(goal?.deadline?.slice(0, 10) ?? '')
    if (goal?.folder_path) {
      setMaterial(`${FOLDER_PREFIX}${normalizeFolderPath(goal.folder_path)}`)
    } else if (goal?.material_id != null) {
      setMaterial(`${FILE_PREFIX}${goal.material_id}`)
    } else {
      setMaterial(NO_MATERIAL)
    }
    setTouched(false)
  }, [open, goal])

  const bindingOptions = useMemo(() => {
    const opts: Array<{ value: string; label: string }> = [
      { value: NO_MATERIAL, label: '暂不绑定' },
    ]
    const seenFolders = new Set<string>()
    for (const folder of folderChoices) {
      seenFolders.add(folder.path)
      opts.push({
        value: `${FOLDER_PREFIX}${folder.path}`,
        label: `文件夹：${folder.path}（${folder.count} 份资料）`,
      })
    }
    if (goal?.folder_path) {
      const existing = normalizeFolderPath(goal.folder_path)
      if (existing && !seenFolders.has(existing)) {
        opts.push({
          value: `${FOLDER_PREFIX}${existing}`,
          label: `文件夹：${existing}`,
        })
      }
    }
    for (const m of materials.data ?? []) {
      opts.push({ value: `${FILE_PREFIX}${m.id}`, label: m.title })
    }
    return opts
  }, [folderChoices, goal?.folder_path, materials.data])

  const invalid = touched && !title.trim()
  const submit = async () => {
    setTouched(true)
    if (!title.trim()) return
    setBusy(true)
    try {
      let material_id: number | null | undefined = editing ? null : undefined
      let folder_path: string | null | undefined = editing ? null : undefined
      if (material.startsWith(FOLDER_PREFIX)) {
        folder_path = material.slice(FOLDER_PREFIX.length)
        material_id = editing ? null : undefined
      } else if (material.startsWith(FILE_PREFIX)) {
        material_id = Number(material.slice(FILE_PREFIX.length))
        folder_path = editing ? null : undefined
      }
      await onSubmit({
        title: title.trim(),
        description: description.trim() || undefined,
        deadline: deadline || undefined,
        material_id,
        folder_path,
      })
      onOpenChange(false)
    } catch (error) {
      toast.error(getApiErrorMessage(error, editing ? '保存目标失败' : '创建目标失败'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={editing ? '编辑目标' : '新建目标'}
      description={editing ? undefined : '一个目标对应一段有截止日期的学习。绑定资料或整个文件夹后，可以按章节自动排出每周任务。'}
      width={34}
      footer={
        <>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>
            取消
          </Button>
          <Button variant="primary" loading={busy} onClick={() => void submit()}>
            {editing ? '保存' : '创建目标'}
          </Button>
        </>
      }
    >
      <form
        className={s.form}
        onSubmit={e => {
          e.preventDefault()
          void submit()
        }}
      >
        <Field label="目标" htmlFor="goal-title" error={invalid ? '请写下目标是什么' : undefined}>
          <Input
            id="goal-title"
            autoFocus
            value={title}
            invalid={invalid}
            placeholder="例如：六级阅读稳定在 200 分以上"
            onChange={e => setTitle(e.target.value)}
          />
        </Field>
        <Field label="为什么 / 达成标准" htmlFor="goal-desc" optional hint="写清楚怎样算完成，教练会据此判断进度。">
          <Textarea
            id="goal-desc"
            autoGrow
            maxHeight={200}
            rows={2}
            value={description}
            placeholder="例如：能在 40 分钟内做完一套阅读，错题不超过 5 道"
            onChange={e => setDescription(e.target.value)}
          />
        </Field>
        <div className={s.formRow}>
          <Field label="截止日期" htmlFor="goal-deadline" optional>
            <Input id="goal-deadline" type="date" value={deadline} onChange={e => setDeadline(e.target.value)} />
          </Field>
          <Field label="学习资料 / 文件夹" optional htmlFor="goal-material">
            {materials.isLoading ? (
              <Skeleton height={36} radius={7} />
            ) : (
              <Select
                id="goal-material"
                ariaLabel="学习资料 / 文件夹"
                value={material}
                onValueChange={setMaterial}
                options={bindingOptions}
              />
            )}
          </Field>
        </div>
        <button type="submit" hidden aria-hidden tabIndex={-1} />
      </form>
    </Dialog>
  )
}

/* ============================================================================
   Task / milestone — create or edit
   ========================================================================== */
export interface TaskDraft {
  title: string
  task_type: string
  planned_date?: string
  parent_task_id: number | null
  description?: string
}

export function TaskDialog({
  open,
  onOpenChange,
  mode,
  task,
  parentId,
  tasks,
  onSubmit,
}: {
  open: boolean
  onOpenChange: (v: boolean) => void
  mode: 'task' | 'milestone'
  task?: OfflineGoalTaskItem | null
  parentId?: number | null
  tasks: OfflineGoalTaskItem[]
  onSubmit: (draft: TaskDraft) => Promise<void>
}) {
  const editing = Boolean(task)
  const isMilestone = mode === 'milestone'
  const [title, setTitle] = useState('')
  const [type, setType] = useState('learn')
  const [date, setDate] = useState('')
  const [parent, setParent] = useState(NO_PARENT)
  const [touched, setTouched] = useState(false)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (!open) return
    setTitle(task?.title ?? '')
    setType(task?.task_type && task.task_type !== 'milestone' ? task.task_type : 'learn')
    setDate(task?.planned_date?.slice(0, 10) ?? '')
    const p = task ? task.parent_task_id : parentId
    setParent(p != null ? String(p) : NO_PARENT)
    setTouched(false)
  }, [open, task, parentId])

  // Only synced tasks have the server id a parent link needs; never offer
  // the task itself or its own descendants as its parent.
  const parentOptions = useMemo(() => {
    if (isMilestone) return []
    const blocked = new Set<number>()
    if (task?._serverId != null) {
      blocked.add(task._serverId)
      let grew = true
      while (grew) {
        grew = false
        for (const t of tasks) {
          if (t._serverId != null && t.parent_task_id != null && blocked.has(t.parent_task_id) && !blocked.has(t._serverId)) {
            blocked.add(t._serverId)
            grew = true
          }
        }
      }
    }
    return tasks
      .filter(t => t._serverId != null && !blocked.has(t._serverId))
      .map(t => ({ value: String(t._serverId), label: `${taskTypeLabel(t.task_type)} · ${t.title}` }))
  }, [isMilestone, task, tasks])

  const invalid = touched && !title.trim()
  const submit = async () => {
    setTouched(true)
    if (!title.trim()) return
    setBusy(true)
    try {
      await onSubmit({
        title: title.trim(),
        task_type: isMilestone ? 'milestone' : type,
        planned_date: date || undefined,
        parent_task_id: isMilestone || parent === NO_PARENT ? null : Number(parent),
      })
      onOpenChange(false)
    } catch (error) {
      toast.error(getApiErrorMessage(error, '保存失败'))
    } finally {
      setBusy(false)
    }
  }

  const heading = isMilestone ? (editing ? '编辑里程碑' : '添加里程碑') : editing ? '编辑任务' : '添加任务'

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={heading}
      description={isMilestone && !editing ? '里程碑是目标里的一个阶段，比如「读完第 1–3 章」。任务可以挂在它下面。' : undefined}
      width={32}
      footer={
        <>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>
            取消
          </Button>
          <Button variant="primary" loading={busy} onClick={() => void submit()}>
            {editing ? '保存' : '添加'}
          </Button>
        </>
      }
    >
      <form
        className={s.form}
        onSubmit={e => {
          e.preventDefault()
          void submit()
        }}
      >
        <Field label={isMilestone ? '阶段' : '任务'} htmlFor="task-title" error={invalid ? '标题不能为空' : undefined}>
          <Input
            id="task-title"
            autoFocus
            value={title}
            invalid={invalid}
            placeholder={isMilestone ? '例如：词汇量提升到 5000' : '例如：精读 Unit 3，划出 10 个生词'}
            onChange={e => setTitle(e.target.value)}
          />
        </Field>
        {isMilestone ? (
          <Field label="目标日期" htmlFor="task-date" optional>
            <Input id="task-date" type="date" value={date} onChange={e => setDate(e.target.value)} />
          </Field>
        ) : (
          <>
            <div className={s.formRow}>
              <Field label="类型" htmlFor="task-type">
                <Select id="task-type" ariaLabel="任务类型" value={type} onValueChange={setType} options={TASK_TYPES} />
              </Field>
              <Field label="计划日期" htmlFor="task-date" optional>
                <Input id="task-date" type="date" value={date} onChange={e => setDate(e.target.value)} />
              </Field>
            </div>
            <Field label="放在" htmlFor="task-parent" hint={parentOptions.length === 0 ? '同步完成的里程碑和任务才能作为上级。' : undefined}>
              <Select
                id="task-parent"
                ariaLabel="上级"
                value={parent}
                onValueChange={setParent}
                options={[{ value: NO_PARENT, label: '直接放在目标下' }, ...parentOptions]}
              />
            </Field>
          </>
        )}
        <button type="submit" hidden aria-hidden tabIndex={-1} />
      </form>
    </Dialog>
  )
}

/* ============================================================================
   Plan — weekly auto-generation for material goals, manual batch otherwise
   ========================================================================== */
interface ManualRow {
  id: string
  title: string
  task_type: string
  planned_date: string
}

const newRow = (): ManualRow => ({
  id: `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
  title: '',
  task_type: 'learn',
  planned_date: '',
})

export function PlanDialog({
  open,
  onOpenChange,
  goal,
  onDone,
  onProposal,
}: {
  open: boolean
  onOpenChange: (v: boolean) => void
  goal: OfflineGoalItem | null
  onDone: () => void
  onProposal: (proposalId: number) => void
}) {
  const goalId = goal?._serverId ?? null
  const materialId = goal?.material_id ?? null
  const folderPath = goal?.folder_path ?? null
  const hasMaterialBinding = Boolean(materialId || folderPath)
  const bindingLabel = folderPath ? `文件夹：${folderPath}` : (goal?.material_title ?? '绑定的资料')
  const [rows, setRows] = useState<ManualRow[]>([newRow()])
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (!open) return
    setRows([newRow()])
    setNote('')
  }, [open])

  const submit = async () => {
    if (!goalId) {
      toast.warning('目标还没同步到服务器，稍后再试')
      return
    }
    setBusy(true)
    try {
      if (hasMaterialBinding) {
        // The old endpoint now ONLY returns a proposal; no Tasks exist yet.
        const r = await createGoalPlan(goalId, {
          total_days: 14, study_days_per_week: 5,
        })
        if (!r.proposal?.id) {
          toast.info(r.status === 'already_planned'
            ? '这份资料的章节都已经排过任务' : '所绑定的资料或文件夹尚没有可规划的章节')
          return
        }
        onOpenChange(false)
        onProposal(r.proposal.id)
        return
      } else {
        const filled = rows.map(r => ({ ...r, title: r.title.trim() })).filter(r => r.title)
        if (filled.length === 0) {
          toast.warning('至少写一条任务')
          return
        }
        await Promise.all(
          filled.map(r =>
            createGoalTask(goalId, {
              title: r.title,
              description: note.trim() || undefined,
              task_type: r.task_type,
              planned_date: r.planned_date || undefined,
            }),
          ),
        )
        toast.success(`已添加 ${filled.length} 条任务`)
      }
      onDone()
      onOpenChange(false)
    } catch (error) {
      toast.error(getApiErrorMessage(error, '设定学习计划失败'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title="制定学习计划"
      description={
        hasMaterialBinding
          ? `按「${bindingLabel}」的章节，先预览可选择的方案。只有最终确认后才会创建任务。`
          : '这个目标没有绑定资料或文件夹，可以一次写下几条任务，分别设好类型和日期。'
      }
      width={hasMaterialBinding ? 32 : 40}
      footerStart={
        <span className={s.planNote}>
          {hasMaterialBinding ? '学习日和每次章节数在下一步方案里调整。' : '以后绑定资料或文件夹，就能按章节自动排任务。'}
        </span>
      }
      footer={
        <>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>
            取消
          </Button>
          <Button variant="primary" loading={busy} onClick={() => void submit()}>
            {hasMaterialBinding ? '预览学习方案' : '添加这些任务'}
          </Button>
        </>
      }
    >
      {hasMaterialBinding ? (
        <Notice tone="ink" title="先选方案，再建任务">
          会显示不同学习节奏的方案和完整的任务日期，确认无误后才写入目标。关闭预览不会创建任务。
        </Notice>
      ) : (
        <div className={s.form}>
          <ul className={s.manualList}>
            {rows.map((r, i) => (
              <li key={r.id} className={s.manualRow}>
                <Input
                  size="sm"
                  autoFocus={i === 0}
                  aria-label={`第 ${i + 1} 条任务`}
                  placeholder="例如：六级听力精听 1 套"
                  value={r.title}
                  onChange={e => setRows(prev => prev.map(x => (x.id === r.id ? { ...x, title: e.target.value } : x)))}
                />
                <Select
                  size="sm"
                  ariaLabel="类型"
                  value={r.task_type}
                  onValueChange={v => setRows(prev => prev.map(x => (x.id === r.id ? { ...x, task_type: v } : x)))}
                  options={TASK_TYPES}
                />
                <Input
                  size="sm"
                  type="date"
                  aria-label="计划日期"
                  value={r.planned_date}
                  onChange={e => setRows(prev => prev.map(x => (x.id === r.id ? { ...x, planned_date: e.target.value } : x)))}
                />
                <IconButton
                  label="删除这一条"
                  size="sm"
                  disabled={rows.length <= 1}
                  onClick={() => setRows(prev => prev.filter(x => x.id !== r.id))}
                >
                  <Trash2 />
                </IconButton>
              </li>
            ))}
          </ul>
          <Button variant="ghost" size="sm" icon={<Plus />} style={{ alignSelf: 'flex-start' }} onClick={() => setRows(prev => [...prev, newRow()])}>
            再加一条
          </Button>
          <Field label="统一备注" htmlFor="plan-note" optional>
            <Input id="plan-note" value={note} placeholder="例如：本周重点练听力细节" onChange={e => setNote(e.target.value)} />
          </Field>
        </div>
      )}
    </Dialog>
  )
}
