import { useEffect, useState } from 'react'
import { errorText, pending, statusLabels, type Status } from './api'
import { batchLimit, type RequirementRef } from './batchPlan'
import { codeURL, localTime } from './code'
import { fetchResources, resourceKey, type Resource, type ResourcePage } from './resources'
import { caseLink } from './tasks'
import './library.css'

const pages = {
  requirements: { title: '需求库', kind: 'requirement', search: '搜索需求', icon: 'description',
    empty: '可在这里粘贴或导入需求。对话生成的需求草稿和待确认范围也会显示在这里。' },
  cases: { title: '用例库', kind: 'case', search: '搜索用例编号或标题', icon: 'check_circle',
    empty: '导入 Excel 或 CSV，或在对话中生成测试用例。草稿会自动显示在这里，确认后才会正式入库。' },
  reports: { title: '回归报告', kind: 'report', search: '搜索回归报告', icon: 'account_tree',
    empty: '在已授权目录中分析代码变更后，可在这里查看报告并引用到对话。' },
} as const
const filters = { all: '全部用例', pending: '待确认', confirmed: '已确认', imports: '导入记录' }
type Filter = keyof typeof filters
type Props = {
  page: keyof typeof pages; projectId?: string; project: string; version: number
  open: (path: string) => void; attach: (resource: Resource) => void
  importCases: () => void; importDocument: () => void; busy: boolean
  delegate?: (id: string) => void
  startBatch?: (refs: RequirementRef[]) => void
}
const pageSize = 30

function pathFor(item: Resource, project: string) {
  if (item.kind === 'draft') return 'task/' + item.task_id + '/draft/' + item.id
  if (item.kind === 'scope') return 'task/' + item.task_id
  if (item.kind === 'case') return caseLink(item.design_id!, item.case_id ?? item.id).slice(1)
  if (item.kind === 'report') return codeURL(project, item.root_id, item.id).slice(1)
  return item.design_id ?? item.id
}

function badge(item: Resource) {
  if (item.kind === 'import') return (item.count ?? 0) + ' 条用例'
  if (item.kind === 'report') return '已生成'
  if (item.kind === 'draft') return '待复核草稿'
  if (item.kind === 'scope') return '需求草稿'
  if (item.status === 'pending') return '待确认'
  return statusLabels[item.status as Status] ?? item.status
}

function origin(item: Resource) {
  if (item.kind === 'import' || item.kind === 'scope') return
  if (item.source === 'imported') return '历史导入'
  if (item.source === 'delegated') return 'nasus 自动纳入'
  if (item.source === 'agent') return 'nasus 生成'
  if (item.kind === 'case') return '需求生成'
  if (item.kind === 'report') return '代码分析'
}

function LibraryRow({ item, busy, project, open, attach, delegate, batch }: Pick<Props, 'busy' | 'project' | 'open' | 'attach' | 'delegate'> & {
  item: Resource
  batch?: { checked: boolean; disabled: boolean; toggle: () => void }
}) {
  const path = pathFor(item, project)
  const sourceTask = item.task_id && item.kind !== 'draft' && item.kind !== 'scope'
  const label = item.kind === 'draft' ? '去复核' : item.kind === 'scope' ? '查看对话'
    : item.kind === 'import' ? '查看本批' : '查看'
  const meta = [origin(item), item.subtitle, item.updated_at && localTime(item.updated_at)].filter(Boolean)
  return <li className="libraryRow">
    <div className="libraryEntry">
      {batch && <label className="librarySelect">
        <input type="checkbox" aria-label={'选择需求 ' + item.title} checked={batch.checked}
          disabled={busy || batch.disabled} onChange={batch.toggle} />
      </label>}
      <div className="libraryRecord">
        <button className="libraryTitle" title={item.title} disabled={busy} onClick={() => open(path)}>
          {item.title}
        </button>
        <small>{meta.join(' · ')}</small>
      </div>
    </div>
    <span className="libraryBadge" data-state={item.status}>{badge(item)}</span>
    <div className="libraryActions">
      {sourceTask && <button disabled={busy} onClick={() => open('task/' + item.task_id)}>来源对话</button>}
      <button disabled={busy} onClick={() => open(path)}>{label}</button>
      {item.kind !== 'import' && <button className="libraryAttach" disabled={busy} onClick={() => attach(item)}>
        引用到对话
      </button>}
      {delegate && item.kind === 'requirement' && <button disabled={busy} className="libraryDelegate"
        onClick={() => delegate(item.id)}>交给 nasus 全程测试</button>}
    </div>
  </li>
}

export function ProjectLibrary(props: Props) {
  // A different project always starts with its own list, query and cursor.
  return <LibraryList key={props.page + ':' + (props.projectId ?? props.project)} {...props} />
}

