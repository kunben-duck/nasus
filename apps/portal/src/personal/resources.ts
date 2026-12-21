import { api } from './api'

export type ResourceKind = 'conversation' | 'requirement' | 'case' | 'code' | 'report' | 'draft' | 'scope' | 'import'

export interface Resource {
  kind: ResourceKind
  id: string
  title: string
  subtitle?: string
  status?: string
  revision?: number
  task_id?: string
  design_id?: string
  case_id?: string
  root_id?: string
  updated_at?: string
  source?: string
  count?: number
}

export type ResourcePage = { items: Resource[]; total: number; pending?: boolean }
export const MAX_RESOURCES = 8
export const resourceLabels: Record<ResourceKind, string> = {
  conversation: '对话', requirement: '需求', case: '用例', code: '代码', report: '回归报告',
  draft: '用例草稿', scope: '需求草稿', import: '导入记录',
}

export function resourceKey(resource: Resource) {
  return resource.kind + ':' + resource.id
}

export function fetchResources(projectId: string, kind: ResourceKind, q = '', offset = 0, limit = 30, filter = 'all') {
  const params = new URLSearchParams({ kind, q: q.trim(), offset: String(offset), limit: String(limit), filter })
  return api<ResourcePage>('projects/' + encodeURIComponent(projectId) + '/resources?' + params)
}
