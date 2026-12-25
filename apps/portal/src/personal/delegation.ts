import type { Model, Summary } from './api'
import type { Action, Candidate, Cycle, CycleStatus, UiGrant, UIStep } from './cycles'
import { blankTarget, buildOptions, startAddress, type Target } from './cycleConfig.ts'
import { loginBinding, type LoginChoice } from './cycleLogin.ts'
import type { OutputEvent } from './nodeOutput'
import type { TestProposal } from './tasks'
import type { ProjectSkill } from './skills'

export type Acceptance = {
  id: string; statement: string; status: 'verified' | 'fallback' | 'conflict' | 'missing'; reason: string
  evidence: { quote: string; start: number; end: number; source: string }[]
  assertions?: {
    id: string; type: Extract<UIStep['action'], `expect_${string}`> | 'expect_status' | 'expect_json'; step: number
    selector: string; value: string; evidence: number[] // one-based references within this AC
  }[]
}

export type StrategyAttempt = {
  attempt: number; code: string; reason: string; suggestion: string; activity_id?: string
}

export type DesignStrategy = {
  id: string; status: 'designed' | 'pending' | 'unsupported' | 'retrying'
  source: 'local' | 'model'; reason: string; action?: string; expected?: string
  code?: string; suggestion?: string; attempts?: number; activity_id?: string; history?: StrategyAttempt[]
}

// The host emits sanitized paths and fixed explanations, never the model's field values.
export type FieldDiagnostic = {
  activity_id: string; node: string; role: string; path: string; category: string
  action: 'filtered' | 'retry' | 'isolated' | 'blocked' | 'recovered'
  reason: string
}

export type Scenario = {
  id: string; rule: string; depends_on: string[]; status: 'ready' | 'blocked' | 'dependent'
  environment?: { instance: string; mode: 'fresh' | 'existing' | 'continue' }
  access?: 'read' | 'write' | 'unknown'
  reason: string; code: string; suggestion: string; activity_id?: string
  execution_status?: 'running' | 'passed' | 'failed' | 'blocked'; execution_reason?: string
}

export type PlanningBatch = {
  id: string; criteria: string[]; activity_id?: string
  status: 'pending' | 'running' | 'retrying' | 'completed' | 'fallback' | 'blocked'
  attempts: number; points: number; issue?: string
}

export type PendingDecision = {
  id: string; question: string; kind: 'missing' | 'conflict'; reason: string; criteria: string[]
  options: string[]; multiple: boolean; recommendation: string
}
export type BusinessDecision = {
  id: string; question: string; answer: string; source: 'user' | 'requirement' | 'history' | 'automatic'
  stage: string; round: number; criteria: string[]; status: 'resolved' | 'excluded' | 'superseded' | 'pending'
  reused_count?: number
}
type Reply = { id: string; question: string; answer: string }

export type Delegation = {
  design_id: string; design_revision: number; requirement: string
  stage: 'analysis' | 'planning' | 'generation' | 'review' | 'admission' | 'execution'
  summary: string; risks: string[]; criteria: string[]; questions: string[]; answers: string[]
  acceptance?: Acceptance[]
  strategies?: DesignStrategy[]
  field_diagnostics?: FieldDiagnostic[]
  impacts?: { code: string; roots: string[]; affected: string[]; reason: string; suggestion: string }[]
  scenarios?: Scenario[]
  planning_batches?: PlanningBatch[]
  exploration?: { entry: string; links: { name: string; path: string }[] }
  response_unknown?: boolean
  clarifications?: { stage: string; questions: string[]; answer: string; replies?: Reply[] }[]
  pending_decisions?: PendingDecision[]
  decisions?: BusinessDecision[]
  agent_actions?: { step: number; action: string; reason: string; target: string }[]
  recovery_exhausted?: boolean
  deferred_questions?: string[]
  deferred_criteria?: { card: Acceptance; rule: string }[]
  clarification_rounds?: number
  can_continue?: boolean
  can_recheck?: boolean
  can_redesign?: boolean
  requires_new_cycle?: boolean
  points: string[]; review: string; history_count: number; code_summary: string
  reused: number; generated: number; issue: string; include_code: boolean
  p6?: boolean
  repairs?: string[]
  coverage?: { criterion: string; checks: { case_id: string; step: number }[] }[]
}