function LibraryList({ page, projectId, project, version, open, attach, delegate, startBatch, importCases, importDocument, busy }: Props) {
  const info = pages[page]
  const [filter, setFilter] = useState<Filter>('all')
  const [query, setQuery] = useState('')
  const [offset, setOffset] = useState(0)
  const [reload, setReload] = useState(0)
  const [selected, select] = useState<RequirementRef[]>([])
  const [result, setResult] = useState<{ key: string; data?: ResourcePage; error?: string }>()
  const imports = filter === 'imports'
  const kind = imports ? 'import' : info.kind
  const term = query.trim()
  const key = JSON.stringify([kind, filter, term, offset])
  const current = result?.key === key ? result : undefined
  const data = current?.data
  const search = imports ? '搜索导入文件或工作表' : info.search
  const disabled = busy || !project.trim()
  const batching = page === 'requirements' && projectId && startBatch

  function batchControl(item: Resource) {
    if (!batching || item.kind !== 'requirement') return
    const checked = selected.some(r => r.design_id === item.id)
    return {
      checked,
      disabled: !checked && (!item.revision || pending(item.status as Status) || selected.length >= batchLimit),
      toggle: () => select(checked ? selected.filter(r => r.design_id !== item.id)
        : [...selected, { design_id: item.id, design_revision: item.revision! }]),
    }
  }

  useEffect(() => {
    if (!data?.pending) return
    const timer = window.setTimeout(() => setReload(n => n + 1), 1500)
    return () => window.clearTimeout(timer)
  }, [data])

  useEffect(() => {
    if (!projectId) return
    let disposed = false
    const timer = window.setTimeout(async () => {
      try {
        const response = await fetchResources(projectId, kind, term, offset, pageSize, imports ? 'all' : filter)
        if (disposed) return
        // A reviewed draft may have left the last page during a background refresh.
        if (offset && offset >= response.total) {
          setOffset(Math.floor(Math.max(0, response.total - 1) / pageSize) * pageSize)
        } else setResult({ key, data: response })
      } catch (e) {
        if (!disposed) setResult({ key, error: errorText(e) })
      }
    }, term ? 200 : 0)
    return () => { disposed = true; window.clearTimeout(timer) }
  }, [projectId, kind, term, offset, filter, imports, key, version, reload])

  function selectFilter(next: Filter) {
    if ((next === 'imports') !== imports) setQuery('')
    setFilter(next)
    setOffset(0)
  }

  const empty = term ? '没有匹配的记录。' : imports ? '导入 Excel 或 CSV 后，可按批次查看历史用例。'
    : filter !== 'all' ? '暂无' + filters[filter] + '的用例。' : info.empty
  return <section className="projectLibrary" aria-label={info.title}>
    <header>
      <h1>{info.title}</h1>
      {page === 'cases' && <button className="primary" onClick={importCases} disabled={disabled}>
        <i aria-hidden="true">upload_file</i>导入历史用例
      </button>}
      {page === 'requirements' && <button className="primary" onClick={importDocument} disabled={disabled}>
        <i aria-hidden="true">upload_file</i>新增需求
      </button>}
    </header>
    <div className="libraryToolbar">
      {page === 'cases' && <div className="libraryFilters" role="group" aria-label="用例筛选">
        {(Object.keys(filters) as Filter[]).map(value =>
          <button key={value} aria-pressed={filter === value} onClick={() => selectFilter(value)}>
            {filters[value]}
          </button>)}
      </div>}
      <input type="search" maxLength={300} value={query} placeholder={search} aria-label={search}
        onChange={e => { setQuery(e.target.value); setOffset(0) }} disabled={!projectId} />
      {batching && <>
        <small role="status">{selected.length ? '已选 ' + selected.length + ' / ' + batchLimit + ' 份' : '勾选 2 至 ' + batchLimit + ' 份需求，一次授权'}</small>
        {selected.length > 0 && <button disabled={busy} onClick={() => select([])}>清空选择</button>}
        <button className="libraryDelegate" disabled={busy || selected.length < 2} onClick={() => startBatch(selected)}>
          <i aria-hidden="true">playlist_play</i>批量全程测试
        </button>
      </>}
    </div>
    {data?.pending && <p className="muted" role="status">正在生成回归报告，完成后会自动显示。</p>}
    {current?.error ? <div className="error" role="alert">{current.error}
      <button disabled={busy} onClick={() => setReload(n => n + 1)}>重新读取</button>
    </div> : projectId && !data ? <p className="libraryEmpty" role="status">正在读取…</p>
      : data?.items.length ? <>
        <div className="librarySummary" role="status">
          共 {data.total} {imports ? '批' : '条'}{data.total > pageSize && ' · 当前 ' + (offset + 1) + '–' + (offset + data.items.length)}
        </div>
        <ul className="libraryRows">{data.items.map(item =>
          <LibraryRow key={resourceKey(item)} item={item} project={project} busy={busy} open={open} attach={attach}
            delegate={delegate} batch={batchControl(item)} />
        )}</ul>
        {data.total > pageSize && <div className="libraryPages">
          <button disabled={!offset} onClick={() => setOffset(offset - pageSize)}>上一页</button>
          <small>{1 + offset / pageSize} / {Math.ceil(data.total / pageSize)}</small>
          <button disabled={offset + pageSize >= data.total} onClick={() => setOffset(offset + pageSize)}>下一页</button>
        </div>}
      </> : data?.pending && !term ? null : <div className="libraryEmpty" role="status">
        <i aria-hidden="true">{imports ? 'upload_file' : info.icon}</i>
        <p>{project.trim() ? empty : '请先选择或填写项目名称。'}</p>
        {term && <button onClick={() => { setQuery(''); setOffset(0) }}>清除搜索</button>}
      </div>}
  </section>
}
