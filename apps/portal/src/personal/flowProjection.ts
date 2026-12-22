import type { Cycle, Run } from './cycles'
import { runLabels } from './cycles.ts'
import type { OutputEvent } from './nodeOutput'

// The map describes the lifecycle. Its cards are never evidence that a node ran.
export const flowStages = [
  { id: 'analysis', label: '需求分析', hint: '风险评估与验收依据', icon: 'article' },
  { id: 'planning', label: '测试设计', hint: '测试点与历史覆盖', icon: 'account_tree' },
  { id: 'generation', label: '用例生成', hint: '分批生成与修正', icon: 'checklist' },
  { id: 'review', label: '质量复核', hint: '独立复核与授权核对', icon: 'fact_check' },
  { id: 'admission', label: '执行准备', hint: '核验计划并纳入用例', icon: 'playlist_add_check' },
  { id: 'execution', label: '测试执行', hint: '环境、操作与断言', icon: 'play_circle' },
  { id: 'defects', label: '缺陷跟踪', hint: '失败归因与缺陷处理', icon: 'bug_report' },
  { id: 'regression', label: '回归验证', hint: '新构建就绪后按需执行', icon: 'replay' },
  { id: 'report', label: '测试报告', hint: '汇总证据与准出评估', icon: 'assessment' },
  { id: 'release', label: '人工准出', hint: '审阅报告并签署或退回', icon: 'how_to_reg' },
] as const

export type Stage = typeof flowStages[number]['id']
export type StageChoice = { stage: Stage; runId?: string; node?: string; path?: boolean }
type Context = Pick<Cycle, 'id' | 'delegation' | 'status'> & { runs: Pick<Run, 'id' | 'build' | 'kind'>[] }
type Node = { first: OutputEvent; last: OutputEvent; state: string; stage: Stage; correction: boolean }
type Occurrence = {
  runId: string; title: string; events: OutputEvent[]; nodes: Map<string, Node>; state: string
  corrections: number; latest: Node; target?: Stage
}

const states = new Map([
  ['activity.started', '进行中'], ['activity.pending', '待开始'], ['activity.stopped', '已停止'],
  ['activity.completed', '已完成'], ['activity.failed', '失败'], ['activity.unknown', '结果未知'],
  ['activity.waiting', '等待中'], ['activity.blocked', '已阻塞'],
])
const preparation = flowStages.slice(0, 5)
const labels = new Map<string, Stage>([
  ['需求质量与风险评估', 'analysis'], ['历史覆盖与代码影响', 'analysis'], ['历史用例覆盖', 'analysis'],
  ['验收语义一致性复核', 'analysis'], ['验收条件自主纠错', 'analysis'], ['验收条件原文回退', 'analysis'],
  ['测试点设计与历史复用', 'planning'],
  ['独立用例质量与覆盖复核', 'review'], ['操作依据与授权核对', 'review'],
  ['复核通过 · 自动纳入', 'admission'], ['失败归因复核', 'defects'], ['回归覆盖复核', 'defects'],
])

function fields(event: OutputEvent) {
  if (event.kind !== 'activity.started' || !event.detail) return {}
  try { return JSON.parse(event.detail) ?? {} } catch { return {} }
}
function phase(value: unknown) {
  return value === 'semantic' ? 'analysis' : preparation.find(s => s.id === value)?.id
}
function stageOf(row: OutputEvent, parent: Node | undefined, work: Stage, fallback: Stage) {
  if (parent?.first.role === 'browser') return parent.stage
  if (row.role === 'report') return 'report'
  if (row.role === 'gate' || row.role === 'release') return 'release'
  if (row.role === 'triage' || row.role === 'defects') return 'defects'
  if (row.role === 'browser' || row.role === 'executor') return work
  const known = phase(fields(row).stage) ?? labels.get(row.label)
  if (known) return known
  // Older workspaces predate the stage field. Match only producer-owned labels.
  if (row.label.startsWith('用例生成 · 第')) return 'generation'
  if (row.label.startsWith('执行计划核验 · ')) return 'admission'
  if (row.label.startsWith('用例理解 · ')) return work
  return fallback
}

function result(part: Occurrence) {
  const nodes = [...part.nodes.values()]
  const last = part.latest
  if (last.stage === 'release' && part.events.some(e => e.kind === 'release.signed')) return '已签署'
  if (nodes.some(n => n.state === '进行中')) return '进行中'
  if (last.stage === 'release') {
    const gate = nodes.findLast(n => n.first.role === 'gate' || n.first.role === 'release')
    if (gate?.state === '等待中') return '待签署'
    if (gate?.state === '已完成') return gate.last.text.startsWith('退回补测') ||
      part.events.some(e => fields(e).action === 'return') ? '已退回' : '待核对'
    if (gate) return gate.state
  }
  if (last.stage === 'execution' || last.stage === 'regression') {
    // A successful environment check cannot erase an earlier failed case.
    const failed = nodes.find(n => n.state === '失败' || n.state === '结果未知' || n.state === '已阻塞')
    if (failed) return failed.state === '失败' ? '有失败' : failed.state
  }
  return last.state
}

