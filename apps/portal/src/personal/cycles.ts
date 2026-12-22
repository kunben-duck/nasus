import type { Content } from './api'
import type { Delegation } from './delegation'
import type { Exploration } from './browserTracks'

export type CycleStatus = 'queued' | 'running' | 'paused' | 'blocked' | 'awaiting_issue'
  | 'waiting_fix' | 'waiting_login' | 'awaiting_signoff' | 'returned' | 'released' | 'stale'

export type CycleSummary = {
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
} as const
export type UIStep = {
  method: 'UI'; action: keyof typeof browserLabels; path?: string; selector?: string; value?: string
  auto?: boolean; source_step?: number
}
export type Step = HttpStep | UIStep
export type CaseRef = Pick<Candidate, 'case_id' | 'revision' | 'design_revision'>
export type Binding = CaseRef & { steps: Step[] }
type TestCase = Candidate & Binding & {
  reused?: boolean; basis?: string; criterion_ids?: string[]
  auto_ui?: boolean; plan_error?: string; plan_source?: '' | 'local' | 'model' | 'goal' | 'workflow' | 'unresolved'
}

export function supportsBrowser(cycle: Pick<Cycle, 'auto_ui' | 'cases' | 'delegation'>) {
  return (!cycle.delegation && !!cycle.auto_ui) || cycle.cases.some(item => item.auto_ui || item.steps.some(step => step.method === 'UI'))
}

export function uiStepText(step: UIStep) {
  const value = ['fill', 'select', 'expect_text', 'expect_value'].includes(step.action)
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
    | 'fixed' | 'sign' | 'return' | 'supplement' | 'clarify' | 'reauth'
  login_id?: string; confirm_repeat?: boolean
  issue_id?: string; owner?: string; note?: string; build?: string; name?: string
  report_id?: string; cases?: Binding[]; browser_authorized?: boolean; auto_cases?: CaseRef[]
}

export type Evidence = {
  index: number; method: string; action?: UIStep['action']; actual_action?: UIStep['action']
  source_step?: number; path: string; expected: string; actual: string
  status: 'passed' | 'failed' | 'unverified'; duration_ms: number
}
export type Result = {
  case_id: string; status: Evidence['status']; summary: string; steps: Evidence[]; duration_ms: number
  exploration?: Exploration[]; route?: string[]
}
export type Report = {
  id: string; passed: number; failed: number; unverified: number; total: number; eligible: boolean
  blockers: string[]; markdown: string
}
export type Run = {
  activities?: Record<string, string>
  id: string; build: string; kind: 'initial' | 'regression' | 'retry' | 'supplement'
  started_at: string; finished_at: string; case_ids?: string[]; results: Result[]; report: Report | null
  error: string; notes: string[]; priority: string[]; reason: string
}
export type Issue = {
  id: string; case_id: string; step: number; title: string
  state: 'pending' | 'open' | 'working' | 'fixed' | 'reopened' | 'closed'; owner: string
  history: { at: string; build: string; text: string; run_id: string; kind?: string }[]
}
export type Cycle = CycleSummary & {
  delegation?: Delegation
  explore?: boolean; visual_assist?: boolean
  login_message?: string; login_resume?: '' | 'queued' | 'waiting_fix' | 'awaiting_signoff'
  auto_ui?: boolean; entry_path?: string; model_planning?: boolean; build_source?: 'manual' | 'probe' | 'unknown'
  origin: string; build_path: string; build_field: string; auto_regress: boolean; auto_bug: boolean
  allow_writes: boolean; browser_authorized?: boolean; parallel_review: boolean; cases: TestCase[]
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
