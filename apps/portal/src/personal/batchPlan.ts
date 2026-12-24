import type { Summary } from './api'
import type { CycleStatus } from './cycles'
import { authorization, designRef, type ChatOrigin, type Delegation, type Settings } from './delegation.ts'

export const batchLimit = 20
export const priorities = { high: '高', normal: '普通', low: '低' } as const
export type RequirementRef = ReturnType<typeof designRef>
export type BatchRequirement = RequirementRef & { priority: keyof typeof priorities; depends_on: string[] }

export const batchLabels = { running: '推进中', attention: '待处理', awaiting_signoff: '待人工准出', released: '已准出' }
type CaseCounts = {
  case_total: number; passed: number; failed: number; unverified: number; reused: number
  criteria_total: number; criteria_passed: number; criteria_checked: number
  open_issues: number; closed_issues: number; regressions: number
}
export type BatchSummary = CaseCounts & {
  id: string; title: string; environment: string; origin: string; entry_path: string
  browser_origins?: string[]
  created_at: string; updated_at: string; status: keyof typeof batchLabels
  total: number; reported: number; blocked: number; passed_requirements: number; mixed_builds: boolean
  allow_writes: boolean; ui_agent?: boolean; ui_vision?: boolean; ui_screenshot?: boolean; login_required: boolean; auto_regress: boolean
}
export type BatchItem = CaseCounts & BatchRequirement & {
  cycle_id: string; title: string; status: CycleStatus; stage: Delegation['stage']
  waiting_on: string[]; reason: string; run_count: number; report_id: string
  reuse_sources: string[]; build: string
}
export type Batch = BatchSummary & { items: BatchItem[]; markdown: string }

// Keep the original versions across navigation. Refreshing the workspace must
// never silently substitute the newest requirement or grant a new permission.
export function batchSetupRoute(refs: RequirementRef[]) {
  return 'start-batch/' + refs.map(ref => encodeURIComponent(ref.design_id) + ':' + ref.design_revision).join(',')
}

export function initialBatch(path = ''): RequirementRef[] {
  if (!path) return []
  return path.split(',').slice(0, batchLimit + 1).map(pin => {
    const [id, version, extra] = pin.split(':')
    try {
      if (extra === undefined && /^[1-9]\d*$/.test(version)) {
        return { design_id: decodeURIComponent(id), design_revision: Number(version) }
      }
    } catch { /* Preserve a malformed entry as invalid until explicitly removed. */ }
    return { design_id: '', design_revision: 0 }
  })
}

export function planItem({ design_id, design_revision }: RequirementRef): BatchRequirement {
  return { design_id, design_revision, priority: 'normal', depends_on: [] }
}

export function planError(rows: BatchRequirement[]) {
  if (rows.length < 2 || rows.length > batchLimit) return '每批请选择 2 至 ' + batchLimit + ' 份需求。'
  const graph = new Map(rows.map(row => [row.design_id, row.depends_on]))
  if (graph.size !== rows.length) return '同一需求不能在批次内重复提交。'
  if (rows.some(row => row.depends_on.length !== new Set(row.depends_on).size)) return '同一前置需求不能重复指定。'
  const visiting = new Set<string>()
  const seen = new Set<string>()
  function cyclic(id: string): boolean {
    if (visiting.has(id)) return true
    if (seen.has(id)) return false
    visiting.add(id)
    if (graph.get(id)?.some(cyclic)) return true
    visiting.delete(id)
    seen.add(id)
    return false
  }
  if (rows.some(r => r.depends_on.some(id => !graph.has(id)))) return '前置需求必须在本批次中。'
  if (rows.some(r => cyclic(r.design_id))) return '存在循环依赖，请调整前置需求。'
  return ''
}

export function sameBatch(rows: RequirementRef[], pins: RequirementRef[]) {
  if (rows.length !== pins.length) return false
  const versions = new Map(pins.map(pin => [pin.design_id, pin.design_revision]))
  return versions.size === rows.length && new Set(rows.map(row => row.design_id)).size === rows.length &&
    rows.every(row => versions.get(row.design_id) === row.design_revision)
}

export function batchRequest(projectId: string, designs: Summary[], rows: BatchRequirement[], settings: Settings, chat?: ChatOrigin) {
  const error = planError(rows)
  if (error) throw new Error(error)
  const proposed = chat?.proposal.requirements
  if (chat && (!proposed || !sameBatch(rows, proposed))) {
    throw new Error('本轮测试提案已变化，请刷新对话后核对。')
  }
  const requirements = rows.map(row => {
    const design = designs.find(item => item.id === row.design_id && item.revision === row.design_revision)
    if (!design) throw new Error('需求版本已失效，请重新选择。')
    return { ...designRef(projectId, design), priority: row.priority, depends_on: row.depends_on }
  })
  return { requirements, ...authorization(projectId, settings, chat) }
}
