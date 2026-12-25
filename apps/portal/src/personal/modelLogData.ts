import type { OutputEvent } from './nodeOutput'

export const logSources = {
  connect: '连接测试', probe: '工具调用和 UI 自检', chat: '对话', cycle: '全程测试', ui: 'UI 执行', design: '需求设计', code: '代码解读',
}
export const logStates = { running: '进行中', success: '成功', error: '失败', unknown: '结果未知' }
export type LogSettings = { detailed: boolean; retention_days: number }
export type LogRow = {
  seq: number; id: string; trace_id: string; project_id: string; task_id: string; turn_id: string; run_id: string
  activity_id: string; role: string; source: keyof typeof logSources; label: string
  model_id: string; model: string; served_model: string; endpoint: string; started_at: string
  status: keyof typeof logStates; http_status: number | null; error_code: string; error: string; finish_reason: string
  request_id: string; elapsed_ms: number; first_token_ms: number | null; attempt: number
  usage: { prompt_tokens?: number; completion_tokens?: number; total_tokens?: number }
  stream: boolean; detailed: boolean; truncated: boolean; frame_count: number
}
export type LogPage = { items: LogRow[]; next: number | null; settings: LogSettings }
export type LogDetail = LogRow & {
  connect_ms: number | null; headers_ms: number | null
  request: unknown; response: unknown; frames: { ms: number; data: unknown }[]
}

const fields = ['project_id', 'task_id', 'run_id', 'activity_id', 'trace_id', 'role', 'source', 'status', 'model_id', 'model', 'error_code'] as const
export type LogFilters = Partial<Record<typeof fields[number], string>>
export type LogTarget = LogFilters & { label?: string }

// Preserve all three keys. Node labels can repeat across runs or parallel branches.
export function nodeLogTarget({ task_id, run_id, activity_id, label }: OutputEvent): LogTarget {
  return { task_id, run_id, activity_id, label }
}

// The same served model can be registered against several independent gateways.
export function uiProbeLogTarget(modelId: string): LogTarget {
  return { source: 'probe', role: 'controller', model_id: modelId }
}

// Never put node text, workspace names, payloads or display labels into the URL.
export function logPath(filters: LogFilters, before?: number) {
  const query = new URLSearchParams()
  for (const name of fields) {
    const value = filters[name]?.trim()
    if (value) query.set(name, value)
  }
  if (before != null) query.set('before', String(before))
  return 'model-logs' + (query.size ? '?' + query : '')
}

export function totalTokens({ total_tokens: total, prompt_tokens: input, completion_tokens: output }: LogRow['usage']) {
  return total ?? (input != null && output != null ? input + output : undefined)
}

export function asText(body: unknown, pretty = true) {
  return typeof body === 'string' ? body : JSON.stringify(body, null, pretty ? 2 : undefined)
}
