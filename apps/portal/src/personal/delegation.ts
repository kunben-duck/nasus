import type { Summary } from './api'
import type { CycleStatus } from './cycles'
import { blankTarget, buildOptions, startAddress, type Target } from './cycleConfig.ts'
import { loginBinding, type LoginChoice } from './cycleLogin.ts'
import type { OutputEvent } from './nodeOutput'

type EvidenceSpan = { text: string; start: number; end: number }
export type Acceptance = {
  id: string; description: string; evidence: EvidenceSpan[]
  verification: 'exact' | 'normalized' | 'semantic' | 'pending'
  verdict?: 'supported' | 'unsupported' | 'clarify'; reason?: string
  issue_kind?: 'missing' | 'conflict'
  original_description?: string; correction_reason?: string; fallback?: boolean
}
type Repair = { round: number; stage: string; target: string; reason: string }

export type Delegation = {
  design_id: string; design_revision: number; requirement: string
  stage: 'analysis' | 'semantic' | 'planning' | 'generation' | 'review' | 'admission' | 'execution'
  summary: string; risks: string[]; criteria: string[]; questions: string[]; answers: string[]
  acceptance?: Acceptance[]; repairs?: Repair[]; unknown?: boolean
  points: string[]; review: string; history_count: number; code_summary: string
  reused: number; generated: number; issue: string; include_code: boolean
}

export type ProjectDefaults = Partial<Pick<Target, 'environment' | 'build_path' | 'build_field'
  | 'auto_regress' | 'auto_bug' | 'parallel_review'> & {
    url: string; include_code: boolean; model_planning: boolean; login_required: boolean; explore: boolean
  }>

export type ExplorationOptions = { explore: boolean; visual_assist: boolean }

export type Settings = ExplorationOptions & {
  target: Target; url: string; allow_writes: boolean
  login: LoginChoice
  include_code: boolean; model_planning: boolean; remember: boolean
}

// Project defaults never carry write or layout-sharing permission, or a past build.
export function fromDefaults(defaults: ProjectDefaults): Settings {
  const target = {
    ...blankTarget, environment: defaults.environment ?? '', build_path: defaults.build_path ?? '',
    build_field: defaults.build_field || 'build', auto_regress: !!defaults.build_path && !!defaults.auto_regress,
    auto_bug: defaults.auto_bug ?? true, parallel_review: !!defaults.parallel_review,
  }
  return {
    target, url: defaults.url ?? '', allow_writes: false, remember: true,
    explore: defaults.explore ?? true, visual_assist: false,
    login: defaults.login_required ? 'required' : 'off',
    include_code: !!defaults.include_code, model_planning: !!defaults.model_planning,
  }
}

export function changeAddress(data: Settings, url: string): Settings {
  return {
    ...data, url, allow_writes: false, visual_assist: false,
    login: data.login === 'off' ? 'off' : 'required',
    target: { ...data.target, build: '', environment: '', build_path: '', build_field: 'build', auto_regress: false },
  }
}

export function requestFor(projectId: string, design: Summary, settings: Settings) {
  if (!design.id || !design.revision || design.project_id !== projectId ||
    design.mode === 'imported' || design.mode === 'delegated') throw new Error('请选择当前项目中已保存的需求。')
  const { target, url, allow_writes, include_code, remember, model_planning } = settings
  const { build_path, build_field } = buildOptions(target)
  return {
    design_id: design.id, design_revision: design.revision, url: startAddress(url),
    ...loginBinding(settings.login, projectId, url),
    authorized: true, browser_authorized: true, allow_writes, include_code, remember, model_planning,
    explore: settings.explore, visual_assist: settings.explore && settings.visual_assist,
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
  if (stage === 'analysis' || stage === 'semantic') return 0
  if (stage === 'planning' || stage === 'generation') return 1
  if (stage === 'review' || stage === 'admission') return 2
  if (status === 'released') return 6
  if (status === 'awaiting_signoff') return 5
  if (status === 'waiting_fix' || status === 'awaiting_issue' || status === 'returned') return 4
  return 3
}

const stageLabels = new Map([
  ['analysis', '需求评估'], ['semantic', '语义复核'], ['planning', '测试点设计'],
  ['generation', '用例生成'], ['review', '用例复核'], ['admission', '执行计划核验'],
])

export function repairLabel(repair: Repair) {
  const from = stageLabels.get(repair.stage) ?? '测试准备'
  const to = stageLabels.get(repair.target) ?? '测试准备'
  return from === to ? '重新进行' + to : from + ' → 返回' + to
}

export function acceptanceLabel(item: Acceptance) {
  if (item.verdict === 'clarify') {
    if (item.issue_kind === 'conflict') return '具体冲突'
    if (item.issue_kind === 'missing') return '缺少信息'
    return '需要核对'
  }
  if (item.verdict === 'unsupported') return '与原文不符'
  const verified = {
    exact: '原文一致', normalized: '格式归一后匹配', semantic: '语义一致', pending: '待语义复核',
  }[item.verification]
  if (item.fallback) return '原文回退 · ' + verified
  if (item.original_description && item.verification !== 'pending') return '已自主纠错 · ' + verified
  return verified
}

// A semantic question also travels as plain text for clients without a comparison view.
// Only suppress exact duplicates. Keep any separate follow-up and all legacy questions.
export function clarificationDetails(data: Pick<Delegation, 'acceptance' | 'questions'>) {
  const issues = data.acceptance?.filter(item => item.verdict === 'clarify') ?? []
  const shown = new Set(issues.filter(item => item.reason).map(item => item.id + ' ' + item.reason))
  return { issues, questions: data.questions.filter(question => !shown.has(question)) }
}

// Backend offsets refer to Unicode code points in the frozen requirement and
// its newline-delimited answers. Count astral characters once, as Python does.
export function evidenceLocator(data: Pick<Delegation, 'requirement' | 'answers'>) {
  const chars: string[] = []
  const parts = [data.requirement, ...data.answers].map((text, index) => {
    if (index) chars.push('\n')
    const start = chars.length
    chars.push(...text)
    return { start, end: chars.length, label: index ? '补充 ' + index : '需求原文' }
  })
  return ({ start, end, text }: EvidenceSpan) => {
    if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || start >= end ||
        end > chars.length || chars.slice(start, end).join('') !== text) return '原文位置待核对'
    const first = parts.find(part => part.start <= start && start < part.end)
    const last = parts.find(part => part.start < end && end <= part.end)
    if (!first || !last) return '原文位置待核对'
    const a = start - first.start + 1, b = end - last.start
    if (first !== last) return first.label + '第 ' + a + ' 字至' + last.label + '第 ' + b + ' 字'
    return first.label + ' · 第 ' + a + (a === b ? '' : '–' + b) + ' 字'
  }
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