export function hasCoverageGap(data?: Delegation) {
  return !!(data?.deferred_questions?.length || data?.deferred_criteria?.length)
}

export function diagnosticHistory(events: FieldDiagnostic[]) {
  const counts = { filtered: 0, retry: 0, recovered: 0, isolated: 0, blocked: 0 }
  const rows: { event: FieldDiagnostic; index: number; paths: string[] }[] = []
  for (const [index, event] of events.entries()) {
    counts[event.action]++
    // Combine adjacent passive cleanups only. Parallel nodes and reattempts
    // can share both their label and their JSON path.
    const last = rows.at(-1)
    if (event.action === 'filtered' && event.activity_id && last?.event.action === 'filtered'
        && last.event.activity_id === event.activity_id && last.event.category === event.category
        && last.event.reason === event.reason) {
      last.paths.push(event.path)
    } else {
      rows.push({ event, index, paths: [event.path] })
    }
  }
  return { counts, rows: rows.reverse() }
}

// Strategy retries and isolated criteria can both arrive out of order. Use the
// frozen AC identifier, never an index or a match on non-unique business text.
export function scenarioRows(data: Delegation) {
  const cards = new Map(data.acceptance?.map(card => [card.id, card]))
  for (const { card } of data.deferred_criteria ?? []) cards.set(card.id, card)
  const scenarios = new Map(data.scenarios?.map(row => [row.id, row]))
  const strategies = new Map(data.strategies?.map(row => [row.id, row]))
  return Array.from(new Set([...scenarios.keys(), ...strategies.keys()]), id => {
    const scenario = scenarios.get(id)
    const strategy = strategies.get(id)
    const restricted = !!((scenario && scenario.status !== 'ready') || scenario?.execution_status === 'blocked'
      || strategy?.status === 'unsupported')
    const attention = !!((strategy && strategy.status !== 'designed') || (scenario && scenario.status !== 'ready')
      || scenario?.execution_status === 'failed' || scenario?.execution_status === 'blocked')
    return { id, scenario, strategy, card: cards.get(id), attention, restricted }
  })
}

// Server offsets count Unicode code points across the brief joined with newlines.
// The user sees each answer separately, so restart its line count at one.
export function sourceLines({ requirement, answers }: Pick<Delegation, 'requirement' | 'answers'>) {
  const lines: number[] = []
  for (const text of [requirement, ...answers]) {
    let line = 1
    for (const char of text) {
      lines.push(line)
      if (char === '\n') line++
    }
    lines.push(line)
  }
  return lines
}

export const clarificationStages: Record<string, string> = {
  analysis: '需求评估', planning: '测试设计', generation: '用例生成', review: '用例复核', admission: '执行计划核验',
}

export function clarificationHistory({ answers, clarifications }: Pick<Delegation, 'answers' | 'clarifications'>):
  { answer: string; stage?: string; questions?: string[]; replies?: Reply[] }[] {
  // Upgraded cycles only have question records for their most recent answers.
  return answers.map((answer, index) => {
    const record = clarifications?.at(index - answers.length)
    if (!record || record.answer !== answer) return { answer }
    return { answer, stage: clarificationStages[record.stage], questions: record.questions,
      ...(record.replies?.length && { replies: record.replies }) }
  })
}

export type ReplyDraft = { selected: string[]; text: string }

export function selectReply(draft: ReplyDraft, item: PendingDecision, option: string): ReplyDraft {
  if (!item.multiple) return { selected: [option], text: '' }
  const selected = draft.selected.includes(option) ? draft.selected.filter(s => s !== option)
    : [...draft.selected, option]
  return { selected, text: draft.text }
}

// Trust the current server question IDs only. Never send prompts, generated choices
// or a previously displayed suggestion without an explicit user selection.
export function collectReplies(items: PendingDecision[], drafts: Map<string, ReplyDraft>) {
  return items.map(({ id, multiple, options }) => {
    const draft = drafts.get(id)
    const selected = options.filter(o => draft?.selected.includes(o))
    const custom = draft?.text.trim() ?? ''
    const parts = multiple ? [...selected, custom] : [custom || selected[0]]
    const answer = parts.filter(Boolean).join('\n').trim()
    return { id, answer }
  })
}

