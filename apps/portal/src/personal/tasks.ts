import type { Content, Model } from './api'
import type { Mode } from './code'

export type TaskStatus = 'queued' | 'running' | 'ready' | 'stopped' | 'budget' | 'failed' | 'unknown'
export type TaskMode = 'auto' | 'staged'
export type Intent = 'auto' | 'design' | 'analyze' | 'supplement'
export type Comparison = {
  root_id?: string; report_id?: string; kind?: Mode; base?: string; target?: string; direct?: boolean
}
export type TaskOptions = {
  mode: TaskMode; calls: string; tokens: string; intent: Intent; design_id?: string; comparison?: Comparison; imported?: string
}
export const defaultTaskOptions: TaskOptions = { mode: 'auto', calls: '', tokens: '', intent: 'auto' }
export type TaskSummary = {
  pending_input?: number; pending_review?: number
  id: string; project_id: string; title: string; status: TaskStatus; revision: number; updated_at: string; mode: TaskMode
}
export type Budget = { max_calls: number; max_tokens: number }
export type Role = 'controller' | 'analyst' | 'generator'
export type Capability = { tools: boolean; message: string }
export type ModelRoles = Record<Role, string | null> & Budget & { capabilities: Record<string, Capability> }
export type RoleProps = { models: Model[]; config?: ModelRoles; roleError: string; reloadRoles: () => void }
export type TaskPoint = { title: string; source: string; included: boolean }
export type TaskDraft = {
  id: string; point: string; source: string; content: Content; case_id?: string; revision?: number
  original?: Content; conflict?: Content; reason?: string; status: 'draft' | 'confirmed' | 'rejected'; design_id?: string
}
export type TaskReport = {
  report_id: string; root_id: string; summary: string; gaps: string[]; selected: string[]
  delta?: { added: number; updated: number; removed: number }
  recommendations: {
    case_id: string; revision: number; title: string; priority: 'must' | 'should' | 'verify'; reason: string; paths: string[]
    confirmed?: boolean; design_id?: string; number?: string
  }[]
}
export type Delivery = {
  questions: { id: string; text: string; answer: string }[]
  scopes: { id: string; points: TaskPoint[]; confirmed: boolean; automatic?: boolean }[]
  drafts: TaskDraft[]
  reuse: { case_id: string; title: string; reason: string; revision?: number; design_id?: string; confirmed?: boolean }[]
  reports: TaskReport[]
  change_warning: string
}
export type TaskDetail = TaskSummary & {
  messages: { id: string; role: 'user' | 'assistant'; content: string; created_at: string }[]
  events: { seq: number; kind: string; text: string; created_at: string }[]
  budget: Budget & { used_calls: number; used_tokens: number; reserved_calls: number; reserved_tokens: number }
  models: Record<Role, string>
  error: string | null
  delivery?: Delivery
}
export type TaskDecision =
  | { action: 'answer'; target: string; answer: string }
  | { action: 'scope'; target: string; points: TaskPoint[] }
  | { action: 'edit'; target: string; content: Content }
  | { action: 'confirm' | 'reject'; target: string }
  | { action: 'select'; target: string; selected: string[] }
  | { action: 'accept_change'; target: 'change' }
type Message = { message: string; source_id?: string; design_id?: string; intent?: Intent; comparison?: Comparison }
export type TaskCommand =
  | (Message & { mode: TaskMode } & Partial<Budget>)
  | Message
  | TaskDecision
  | { action: 'stop' | 'resume' | 'retry' }
  | { action: 'extend'; add_calls?: number; add_tokens?: number }

export const taskLabels: Record<TaskStatus, string> = {
  queued: '已排队', running: '分析中', ready: '可追问', stopped: '已停止',
  budget: '预算不足', failed: '执行失败', unknown: '结果未知',
}
export const roleLabels: Record<Role, string> = { controller: '主控', analyst: '分析', generator: '生成' }
export const roles = Object.keys(roleLabels) as Role[]
export const defaultBudget: Budget = { max_calls: 16, max_tokens: 64000 }
export const maxBudget: Budget = { max_calls: 200, max_tokens: 2000000 }

export function taskPending(status?: TaskStatus) {
  return status === 'queued' || status === 'running'
}

export function caseLink(id: string, caseId?: string) {
  return '#' + id + (caseId ? '/case/' + caseId : '')
}
