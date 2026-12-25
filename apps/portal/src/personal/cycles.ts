import type { Content } from './api'
import { modelLabel, type ModelChoice } from './tasks.ts'
import type { Delegation } from './delegation'

export type CycleStatus = 'queued' | 'running' | 'paused' | 'blocked' | 'awaiting_issue'
  | 'waiting_fix' | 'waiting_login' | 'awaiting_signoff' | 'returned' | 'released' | 'stale'

export type CycleSummary = {
  batch_id?: string
  design_id?: string; stage?: Delegation['stage']
  login_required?: boolean
  id: string; project_id: string; title: string; environment: string; build: string
  status: CycleStatus; revision: number; updated_at: string; created_at: string
}

export type Candidate = {
  case_id: string; revision: number; design_id: string; design_revision: number
  requirement: string; number: string; point: string; content: Content
}

export type HttpStep = {
  method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'
  path: string; body?: Record<string, unknown> | null; status: number; field?: string; expected?: unknown
}
export const uiLabels = {
  open: '打开页面', click: '点击', fill: '填写', select: '选择', check: '勾选', uncheck: '取消勾选',
  expect_visible: '检查元素可见', expect_text: '检查包含文本', expect_value: '检查控件值', expect_url: '检查页面路径',
} as const
export const browserLabels = {
  ...uiLabels, expect_hidden: '检查元素隐藏', expect_checked: '检查已勾选', expect_unchecked: '检查未勾选',
  expect_enabled: '检查控件可用', expect_disabled: '检查控件不可用',
  upload: '上传合成测试文件', download: '下载文件', expect_download: '核对下载文件',
  capture: '记录操作前状态', expect_changed: '检查内容已变化', expect_unchanged: '检查内容保持不变',
  expect_title: '核对完整标题', expect_length: '核对字符数上限', send: '发送消息并等待回复',
  expect_topic: '核对首问回复时的标题主题',
  expect_reply: '核对最新回复', press: '按键', drag: '拖动',
} as const
export type UIStep = {
  method: 'UI'; action: keyof typeof browserLabels; path?: string; selector?: string; value?: string
  auto?: boolean; source_step?: number
}
export type Step = HttpStep | UIStep
export type CaseRef = Pick<Candidate, 'case_id' | 'revision' | 'design_revision'>
export type Binding = CaseRef & { steps: Step[] }
type TestCase = Candidate & Binding & {
  reused?: boolean; basis?: string; batch_source_cycle_id?: string
  auto_ui?: boolean; plan_error?: string; plan_source?: '' | 'local' | 'model' | 'unresolved'
}

export function supportsBrowser(cycle: Pick<Cycle, 'auto_ui' | 'cases' | 'delegation'>) {
  return (!cycle.delegation && !!cycle.auto_ui) || cycle.cases.some(item => item.auto_ui || item.steps.some(step => step.method === 'UI'))
}

export function uiStepText(step: UIStep) {
  const value = (step.value || ['fill', 'select', 'expect_text', 'expect_value'].includes(step.action))
    ? ' · ' + JSON.stringify(step.value ?? '') : ''
  return browserLabels[step.action] + ' ' + (step.path || step.selector || '页面') + value
}

export type Start = {
  title: string; environment: string; build: string; origin: string
  build_path?: string; build_field?: string; auto_regress: boolean; auto_bug: boolean
  allow_writes: boolean; browser_authorized?: boolean; parallel_review: boolean; authorized: true; cases: Binding[]
}

export type Action = {
  revision: number; action: 'pause' | 'resume' | 'retry' | 'regress' | 'file' | 'assign'
    | 'fixed' | 'sign' | 'return' | 'supplement' | 'clarify' | 'continue_design' | 'reauth' | 'grant_writes'
  write_scope?: { run_id: string; origin: string; entry_path: string; design_id: string; design_revision: number
    build: string; confirm: true; prepare_sessions: boolean }
  login_id?: string; confirm_repeat?: boolean
  issue_id?: string; owner?: string; note?: string; build?: string; name?: string
  replies?: { id: string; answer: string }[]
  report_id?: string; cases?: Binding[]; browser_authorized?: boolean; auto_cases?: CaseRef[]
}

