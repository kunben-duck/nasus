import { memo, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { api, errorText, readOutput, type Workspace } from './api'
import { cycleRoles } from './nodeOutput'
import { modelLabel } from './tasks'
import {
  asText, logPath, logSources, logStates, totalTokens, type LogDetail, type LogPage, type LogRow,
  type LogSettings, type LogTarget,
} from './modelLogData'
import './model-logs.css'

const roles: Record<string, string> = { ...cycleRoles, tester: '连接与工具测试', visual: '视觉模型' }
const stamp = new Intl.DateTimeFormat('zh-CN', { hour12: false, month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit' })
function clock(raw: string) {
  const instant = Date.parse(raw)
  return Number.isFinite(instant) ? stamp.format(instant) : raw
}
function ms(n: number | null) {
  return n == null ? '—' : n.toLocaleString() + ' ms'
}
function actor(row: LogRow) {
  return row.label || roles[row.role] || row.role
}

// One in-flight GET per pane. Switching nodes, pages or calls must never briefly
// display the previous operation's content. No model requests are retried here.
function useLogs<T extends LogPage | LogDetail>(path: string, follow: boolean, revision: number | string): { data?: T; error?: string } {
  const [view, show] = useState<{ path: string; data?: T; error?: string }>()
  useEffect(() => {
    const ctrl = new AbortController()
    let timer: number
    async function update(initial = false) {
      if (initial || !document.hidden) {
        try {
          const reply = await readOutput(path, ctrl.signal, '无法读取模型日志，记录可能已清理。')
          const data: T = await reply.json()
          if (ctrl.signal.aborted) return
          show({ path, data })
          if ('status' in data && data.status !== 'running') return
        } catch (e) {
          if (ctrl.signal.aborted) return
          show({ path, error: errorText(e) })
        }
      }
      if (follow) timer = window.setTimeout(update, 2000)
    }
    void update(true)
    return () => { ctrl.abort(); window.clearTimeout(timer) }
  }, [path, follow, revision])
  return view?.path === path ? view : {}
}

function Preferences({ settings, done, cancel }: {
  settings: LogSettings; done: (notice: string) => void; cancel: () => void
}) {
  const [busy, saving] = useState(false)
  const [error, fail] = useState('')
  async function save(next?: LogSettings) {
    if (busy) return
    if (!next && !window.confirm('清空本机所有项目的模型日志，包括正在调用的记录？无法撤销。任务会继续运行。')) return
    if (next?.detailed && !settings.detailed &&
      !window.confirm('今后的模型请求、响应和流式内容将在本机保存，脱敏后仍可能含业务信息。确认开启详细记录吗？')) return
    if (next && next.retention_days < settings.retention_days &&
      !window.confirm('缩短保留时间会自动清理更早的日志，无法恢复。继续吗？')) return
    saving(true)
    fail('')
    try {
      if (next) {
        await api<LogSettings>('model-logs/settings', next)
        done('记录设置已保存')
      } else {
        const result = await api<{ deleted: number }>('model-logs/clear', { confirm: true })
        done('已清理 ' + result.deleted + ' 条记录')
      }
    } catch (e) { fail(errorText(e)) } finally { saving(false) }
  }
  return <form className="mlSettings" onSubmit={e => {
    e.preventDefault()
    const values = new FormData(e.currentTarget)
    void save({ detailed: values.has('detailed'), retention_days: Number(values.get('days')) })
  }}>
    <h3>本机记录设置</h3>
    <p>适用于所有项目。默认仅保留调用摘要和诊断结果。</p>
    <label className="mlCheck"><input type="checkbox" name="detailed" defaultChecked={settings.detailed} />记录详细内容</label>
    <p>仅对开启后的新调用保存请求、响应和流式内容。密钥等敏感字段、图片和思考内容会被隐藏，仍可能包含需求、代码或个人信息。请仅在必要时开启。</p>
    <p>关闭后，已有详细记录会保留到自动清理或手动清空。</p>
    <label className="mlDays">保留天数<input type="number" name="days" min={1} max={30} required
      defaultValue={settings.retention_days} />天</label>
    <p>可选 1 至 30 天，到期自动清理。记录超过 10,000 条或正文超过 256 MiB 时，也会优先清理最早的日志。</p>
    {error && <p className="mlError" role="alert">{error}</p>}
    <footer>
      <button className="mlDanger" type="button" disabled={busy} onClick={() => void save()}>清空全部日志</button>
      <button type="button" disabled={busy} onClick={cancel}>取消</button>
      <button type="submit" className="primary" disabled={busy}>保存设置</button>
    </footer>
  </form>
}

export function ModelLogFilters({ space, filters, search }: { space: Workspace; filters: LogTarget; search: (target: LogTarget) => void }) {
  const advanced = Boolean(filters.model_id || filters.trace_id || filters.role || filters.error_code)
  const [extra, setExtra] = useState(advanced)
  const projects = space.projects
  const models = [...new Set(space.models.map(m => m.model))]
  return <form autoComplete="off" className="mlFilters" onSubmit={e => {
    e.preventDefault()
    const values = new FormData(e.currentTarget)
    const next: LogTarget = { ...filters, ...Object.fromEntries(values) }
    if ((next.task_id ?? '').trim() !== (filters.task_id ?? '')) {
      delete next.run_id
      delete next.activity_id
      delete next.label
    }
    search(next)
  }}>
    <select name="project_id" aria-label="按项目筛选" defaultValue={filters.project_id}>
      <option value="">全部项目</option>
      {projects.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
    </select>
    <select name="source" aria-label="按调用来源筛选" defaultValue={filters.source}>
      <option value="">全部来源</option>
      {Object.entries(logSources).map(([id, text]) => <option key={id} value={id}>{text}</option>)}
    </select>
    <select name="status" aria-label="按调用状态筛选" defaultValue={filters.status}>
      <option value="">全部状态</option>
      {Object.entries(logStates).map(([id, text]) => <option key={id} value={id}>{text}</option>)}
    </select>
    <input maxLength={256} name="model" aria-label="按模型筛选" placeholder="模型名称" list="mlModels" defaultValue={filters.model} />
    <datalist id="mlModels">{models.map(name => <option key={name}>{name}</option>)}</datalist>
    <button type="button" aria-expanded={extra} onClick={() => setExtra(!extra)}>更多条件{advanced && !extra && ' · 已筛选'}</button>
    <button type="submit" className="primary">筛选</button>
    <button type="button" onClick={() => search({})}>重置</button>
    <div className="mlMore" hidden={!extra}>
      <select name="model_id" aria-label="按模型配置精确筛选" defaultValue={filters.model_id}>
        <option value="">全部模型配置</option>
        {space.models.map(m => <option key={m.id} value={m.id}>{modelLabel(m, space.models, true)}</option>)}
        {filters.model_id && !space.models.some(m => m.id === filters.model_id) &&
          <option value={filters.model_id}>历史配置 · {filters.model_id.slice(0, 8)}</option>}
      </select>
      <input maxLength={256} name="task_id" aria-label="任务或周期 ID" placeholder="任务或周期 ID" list="mlTasks" defaultValue={filters.task_id} />
      <datalist id="mlTasks">{[...space.tasks, ...space.designs].map(t =>
        <option key={t.id} value={t.id}>{t.title}</option>)}</datalist>
      <input maxLength={256} name="trace_id" aria-label="Trace ID" placeholder="Trace ID" defaultValue={filters.trace_id} />
      <input maxLength={256} name="role" aria-label="按角色筛选" placeholder="角色" list="mlRoles" defaultValue={filters.role} />
      <datalist id="mlRoles">{Object.entries(roles).map(([id, name]) => <option key={id} value={id}>{name}</option>)}</datalist>
      <input maxLength={256} name="error_code" aria-label="按异常代码筛选" placeholder="异常代码" defaultValue={filters.error_code} />
    </div>
    {filters.task_id && <div className="mlScope">
      <strong>{filters.label || '当前任务'}</strong>
      <small title={filters.task_id}>{filters.task_id.slice(0, 10)}</small>
      {filters.activity_id && <button type="button" onClick={() => search({ task_id: filters.task_id })}>查看整个任务</button>}
      <button type="button" onClick={() => search({})}>全部调用</button>
    </div>}
  </form>
}

function Badge({ row }: { row: LogRow }) {
  return <span className="mlBadge" data-state={row.status}>{logStates[row.status]}{row.http_status && ' · HTTP ' + row.http_status}</span>
}

function Stream({ detail }: { detail: LogDetail }) {
  const [page, select] = useState<number | undefined>(detail.status === 'running' ? undefined : 0)
  const size = 200
  const pages = Math.ceil(detail.frames.length / size)
  if (!pages) return <p className="muted">本次调用暂无流式记录。</p>
  const current = Math.min(page ?? pages - 1, pages - 1)
  const from = current * size
  return <>
    {pages > 1 && <div className="mlPager">
      <button type="button" disabled={!current} onClick={() => select(current - 1)}>上一组</button>
      <small>第 {current + 1} / {pages} 组</small>
      <button type="button" disabled={current === pages - 1} onClick={() => select(current + 1)}>下一组</button>
    </div>}
    <pre>{detail.frames.slice(from, from + size).map(({ ms, data }, i) =>
      '#' + (from + i + 1) + '  +' + ms + ' ms  ' + asText(data, false)).join('\n\n')}</pre>
  </>
}

export const ModelLogBody = memo(function ModelLogBody({ detail }: { detail: LogDetail }) {
  const [tab, setTab] = useState<'request' | 'response' | 'frames'>('response')
  if (!detail.detailed) return <p className="mlNote">本次仅记录摘要。需要查看请求、响应和流式内容时，请在「记录设置」中开启详细记录。已完成的调用无法补录。</p>
  const tabs = { response: '响应', request: '请求', frames: '流式输出 · ' + detail.frame_count }
  return <>
    {detail.truncated && <p className="mlError">详细内容超过限制或无法安全处理，以下只展示保留部分。</p>}
    <div className="mlTabs" role="group" aria-label="调用内容">
      {(['response', 'request', 'frames'] as const).map(key =>
        <button key={key} type="button" aria-pressed={tab === key} onClick={() => setTab(key)}>{tabs[key]}</button>)}
    </div>
    {tab === 'frames' ? <Stream detail={detail} />
      : detail[tab] == null ? <p className="muted">{detail.status === 'running' ? '调用中，正在等待内容…' : '未记录此内容。'}</p>
      : <pre>{asText(detail[tab])}</pre>}
  </>
})

function Inspector({ id, follow, revision, back, trace }: {
  id: string; follow: boolean; revision: string; back: () => void; trace: (id: string) => void
}) {
  const { data: row, error } = useLogs<LogDetail>('model-logs/' + encodeURIComponent(id), follow, revision)
  return <section className="mlInspect" aria-label="模型调用详情">
    <header><h3>调用详情</h3><button type="button" onClick={back}>返回列表</button></header>
    {error ? <p role="alert" className="mlError">{error}</p> : !row ? <p role="status">正在读取…</p> : <>
      <div className="mlLead"><strong>{row.model}</strong><Badge row={row} /></div>
      <small>{clock(row.started_at)} · {logSources[row.source]}{actor(row) && ' · ' + actor(row)}{row.stream && ' · 流式'}
        {row.finish_reason && ' · finish_reason=' + row.finish_reason}</small>
      {(row.error || row.error_code) && <p className="mlError"><strong>{row.error_code}</strong> {row.error}</p>}
      <div className="mlStats">
        <div>耗时<strong>{ms(row.elapsed_ms)}</strong></div>
        <div title="收到首个正文或工具调用增量的时间">首 Token<strong>{ms(row.first_token_ms)}</strong></div>
        <div>输入 Token<strong>{row.usage.prompt_tokens ?? '—'}</strong></div>
        <div>输出 Token<strong>{row.usage.completion_tokens ?? '—'}</strong></div>
        <div>总 Token<strong>{totalTokens(row.usage) ?? '—'}</strong></div>
      </div>
      <details>
        <summary>调用链路与模型信息</summary>
        <dl>{Object.entries({
          '调用 ID': row.id, 'Trace ID': row.trace_id, '请求 ID': row.request_id, '请求地址': row.endpoint,
          'TCP 建连': ms(row.connect_ms), '收到响应头': ms(row.headers_ms), '网络': '直接连接，不经过代理',
          '平均输出速率': row.status !== 'running' && row.elapsed_ms > 0 && row.usage.completion_tokens != null
            ? (row.usage.completion_tokens * 1000 / row.elapsed_ms).toFixed(1) + ' Token/秒（含等待时间）' : undefined,
          '返回模型': row.served_model, '模型 ID': row.model_id, '尝试序号': row.attempt, '角色': row.role,
          '项目 ID': row.project_id, '任务 ID': row.task_id, '轮次 ID': row.turn_id, '运行 ID': row.run_id, '节点 ID': row.activity_id,
        }).map(([key, value]) => value ? <div key={key}><dt>{key}</dt><dd>{value}</dd></div> : null)}</dl>
        {row.trace_id && <button type="button" onClick={() => trace(row.trace_id)}>查看同一链路的调用</button>}
      </details>
      <ModelLogBody detail={row} />
    </>}
  </section>
}

export function ModelLogs({ target, space, close }: { target: LogTarget; space: Workspace; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [filters, filter] = useState(target)
  const [reset, remount] = useState(0)
  const [history, paginate] = useState<number[]>([])
  const [revision, reload] = useState(0)
  const [selected, select] = useState('')
  const [follow, watch] = useState(true)
  const [preferences, edit] = useState<LogSettings>()
  const [notice, inform] = useState('')
  const path = logPath(filters, history.at(-1))
  const { data, error } = useLogs<LogPage>(path, follow && !preferences && !history.length, revision)
  // A business validation error may arrive after the HTTP response.
  const latest = data?.items.find(row => row.id === selected)
  const detailRevision = [revision, latest?.status, latest?.error_code].join('/')
  function search(next: LogTarget) {
    filter(next)
    select('')
    paginate([])
    remount(n => n + 1)
    inform('')
  }
  function go(next: number[]) {
    select('')
    paginate(next)
  }
  useLayoutEffect(() => {
    const el = dialog.current!
    el.showModal()
    return () => el.close()
  }, [])
  return createPortal(<dialog ref={dialog} className="modelLogs" aria-label="模型调用日志"
    onCancel={e => { e.preventDefault(); if (preferences) edit(undefined); else close() }}>
    <header>
      <h2>模型调用日志</h2>
      {data && <small>{data.settings.detailed ? '详细记录' : '仅摘要'} · 保留 {data.settings.retention_days} 天</small>}
      {!preferences && <>
        <label className="mlCheck"><input type="checkbox" checked={follow} onChange={e => watch(e.target.checked)} />自动刷新</label>
        <button type="button" onClick={() => reload(n => n + 1)}>刷新</button>
        <button type="button" disabled={!data} onClick={() => data && edit(data.settings)}>记录设置</button>
      </>}
      <button type="button" aria-label="关闭模型调用日志" onClick={close}><i aria-hidden="true">close</i></button>
    </header>
    {preferences ? <Preferences settings={preferences} cancel={() => edit(undefined)} done={msg => {
      search(filters)
      reload(n => n + 1)
      edit(undefined)
      inform(msg)
    }} /> : <>
      <ModelLogFilters key={reset} space={space} filters={filters} search={search} />
      {notice && <small className="mlNotice" role="status">{notice}</small>}
      <div className="mlLayout" data-selected={!!selected}>
        <section className="mlList" aria-label="调用记录">
          <div key={path} className="mlRows">
            {error ? <p role="alert" className="mlError">{error}</p> : !data ? <p role="status">正在读取…</p>
              : !data.items.length ? <p className="muted">{filters.activity_id
                ? '此节点暂无直接模型调用。可以查看整个任务，或选择具体执行节点。'
                : '未找到调用记录。请核对筛选条件和保留天数。'}</p>
              : data.items.map(row => <button type="button" key={row.id} aria-pressed={selected === row.id}
                onClick={() => select(row.id)}>
                <span><strong>{row.model || logSources[row.source]}</strong><Badge row={row} /></span>
                <small>{logSources[row.source]}{actor(row) && ' · ' + actor(row)}{row.error_code && ' · ' + row.error_code}</small>
                <small>{clock(row.started_at)} · {ms(row.elapsed_ms)} · {totalTokens(row.usage) ?? '—'} Token</small>
              </button>)}
          </div>
          <div className="mlPager">
            <button type="button" disabled={!history.length} onClick={() => go(history.slice(0, -1))}>上一页</button>
            <small>第 {history.length + 1} 页</small>
            <button type="button" disabled={data?.next == null} onClick={() => data?.next != null && go([...history, data.next])}>下一页</button>
          </div>
        </section>
        {selected ? <Inspector key={selected} id={selected} follow={follow} revision={detailRevision} back={() => select('')}
          trace={trace_id => search({ trace_id })} /> :
          <div className="mlWelcome">
            <i aria-hidden="true">history</i><h3>选择一条记录查看调用详情</h3>
            <p>可以核对模型耗时、Token 用量和异常原因。查看日志不会重新发送请求。</p>
            {data && !data.settings.detailed && <button type="button" onClick={() => edit(data.settings)}>设置详细记录</button>}
          </div>}
      </div>
    </>}
  </dialog>, document.body)
}
