import { apiFetch } from './apiClient'
import { notifyTaskCompleted } from './dailyFeedbackApi'

export interface GoalItem {
  id: number
  title: string
  description?: string | null
  target_level?: string | null
  deadline?: string | null
  status: 'active' | 'completed' | 'paused' | string
  material_id?: number | null
  material_title?: string | null
  folder_path?: string | null
  folder_material_count?: number | null
  created_at?: string | null
}

export interface GoalTaskItem {
  day_progress?: { done: number; total: number; all_done_now: boolean }
  sync_version?: number | null
  id: number
  goal_id: number
  parent_task_id?: number | null
  chapter_id?: number | null
  chapter_title?: string | null
  material_id?: number | null
  title: string
  description?: string | null
  task_type?: string | null
  planned_date?: string | null
  /** Unfinished task from an earlier day in the current confirmed roadmap.
      Today's view may surface it without changing its original planned date. */
  is_carryover?: boolean
  roadmap_node_key?: string | null
  roadmap_version_id?: number | null
  planner_origin?: string | null
  status: 'pending' | 'in_progress' | 'completed' | string
  completed_at?: string | null
}

export async function listGoals(status?: string): Promise<GoalItem[]> {
  const qs = status ? `?status=${encodeURIComponent(status)}` : ''
  return await apiFetch<GoalItem[]>(`/api/goals${qs}`)
}

export async function createGoal(data: {
  title: string
  description?: string
  target_level?: string
  deadline?: string
  material_id?: number
}): Promise<GoalItem | null> {
  return await apiFetch<GoalItem>('/api/goals', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}

export async function updateGoal(id: number, data: Record<string, any>): Promise<GoalItem | null> {
  return await apiFetch<GoalItem>(`/api/goals/${id}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}

export async function listGoalTasks(goalId: number): Promise<GoalTaskItem[]> {
  return await apiFetch<GoalTaskItem[]>(`/api/goals/${goalId}/tasks`)
}

export async function createGoalTask(goalId: number, data: {
  title: string
  description?: string
  task_type?: string
  planned_date?: string
  parent_task_id?: number | null
}): Promise<GoalTaskItem | null> {
  return await apiFetch<GoalTaskItem>(`/api/goals/${goalId}/tasks`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}

export async function updateGoalTask(taskId: number, data: Record<string, any>, version?: number): Promise<GoalTaskItem | null> {
  const result = await apiFetch<GoalTaskItem>(`/api/goals/tasks/${taskId}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json', ...(version == null ? {} : { 'If-Match': `"${version}"` }) },
    body: JSON.stringify(data),
  })
  if (data.status === 'completed' && result?.status === 'completed') notifyTaskCompleted()
  return result
}

export async function deleteGoalTask(taskId: number): Promise<boolean> {
  await apiFetch(`/api/goals/tasks/${taskId}`, { method: 'DELETE' })
  return true
}

export async function listDailyTasks(day: string, maxRoadmap?: number): Promise<GoalTaskItem[]> {
  const qs = new URLSearchParams({ day })
  if (maxRoadmap != null) qs.set('max_roadmap', String(maxRoadmap))
  return await apiFetch<GoalTaskItem[]>(`/api/goals/tasks/daily?${qs.toString()}`)
}

export interface GoalPlanGenerationResult {
  goal_id: number
  generated_tasks: number
  status?: string
  proposal?: { id: number; status: string } | null
  next_task?: { id: number; title: string; planned_date?: string | null } | null
  plan_set?: boolean
  week_start?: string
  tasks?: unknown[]
}

export async function createGoalPlan(
  goalId: number,
  data: { total_days: number; current_chapter_id?: number | null; study_days_per_week: number },
): Promise<GoalPlanGenerationResult> {
  return apiFetch<GoalPlanGenerationResult>(`/api/goals/${goalId}/plan`, {
    method: 'POST',
    body: JSON.stringify(data),
  })
}

export async function generateNextWeekGoalTasks(goalId: number): Promise<GoalPlanGenerationResult> {
  return apiFetch<GoalPlanGenerationResult>(`/api/goals/${goalId}/plan/next-week`, { method: 'POST' })
}

export async function getGoalTask(taskId: number): Promise<GoalTaskItem> {
  return await apiFetch<GoalTaskItem>(`/api/goals/tasks/${taskId}`)
}
