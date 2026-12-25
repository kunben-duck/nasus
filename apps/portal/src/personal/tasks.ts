import type { Content, Model } from './api'
import type { Mode } from './code'
import type { Resource } from './resources'
import type { CycleStatus, Report } from './cycles'
import type { Delegation } from './delegation'
import type { RequirementRef } from './batchPlan'

export type TaskStatus = 'queued' | 'running' | 'ready' | 'stopped' | 'failed' | 'unknown'
export type TaskMode = 'auto' | 'staged'
export type Intent = 'auto' | 'design' | 'analyze' | 'supplement' | 'delegate'
export type Comparison = {
  root_id?: string; report_id?: string; kind?: Mode; base?: string; target?: string; direct?: boolean
}
export type TaskOptions = {
  intent?: 'delegate'
  parallel_review?: boolean
  mode: TaskMode; design_id?: string; comparison?: Comparison
  resources?: Resource[]
}
export const defaultTaskOptions: TaskOptions = { mode: 'auto' }
export type TestProposal = {
  design_id: string; design_revision: number; cycle_id?: string
  requirements?: RequirementRef[]; batch_id?: string
  stage?: Delegation['stage']; status?: CycleStatus; summary?: string
  report?: Pick<Report, 'total' | 'passed' | 'failed' | 'unverified' | 'eligible'> | null
}
export type TaskSummary = {
  pending_input?: number; pending_review?: number; test_status?: CycleStatus
  id: string; project_id: string; title: string; status: TaskStatus; revision: number; updated_at: string; mode: TaskMode
}
export type Role = 'controller' | 'analyst' | 'generator'
export type Capability = { tools: boolean; message: string }
export type ModelRoles = Record<Role, string | null> & { capabilities: Record<string, Capability> }
export type ModelChoice = Pick<Model, 'id' | 'name' | 'model'>

// Names are user-provided and need not be unique. Use the same identifier in
// settings and at the point of consent without exposing a connection URL.
export function modelLabel(item: ModelChoice, models: ModelChoice[], showModel = false) {
  const normalize = (name: string) => name.normalize('NFKC').trim().replace(/\s+/g, ' ').toLowerCase()
  const peers = models.filter(m => m.id !== item.id && normalize(m.name) === normalize(item.name))
  if (!peers.length) return showModel ? item.name + ' · ' + item.model : item.name
  const prefix = item.id.slice(0, 8)
  const code = peers.some(m => m.id.startsWith(prefix)) ? item.id : prefix
  return [item.name, code, item.model].filter(Boolean).join(' · ')
}

export function uiController(models: Model[], config?: ModelRoles) {
  if (!config) return
  const id = config.controller ?? models.find(m => m.active)?.id ?? config.analyst
  return models.find(m => m.id === id)
}

export type RoleProps = { models: Model[]; config?: ModelRoles; roleError: string; reloadRoles: () => void }
export type TaskPoint = { title: string; source: string; included: boolean }
export type TaskDraft = {
  turn_id: string
  outdated?: boolean; issues?: string[]; grouped?: Content; history?: Content[]
  id: string; point: string; source: string; content: Content; case_id?: string; revision?: number
  original?: Content; conflict?: Content; reason?: string; status: 'draft' | 'confirmed' | 'rejected'; design_id?: string
}
export type TaskReport = {
  turn_id: string
  report_id: string; root_id: string; summary: string; gaps: string[]; selected: string[]
  delta?: { added: number; updated: number; removed: number }
  recommendations: {
    case_id: string; revision: number; title: string; priority: 'must' | 'should' | 'verify'; reason: string; paths: string[]
    confirmed?: boolean; design_id?: string; number?: string; outdated?: boolean
  }[]
}
export type Delivery = {
  coverage?: { rule: string; state: 'confirmed' | 'missing' | 'question' | 'review' | 'scope' | 'pending' | 'excluded' | 'reuse' | 'draft'; links: string[] }[]
  questions: { id: string; turn_id: string; text: string; answer: string }[]
  scopes: { id: string; turn_id: string; points: TaskPoint[]; confirmed: boolean; automatic?: boolean }[]
  drafts: TaskDraft[]
  reuse: { turn_id: string; case_id: string; title: string; reason: string; revision?: number; design_id?: string; confirmed?: boolean; outdated?: boolean; source?: string }[]
  reports: TaskReport[]
  change_warning: string
  change_warning_turn_id?: string
}

// Coverage spans multiple turns of the same requirement. Leave that rollup at conversation level.
export function deliveriesByTurn(delivery?: Delivery) {
  const turns = new Map<string, Delivery>()
  function group(turn: string) {
    let result = turns.get(turn)
    if (!result) {
      result = { questions: [], scopes: [], drafts: [], reuse: [], reports: [], change_warning: '' }
      turns.set(turn, result)
    }
    return result
  }
  if (!delivery) return turns
  for (const q of delivery.questions) group(q.turn_id).questions.push(q)
  for (const s of delivery.scopes) group(s.turn_id).scopes.push(s)
  for (const d of delivery.drafts) group(d.turn_id).drafts.push(d)
  for (const c of delivery.reuse) group(c.turn_id).reuse.push(c)
  // The save-selection command addresses only the latest occurrence of a report.
  const reports = new Map(delivery.reports.map(r => [r.report_id, r]))
  for (const r of reports.values()) group(r.turn_id).reports.push(r)
  if (delivery.change_warning && delivery.change_warning_turn_id) {
    group(delivery.change_warning_turn_id).change_warning = delivery.change_warning
  }
  return turns
}

export type TaskDetail = TaskSummary & {
  turn_id: string
  messages: {
    id: string; turn_id: string; role: 'user' | 'assistant'; content: string; created_at: string
    resources?: Resource[]; requirement_id?: string; test_proposal?: TestProposal
  }[]
  events: { seq: number; turn_id: string; kind: string; text: string; created_at: string }[]
  budget: { used_calls: number; used_tokens: number; reserved_calls: number; reserved_tokens: number }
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
type Message = {
  parallel_review?: boolean
  message: string; document_text?: string; source_id?: string; design_id?: string; intent?: Intent; comparison?: Comparison
  resources?: Pick<Resource, 'kind' | 'id' | 'revision'>[]
}
export type TaskCommand =
  | (Message & { mode: TaskMode })
  | Message
  | TaskDecision
  | { action: 'stop' | 'resume' | 'retry' }

export const taskLabels: Record<TaskStatus, string> = {
  queued: '已排队', running: '分析中', ready: '可追问', stopped: '已停止',
  failed: '执行失败', unknown: '结果未知',
}
export const roleLabels: Record<Role, string> = { controller: '主控', analyst: '分析', generator: '生成' }
export const roles = Object.keys(roleLabels) as Role[]

export function taskPending(status?: TaskStatus) {
  return status === 'queued' || status === 'running'
}

export function testInputError(options: TaskOptions, resources: Pick<Resource, 'kind' | 'id'>[], attached: boolean) {
  if (options.intent !== 'delegate') return ''
  if (options.comparison) return '全程测试请先移除代码比较范围。'
  if (resources.some(r => r.kind !== 'requirement') || (resources.length && attached)) {
    return '全程测试请只引用已保存的需求。需要一起测试附件时，请先把附件保存到需求库。'
  }
  if (new Set(resources.map(r => r.id)).size !== resources.length) return '请勿重复选择同一需求。'
  return ''
}

export function caseLink(id: string, caseId?: string) {
  return '#' + id + (caseId ? '/case/' + caseId : '')
}