// Only the host can identify an old technical question that can now be handled automatically.
export function canRedesign(data: Delegation) {
  return data.can_recheck === true && data.can_redesign === true && !responseUnknown(data) && !data.recovery_exhausted
}

export function designContinuation({ status, delegation }: Pick<Cycle, 'status' | 'delegation'>): Omit<Action, 'revision'> | undefined {
  if (status !== 'blocked' || !delegation || delegation.stage === 'execution'
      || delegation.requires_new_cycle || delegation.recovery_exhausted) return
  if (canRedesign(delegation)) return { action: 'continue_design' }
  if (delegation.pending_decisions?.length) return
  if (responseUnknown(delegation)) return delegation.questions.length ? undefined : { action: 'retry' }
  if (delegation.can_continue === true || delegation.can_recheck === true) return { action: 'continue_design' }
  if (!delegation.questions.length) return { action: 'retry' }
}

export function responseUnknown(data: Delegation) {
  return data.response_unknown ?? /模型响应未知|结果未知/.test(data.issue)
}

// A coverage gap alone does not mean all scenarios are blocked. In particular,
// keep the original error visible when preparation stopped for a different reason.
export function preparationStop(cycle: Cycle) {
  const data = cycle.delegation
  if (!data || responseUnknown(data) || data.requires_new_cycle) return
  if (data.recovery_exhausted) {
    // The last failure is still actionable evidence even when retry is disabled.
    if (cycle.status !== 'blocked' || data.stage === 'execution' || data.questions.length) return
  } else if (designContinuation(cycle)?.action !== 'retry'
      || (!cycle.preparation_report?.current && !hasCoverageGap(data))) return
  const scenes = data.scenarios ?? []
  if (scenes.some(s => s.status === 'ready')) return
  const impact = data.impacts?.find(item => item.roots.length && item.reason)
  if (impact) return { cause: impact }
  // Older cycles may have only individual records. Do not invent a root
  // from the first dependent item, or infer links from similar descriptions.
  const direct = scenes.find(s => s.status === 'blocked' && s.reason)
    ?? (!scenes.length && data.strategies?.find(s => s.status === 'unsupported' && s.reason))
  if (direct) return { cause: {
    roots: [direct.id], reason: direct.reason, suggestion: direct.suggestion, code: direct.code,
    affected: scenes.filter(s => s.status === 'dependent' && s.depends_on.includes(direct.id)).map(s => s.id),
  } }
  if (cycle.preparation_report?.current || scenes.length) return { cause: undefined }
}

export function preparationStatus({ status, delegation }: Pick<Cycle, 'status' | 'delegation'>) {
  if (!delegation) return
  if (delegation.stage === 'execution') {
    if (status === 'blocked' && hasCoverageGap(delegation)) return '覆盖不完整'
    return
  }
  if (delegation.requires_new_cycle) return '需重新核对范围'
  if (status !== 'blocked') return
  if (canRedesign(delegation)) return '可重新推导测试设计'
  if (responseUnknown(delegation)) return '模型响应未知'
  if (delegation.recovery_exhausted && !delegation.questions.length) return '已停止重复尝试'
  if (hasCoverageGap(delegation)) return delegation.questions.length ? '待核对规则' : '测试设计受限'
  if (delegation.can_recheck && !delegation.pending_decisions?.length) return '可复核已有回答'
  if (delegation.can_continue) return '可按已有信息继续'
  if (delegation.questions.length) {
    const conflict = delegation.pending_decisions?.some(item => item.kind === 'conflict')
      || delegation.acceptance?.some(item => item.status === 'conflict')
    return conflict ? '待核对需求冲突' : '待补充需求'
  }
}

export type DesignCheck = { number: string; step: number; action?: string; expected: string }

