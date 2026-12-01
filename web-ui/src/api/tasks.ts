import type {
  Task,
  TaskCreateResponse,
  TaskGenerateRequest,
  TaskGenerationJob,
  TaskUpdate,
} from '@/types/task.d.ts'
import { http } from '@/lib/http'

export function uploadVisualReference(file: File, signal: AbortSignal): Promise<{ reference_id: string }> {
  return http('/api/tasks/visual-references/upload', { method: 'POST', body: file, signal })
}

export function visualReferenceUrl(id: string): string {
  return `/api/tasks/visual-references/${encodeURIComponent(id)}`
}

export async function getAllTasks(): Promise<Task[]> {
  return await http('/api/tasks')
}

export async function createTaskWithAI(data: TaskGenerateRequest): Promise<TaskCreateResponse> {
  return await http('/api/tasks/generate', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(data),
  })
}

export async function getTaskGenerationJob(jobId: string): Promise<TaskGenerationJob> {
  const result = await http(`/api/tasks/generate-jobs/${jobId}`)
  return result.job
}

export async function updateTask(taskId: number, data: TaskUpdate): Promise<Task> {
  const result = await http(`/api/tasks/${taskId}`, {
    method: 'PATCH',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(data),
  })
  return result.task
}

export async function startTask(taskId: number): Promise<void> {
  await http(`/api/tasks/start/${taskId}`, { method: 'POST' })
}

export async function stopTask(taskId: number): Promise<void> {
  await http(`/api/tasks/stop/${taskId}`, { method: 'POST' })
}

export async function deleteTask(taskId: number): Promise<void> {
  await http(`/api/tasks/${taskId}`, { method: 'DELETE' })
}

export type TaskRunSummary = {
  criteria_charged: string
  runs: {
    id: string; state: string; error_code: string | null; item_count: number
    started_at: string; finished_at: string | null
    charged: string; held: string; pending: string
    estimate: { amount: string; sample_count: number; price_version_id: number } | null
  }[]
}

export function getTaskRuns(taskId: number) {
  return http<TaskRunSummary>(`/api/tasks/${taskId}/runs`)
}
