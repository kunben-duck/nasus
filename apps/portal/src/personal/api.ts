import type { Delivery, TaskSummary } from './tasks'

export type Model = { id: string; name: string; url: string; model: string; active: number }
export type Status = 'draft' | 'queued' | 'unlocking' | 'sending' | 'waiting' | 'failed' | 'unknown' | 'cancelled' | 'ready' | 'confirmed' | 'scope' | 'paused'
export type Summary = {
  id: string; project_id: string; title: string; status: Status; revision: number; mode?: 'auto' | 'staged' | 'imported' | 'delegated'
}
export type Workspace = {
  agent_enabled?: boolean
  agent_ready?: boolean
  models: Model[]
  generator_id: string | null
  projects: { id: string; name: string }[]
  designs: Summary[]
  tasks: TaskSummary[]
}
export type Content = {
  title: string
  precondition: string
  steps: { action: string; expected: string }[]
}
export type Version = Content & { revision: number; confirmed: boolean; saved_at: string }
export type TestCase = { id: string; versions: Version[]; number: string; source_row?: number; requirement_ref?: string }
export type Scope = { title: string; criteria: number[]; included: boolean }
export type Point = { id: string; title: string; criteria: number[]; cases: TestCase[] }
export type Design = Omit<Summary, 'title'> & {
  coverage?: Delivery['coverage']
  requirement: string
  mode: NonNullable<Summary['mode']>
  scope: Scope[]
  source?: { filename: string; digest: string }
  dialogue: { questions: string[]; answer?: string }[]
  criteria: string[]
  points: Point[]
  jobs: {
    id: string; phase: 'review' | 'generate' | 'outline' | 'batch'; state: string; model: string; model_id: string
    error: string | null; served_model: string | null; usage: { total_tokens?: number }; point_numbers: number[]
  }[]
}

export const statusLabels: Record<Status, string> = {
  draft: '需求草稿', queued: '已排队', unlocking: '读取凭据', sending: '生成中', waiting: '待澄清',
  failed: '需处理', unknown: '结果未知', cancelled: '已停止', ready: '待复核', confirmed: '已确认',
  scope: '待选范围', paused: '已暂停',
}
export function pending(status?: Status) {
  return status === 'queued' || status === 'unlocking' || status === 'sending'
}

const session = document.querySelector<HTMLMetaElement>('meta[name="personal-session"]')!.content

async function request(path: string, body?: unknown, key?: string, method: 'POST' | 'PUT' = 'POST') {
  const result = await fetch('/local/v1/' + path, {
    method: body === undefined ? 'GET' : method,
    headers: {
      'X-Personal-Session': session,
      ...(body && !(body instanceof File) ? { 'Content-Type': 'application/json' } : {}),
      ...(body === undefined ? {} : { 'Idempotency-Key': key ?? crypto.randomUUID() }),
    },
    body: body instanceof File ? body : body ? JSON.stringify(body) : undefined,
  })
  if (!result.ok) {
    const data = await result.json().catch(() => ({}))
    throw new Error(data.message || '本机请求失败，请刷新页面检查已保存的记录。')
  }
  return result
}

// EventSource cannot include the launcher's session header. Both the stream
// and its read-only catch-up endpoint use authenticated, abortable GETs.
export async function readOutput(path: string, signal: AbortSignal, message = '读取节点记录失败') {
  const response = await fetch('/local/v1/' + path, {
    headers: { 'X-Personal-Session': session }, signal, cache: 'no-store',
  })
  if (!response.ok) throw new Error(message)
  return response
}

export async function api<T>(path: string, body?: unknown, key?: string, method?: 'POST' | 'PUT'): Promise<T> {
  return (await request(path, body, key, method)).json()
}

export async function downloadReport(path: string, name: string) {
  const res = await readOutput(path, new AbortController().signal)
  const link = document.createElement('a')
  link.download = name
  link.href = URL.createObjectURL(await res.blob())
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 30000)
}

export async function download(design: Design, format: string) {
  const result = await request(`designs/${design.id}/exports/${format}?revision=${design.revision}`)
  const a = document.createElement('a')
  a.href = URL.createObjectURL(await result.blob())
  a.download = 'nasus-' + design.id.slice(0, 8) + '-r' + design.revision + '-' + format
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 30000)
}

export function errorText(e: unknown) {
  return e instanceof TypeError ? '与本机服务的连接已断开，请重新打开 nasus 查看进度。'
    : e instanceof Error ? e.message : '操作失败，请稍后再试。'
}