export function designChecks(data: Delegation, cases: Candidate[]) {
  if (data.stage !== 'execution' || !data.coverage?.length) return
  const byId = new Map(cases.map(item => [item.case_id, item]))
  const rows = new Map<string, DesignCheck[]>()
  for (const { criterion, checks } of data.coverage) {
    const links = rows.get(criterion) ?? []
    for (const { case_id, step } of checks) {
      const item = byId.get(case_id)
      // One original case step may expand into several browser operations.
      const original = item?.content.steps[step - 1]
      if (item && original) links.push({ number: item.number, step, expected: original.expected,
        ...(original.action && { action: original.action }) })
    }
    rows.set(criterion, links)
  }
  return rows
}

export type ProjectDefaults = Partial<Pick<Target, 'environment' | 'build_path' | 'build_field'
  | 'auto_regress' | 'auto_bug' | 'parallel_review'> & {
    url: string; include_code: boolean; model_planning: boolean; login_required: boolean
  }>

export type UiConsent = UiGrant & { ui_controller_id?: string }
export const noUiConsent = {
  ui_agent: false, ui_vision: false, ui_screenshot: false, ui_controller_id: undefined, ui_visual_id: undefined,
}

export function uiConsent(id: string | undefined, agent: boolean, vision: boolean, screenshot = false, visualId?: string): UiConsent {
  return agent && id ? {
    ui_agent: true, ui_controller_id: id, ui_vision: vision, ui_screenshot: screenshot,
    ui_visual_id: screenshot ? visualId : undefined,
  } : noUiConsent
}

export function uiControllerChanged(consent: UiConsent, id?: string, models?: Pick<Model, 'id'>[]) {
  return consent.ui_agent === true && (consent.ui_controller_id !== id ||
    (!!consent.ui_visual_id && !models?.some(model => model.id === consent.ui_visual_id)))
}

export function uiRequest(consent: UiConsent) {
  if (consent.ui_agent !== true) return {}
  if (!consent.ui_controller_id) throw new Error('请核对并选择授权的主控模型。')
  if (consent.ui_vision && consent.ui_screenshot) throw new Error('脱敏示意图与裁剪截图只能选择一种。')
  const visual = consent.ui_visual_id
  if (visual !== undefined && (consent.ui_screenshot !== true || typeof visual !== 'string' ||
      visual.trim() !== visual || visual.length > 100)) throw new Error('请核对裁剪截图授权和视觉模型。')
  return {
    ui_agent: true, ui_controller_id: consent.ui_controller_id,
    ...(consent.ui_vision === true && { ui_vision: true }),
    ...(consent.ui_screenshot === true && { ui_screenshot: true }),
    // An explicit empty string grants conditional crops to the controller. Never upgrade an absent field.
    ...(visual !== undefined && { ui_visual_id: visual }),
  }
}

export type Settings = UiConsent & {
  target: Target; url: string; allow_writes: boolean
  prepare_sessions?: boolean
  login: LoginChoice
  include_code: boolean; model_planning: boolean; remember: boolean
}

export function withProjectSkills(settings: Settings, skills: ProjectSkill[] = []) {
  const disabled = skills.filter(skill => !skill.enabled)
  const off = new Set(disabled.map(skill => skill.id))
  const data = {
    ...settings,
    ...(off.has('ui-automation') && noUiConsent),
    ...(settings.prepare_sessions && { prepare_sessions: settings.allow_writes && !off.has('ui-automation') }),
    include_code: settings.include_code && !off.has('code-analysis'),
    target: { ...settings.target, parallel_review: settings.target.parallel_review && !off.has('parallel-review') },
  }
  return { data, off, disabled }
}

// Never restore write or UI model consent or a previous build from project defaults.
export function fromDefaults(defaults: ProjectDefaults): Settings {
  const target = {
    ...blankTarget, environment: defaults.environment ?? '', build_path: defaults.build_path ?? '',
    build_field: defaults.build_field || 'build', auto_regress: !!defaults.build_path && !!defaults.auto_regress,
    auto_bug: defaults.auto_bug ?? true, parallel_review: !!defaults.parallel_review,
  }
  return {
    target, url: defaults.url ?? '', allow_writes: false, remember: true,
    login: defaults.login_required ? 'required' : 'off',
    include_code: !!defaults.include_code, model_planning: !!defaults.model_planning,
  }
}