export type Evidence = {
  index: number; method: string; action?: UIStep['action']; source_step?: number; path: string; expected: string; actual: string
  status: 'passed' | 'failed' | 'unverified'; duration_ms: number
}
export type NetworkEvent = {
  origin: string; resource_type: string; method: string; phase: 'open' | 'prepare' | 'action'
  severity: 'blocked' | 'warning'; step: number; grantable: boolean
}
export const uiDecisionLimit = 32
export const uiAgentOffNotice = '本周期未开启模型驱动 UI 执行。重试或回归不会自动开启。如需启用，请新建周期并允许主控模型观察页面并选择下一步 UI 操作。'

export type UiGrant = {
  ui_agent?: boolean; ui_vision?: boolean; ui_screenshot?: boolean
  // Older grants only covered checking a newly created conversation.
  ui_visual_id?: string
}

export function uiImageGrant(grant: UiGrant & { ui_controller_id?: string }, models: ModelChoice[] = []) {
  if (grant.ui_vision) return '允许发送脱敏示意图，仅用于核验新会话'
  if (!grant.ui_screenshot) return '未授权发送图像'
  if (typeof grant.ui_visual_id !== 'string') return '允许发送裁剪截图，仅用于核验新会话'
  const target = models.find(m => m.id === (grant.ui_visual_id || grant.ui_controller_id))
  const role = grant.ui_visual_id ? '独立视觉模型' : '主控模型'
  const recipient = target ? role + '「' + modelLabel(target, models) + '」' : role
  return '页面结构和本机证据不足时，允许向' + recipient + '发送遮罩控件裁剪截图'
}

export function uiGrantLabel(grant: UiGrant) {
  if (!grant.ui_agent) return '未开启模型驱动 UI 执行，重试不会自动开启'
  return '已授权模型驱动 UI 执行 · ' + uiImageGrant(grant)
}

export type UiDecision = {
  step: number; goal: string; candidates: number; action: string; outcome: string; prior: boolean; tokens?: number
  vision?: 'local' | 'image' | 'screenshot'; evidence?: string[]; diagnostic?: string
  dom_nodes?: number; vision_reason?: string; model_role?: string
  error_code?: string; http_status?: number; output_limit?: number; json_mode?: boolean
  correcting?: boolean; local_review?: string; next_mode?: 'plain' | 'json_mode'; issue?: string
}
export type Result = {
  ui_decisions?: UiDecision[]
  case_id: string; status: Evidence['status']; summary: string; steps: Evidence[]; duration_ms: number
  network?: NetworkEvent[]; network_replay_safe?: boolean
}
export type Report = {
  id: string; passed: number; failed: number; unverified: number; total: number; eligible: boolean
  blockers: string[]; markdown: string
  coverage?: {
    criterion: string; status: Evidence['status']
    checks: { case_id: string; step: number; assertions: number[]; status: Evidence['status'] }[]
  }[]
}

export function reportCoverage(report: Report, cases: Candidate[]) {
  if (!report.coverage?.length) return
  // Count each criterion once, using only the selected run's frozen results.
  const counts = { passed: 0, failed: 0, unverified: 0 }
  const numbers = new Map(cases.map(item => [item.case_id, item.number]))
  const rows = report.coverage.map(({ criterion, status, checks }) => {
    counts[status]++
    return { criterion, status, checks: checks.map(check => ({
      ...check, number: numbers.get(check.case_id) ?? check.case_id,
    })) }
  })
  return { counts, rows }
}
export type Run = {
  id: string; build: string; kind: 'initial' | 'regression' | 'retry' | 'supplement'
  browser_origins?: string[]; network_source_run?: string; retained_case_ids?: string[]
  exploration_network?: NetworkEvent[]
  plan?: ControllerPlan
  started_at: string; finished_at: string; case_ids?: string[]; results: Result[]; report: Report | null
  error: string; notes: string[]; priority: string[]; reason: string
}

