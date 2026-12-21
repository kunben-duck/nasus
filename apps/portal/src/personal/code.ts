import type { Resource } from './resources'

export type Mode = 'branch' | 'commit' | 'workspace' | 'snapshot'
export const modes: Record<Mode, string> = { workspace: '工作区', branch: '分支', commit: '提交', snapshot: '目录快照' }
export const states: Record<string, string> = {
  queued: '排队中', running: '分析中', unlocking: '等待读取凭据', sending: '模型解读中', failed: '失败',
  unknown: '结果未知', done: '已完成', cached: '复用已有解读',
}
export type Options = { root_id: string; mode: Mode; strategy: string; base: string; target: string }
export type Root = {
  id: string; current_id: string | null; path: string; active: number; busy: boolean; error?: string; exclusions: string
  reports: { id: string; args: Options; created: string; state: string }[]
}
export type Proposal = { token: string; count: number; path: string; skipped: Record<string, number>; sample: string[] }
export type CodeCase = {
  id: string; title: string; number: string; revision: number; confirmed: boolean; design: string
}
export type Edge = { from: string; to: string; kind: string; line: number; call?: number }
export type Boundary = [string, number, string]
export type Summary = {
  id: string; created: string; files: number; edges: number; routes: number; symbols: number; unresolved: number
  added: number; removed: number; modified: number; parsed: number; ms: number; skipped: Record<string, number>
}
export type Profile = {
  snapshots: Summary[]; total: number; refs: { ref: string; sha: string }[]
  items: { path: string; symbols: [string,number,number][]; routes: [string,number][]; status: string }[]
  cases: CodeCase[]; links: { path: string; case_id: string; revision: number }[]; edges: Edge[]; unknown: Boundary[]
}
export type Hunk = {
  old_line: number; new_line: number; added: number; removed: number; plus: string; minus: string
  old_symbols: string[]; new_symbols: string[]; truncated: boolean
}
export type Report = {
  id: string; state: string; error?: string; args: Options; root_id: string; active: boolean
  meta: { start: string; end: string; base?: string; index?: string; skipped?: Record<string,number>
    layers?: Record<string,string[]>; layer_diffs?: Record<string,Record<string,Hunk[]>> }
  changes: { path: string; kind: string; hunks: Hunk[]; before?: string; after?: string; routes: [string,number][] }[]
  impacts: { path: string; chain: Edge[]; side: string; depth: number; routes: [string,number][] }[]
  unknown: Boundary[]; unknown_count: number; gaps: string[]
  recommendations: (CodeCase & { level: string; reason: string; path: string; outdated: boolean })[]
  chosen: string[]
  advice: { state: string; reply?: { summary: string; risks: string[]; suggestions: string[] }; error?: string
    served: string; usage: { total_tokens?: number }; elapsed?: number }[]
}
export type PanelProps = {
  project: string; refresh: () => Promise<void>
  attach: (resource: Resource) => void
  onReport: (comparison: { root_id: string; report_id: string }, text?: string) => void
}
export function codeURL(project: string, root = '', report = '') {
  return '#code/' + [encodeURIComponent(project), root, report].join('/')
}

export function localTime(value: string) {
  return new Date(value.replace(' ', 'T') + 'Z').toLocaleString('zh-CN', { hour12: false })
}
