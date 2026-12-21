import type { Summary } from './api'
import type { CycleStatus } from './cycles'
import { blankTarget, buildOptions, startAddress, type Target } from './cycleConfig.ts'
import { loginBinding, type LoginChoice } from './cycleLogin.ts'
import type { OutputEvent } from './nodeOutput'

export type Delegation = {
  design_id: string; design_revision: number; requirement: string
  stage: 'analysis' | 'planning' | 'generation' | 'review' | 'admission' | 'execution'
  summary: string; risks: string[]; criteria: string[]; questions: string[]; answers: string[]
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