// Consume the cycle stream once, bounded by the selected run AND its replay cursor.
// Activity identifiers, control state and browser decisions are scoped to their own run.
export function projectFlow(events: OutputEvent[], cycle: Context, cursor: number, live: boolean) {
  const parts = new Map<Stage, Occurrence[]>()
  const records = new Map(cycle.runs.map(r => [r.id, r]))
  const runs = new Map<string, OutputEvent[]>()
  const all = new Map<string, Node>()
  const invalid = new Set<Stage>()
  let current: Stage = cycle.delegation ? 'analysis' : 'execution'
  let lastRun = ''
  let control: OutputEvent | undefined
  let work: Stage = 'execution'
  let title = ''
  for (const row of events) {
    if (row.seq > cursor) break
    if (row.task_id !== cycle.id) continue
    const id = row.run_id
    if (id !== lastRun) {
      lastRun = id
      all.clear()
      const info = records.get(id)
      const kind = info?.kind ?? fields(row).run_kind
      work = kind === 'regression' ? 'regression' : 'execution'
      current = cycle.delegation && !runs.size && work === 'execution' ? 'analysis' : work
      runs.set(id, [])
      control = undefined
      title = '第 ' + runs.size + ' 次 · ' + (Object.hasOwn(runLabels, kind) ? runLabels[kind as Run['kind']] : '运行')
        + (info?.build ? ' · ' + info.build : '')
    }
    runs.get(id)!.push(row)
    if (row.activity_id === id && row.role === 'controller') {
      control = row
      continue
    }
    const data = fields(row)
    let node = all.get(row.activity_id)
    if (!node) {
      const stage = stageOf(row, all.get(row.parent_activity_id ?? ''), work, current)
      const correction = !!phase(data.target) || row.label.startsWith('自主纠错 · 第')
      node = { first: row, last: row, state: '进行中', stage, correction }
      all.set(row.activity_id, node)
    }
    if (row.role !== 'controller') current = node.stage
    const key = node.stage
    const list = parts.get(key) ?? []
    if (!list.length || list.at(-1)!.runId !== id) {
      list.push({ runId: id, title, events: [], nodes: new Map(), state: '', corrections: 0, latest: node })
      parts.set(key, list)
    }
    const part = list.at(-1)!
    if (node.correction && !part.nodes.has(row.activity_id)) {
      part.corrections++
      part.target = phase(data.target)
      // A correction invalidates downstream preparation until each checkpoint runs again.
      const start = preparation.findIndex(s => s.id === (part.target ?? key))
      if (start >= 0) for (const s of preparation.slice(start)) invalid.add(s.id)
    } else if (!node.correction && row.kind === 'activity.started' && row.role !== 'controller') {
      invalid.delete(key)
      if (key === 'review' && invalid.has('generation')) invalid.delete('generation')
    }
    part.nodes.set(row.activity_id, node)
    part.events.push(row)
    node.state = states.get(row.kind) ?? node.state
    if (row.kind !== 'activity.dependencies' && row.kind !== 'browser.frame') {
      node.last = row
      part.latest = node
    }
  }
  const now = live && (!lastRun || cycle.runs.at(-1)?.id === lastRun)
  const started = parts.has('review') || parts.has('admission') || parts.has('execution')
  const stages = flowStages.map((stage, index) => {
    const list = parts.get(stage.id) ?? []
    for (const part of list) part.state = result(part)
    const latest = list.at(-1)
    // An earlier release/report never advances the gate on a new build.
    const perRun = stage.id === 'release' || stage.id === 'report' || stage.id === work
    const part = perRun && latest?.runId !== lastRun ? undefined : latest
    let state = part?.state ?? '待开始'
    if (!part && index < preparation.length && !cycle.delegation) state = '沿用用例'
    if (!part && stage.id === 'generation' && cycle.delegation && started) state = '复用历史'
    if (!part && stage.id === 'regression' && stage.id !== work) state = '按需执行'
    if (invalid.has(stage.id)) state = part?.latest.correction ? '修正中' : '待重核'
    if (current === stage.id) {
      if (control?.kind === 'activity.blocked') state = '已阻塞'
      if (control?.kind === 'activity.unknown') state = '结果未知'
      if (control?.kind === 'activity.waiting' || (now && cycle.status === 'paused')) state = '已暂停'
      if (now && cycle.status === 'waiting_login') state = '等待登录'
    }
    if (now && stage.id === 'defects') {
      if (cycle.status === 'waiting_fix') state = '待修复'
      if (cycle.status === 'awaiting_issue') state = '待提单'
    }
    return { ...stage, state, part, list }
  })
  return { stages, current, lastRun, runs, control, title }
}

export type Flow = ReturnType<typeof projectFlow>