export function evidenceRun(runs: Run[], run: Run, caseId: string) {
  // Retained results can span more than one partial authorization. Only the
  // original activity owns screenshots and browser events.
  let index = runs.indexOf(run)
  while (index > 0 && run.retained_case_ids?.includes(caseId) && run.network_source_run === runs[index - 1].id) {
    run = runs[--index]
  }
  return run.id
}
export type ControllerPlan = {
  revision: number; goal: string; strategy: string; source: 'local' | 'model'
  tasks: {
    id: string; title: string; skill: string; skill_name: string; version: string
    status: 'pending' | 'running' | 'done' | 'blocked' | 'failed' | 'unverified' | 'skipped'
    depends_on: string[]; reason: string; case_id?: string
  }[]
  changes: { revision: number; reason: string }[]
}
export type Issue = {
  id: string; case_id: string; step: number; title: string
  state: 'pending' | 'open' | 'working' | 'fixed' | 'reopened' | 'closed'; owner: string
  history: { at: string; build: string; text: string; run_id: string; kind?: string }[]
}
export type PreparationReport = {
  current: boolean; run_id: string; at: string; stage: Exclude<Delegation['stage'], 'execution'>
  direct: number; dependent: number; next_step: string; markdown: string
}
export type LoginDiagnostic = {
  code: string; message: string; phase: string
  status?: number; step?: number; case_number?: string; write_uncertain?: boolean
}
export type Cycle = CycleSummary & UiGrant & {
  preparation_report?: PreparationReport
  browser_origins?: string[]
  can_grant_writes?: boolean; write_grant_pending?: boolean
  chat?: { task_id: string; turn_id: string }
  delegation?: Delegation
  login_diagnostic?: LoginDiagnostic
  login_message?: string; login_resume?: '' | 'queued' | 'waiting_fix' | 'awaiting_signoff'
  auto_ui?: boolean; entry_path?: string; model_planning?: boolean; build_source?: 'manual' | 'probe' | 'unknown'
  origin: string; build_path: string; build_field: string; auto_regress: boolean; auto_bug: boolean
  allow_writes: boolean; browser_authorized?: boolean; prepare_sessions?: boolean; parallel_review: boolean; cases: TestCase[]
  runs: Run[]; issues: Issue[]; history: { at: string; text: string; run_id?: string; report_id?: string }[]
  signature: null | { name: string; note: string; at: string; build: string; run_id: string; report_id: string }
  stale_reason: string; watch_message: string
}

export const cycleLabels: Record<CycleStatus, string> = {
  queued: '已排队', running: '执行中', paused: '已暂停', blocked: '执行受阻',
  awaiting_issue: '待提单', waiting_fix: '待修复与回归', waiting_login: '等待登录', awaiting_signoff: '待人工准出',
  returned: '已退回补测', released: '已准出', stale: '版本已变化',
}
export const runLabels: Record<Run['kind'], string> = {
  initial: '初测', regression: '回归', retry: '重试', supplement: '补测',
}
export const issueLabels: Record<Issue['state'], string> = {
  pending: '待提单', open: '待处理', working: '处理中', fixed: '待回归', reopened: '已重新打开', closed: '已关闭',
}
export const resultLabels: Record<Result['status'], string> = {
  passed: '通过', failed: '失败', unverified: '未验证',
}
export function cyclePath(projectId: string) {
  return 'projects/' + encodeURIComponent(projectId) + '/cycles'
}

export function cycleReadDelay({ status, auto_regress }: Pick<Cycle, 'status' | 'auto_regress'>, inline: boolean) {
  if (status === 'released') return
  if (status === 'queued' || status === 'running') return 1300
  if (!inline || (status === 'waiting_fix' && auto_regress)) return 5000
}

// A chat can have several proposals. Its latest status belongs to the server,
// so signal an update on transitions instead of copying an older cycle into it.
export function historyStatus(cycle: Cycle | undefined, projectId: string, id: string) {
  if (cycle?.id === id && cycle.project_id === projectId && (cycle.chat?.task_id || cycle.batch_id)) {
    return cycle.status
  }
}

export function latestProblem(cycle: Cycle) {
  const results = cycle.runs.at(-1)?.results ?? []
  const row = results.find(r => r.status === 'failed') ?? results.find(r => r.status === 'unverified')
  if (!row) return
  const item = cycle.cases.find(c => c.case_id === row.case_id)
  return [resultLabels[row.status], item?.number || row.case_id, item?.content.title, row.summary].filter(Boolean).join(' · ')
}