export function changeAddress(data: Settings, url: string): Settings {
  return {
    ...data, url, allow_writes: false, prepare_sessions: false, ...noUiConsent,
    login: data.login === 'off' ? 'off' : 'required',
    target: { ...data.target, build: '', environment: '', build_path: '', build_field: 'build', auto_regress: false },
  }
}

export type ChatOrigin = { task_id: string; turn_id: string; proposal: TestProposal }

export function matchesChat(cycle: Cycle, chat: ChatOrigin): cycle is Cycle & { delegation: Delegation } {
  return cycle.chat?.task_id === chat.task_id && cycle.chat.turn_id === chat.turn_id &&
    cycle.delegation?.design_id === chat.proposal.design_id &&
    cycle.delegation.design_revision === chat.proposal.design_revision
}

export function designRef(projectId: string, design: Summary) {
  if (!design.id || !design.revision || design.project_id !== projectId ||
    design.mode === 'imported' || design.mode === 'delegated') throw new Error('请选择当前项目中已保存的需求。')
  return { design_id: design.id, design_revision: design.revision }
}

export function requestFor(projectId: string, design: Summary, settings: Settings, chat?: ChatOrigin) {
  const ref = designRef(projectId, design)
  if (chat && (chat.proposal.requirements ||
      chat.proposal.design_id !== design.id || chat.proposal.design_revision !== design.revision)) {
    throw new Error('本轮测试提案已变化，请刷新对话后核对。')
  }
  return { ...ref, ...authorization(projectId, settings, chat) }
}

export function authorization(projectId: string, settings: Settings, chat?: ChatOrigin) {
  if (chat && (!chat.task_id || !chat.turn_id || chat.proposal.cycle_id || chat.proposal.batch_id)) {
    throw new Error('本轮测试提案已变化，请刷新对话后核对。')
  }
  const { target, url, allow_writes, include_code, remember, model_planning } = settings
  const { build_path, build_field } = buildOptions(target)
  return {
    url: startAddress(url),
    ...(chat && { chat: { task_id: chat.task_id, turn_id: chat.turn_id } }),
    ...loginBinding(settings.login, projectId, url),
    authorized: true, browser_authorized: true, allow_writes, include_code, remember, model_planning,
    ...uiRequest(settings),
    ...(allow_writes && settings.prepare_sessions && { prepare_sessions: true }),
    auto_bug: target.auto_bug, auto_regress: target.auto_regress, parallel_review: target.parallel_review,
    ...(target.environment.trim() && { environment: target.environment.trim() }),
    ...(target.title.trim() && { title: target.title.trim() }),
    ...(target.build.trim() && { build: target.build.trim() }),
    ...(build_path && { build_path, build_field }),
  }
}

export const stages = ['需求评估', '测试设计', '用例复核', '测试执行', '缺陷与报告', '人工准出']

export function position(stage: Delegation['stage'], status: CycleStatus, resume?: CycleStatus | '') {
  if (status === 'waiting_login' && resume) status = resume
  if (stage === 'analysis') return 0
  if (stage === 'planning' || stage === 'generation') return 1
  if (stage === 'review' || stage === 'admission') return 2
  if (status === 'released') return 6
  if (status === 'awaiting_signoff') return 5
  if (status === 'waiting_fix' || status === 'awaiting_issue' || status === 'returned') return 4
  return 3
}

export function latestActivities(events: OutputEvent[], runId: string) {
  const latest = new Map<string, { label: string; detail: string; state: string }>()
  const fragments = new Map<string, string>()
  for (const row of events) {
    if (row.run_id !== runId || row.kind === 'activity.dependencies' || row.kind === 'browser.frame') continue
    const previous = latest.get(row.activity_id)
    const state = row.kind.startsWith('activity.') ? row.kind : previous?.state ?? ''
    let detail = row.text || previous?.detail || ''
    if (row.kind === 'output.delta') {
      const prefix = fragments.get(row.activity_id) === row.item_id ? previous?.detail ?? '' : ''
      detail = (prefix + row.text).slice(-120)
      fragments.set(row.activity_id, row.item_id)
    } else fragments.delete(row.activity_id)
    latest.delete(row.activity_id)
    latest.set(row.activity_id, { label: row.label, detail, state })
  }
  return [...latest.entries()].reverse().slice(0, 4)
}
