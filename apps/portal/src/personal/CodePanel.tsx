import { useEffect, useRef, useState } from 'react'
import { api, errorText } from './api'
import { codeURL, localTime, modes, states, type Mode, type Options, type PanelProps, type Profile, type Proposal, type Report, type Root } from './code'
import { ImpactReport } from './ImpactReport'
import './code.css'

function Directory({ project, done, cancel }: { project: string; done: (id: string) => Promise<void>; cancel: () => void }) {
  const [path, setPath] = useState('')
  const [exclusions, setExclusions] = useState('')
  const [preview, setPreview] = useState<Proposal>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function submit(operation: 'choose' | 'preview' | 'bind') {
    setError('')
    setBusy(true)
    try {
      if (operation === 'choose') {
        const selected = await api<{ path: string }>('code/choose', {})
        if (selected.path) { setPath(selected.path); setPreview(undefined) }
      } else if (operation === 'preview') {
        setPreview(await api<Proposal>('code/preview', { path: path.trim(), exclusions }))
      } else if (preview) {
        const response = await api<{ id: string }>('code/bind', { project, token: preview.token }, preview.token)
        await done(response.id)
      }
    } catch (e) { setError(errorText(e)) } finally { setBusy(false) }
  }
  return <fieldset className="directory" disabled={busy}>
    <header><h2>接入本地目录</h2><button onClick={cancel} aria-label="取消接入"><i>close</i></button></header>
    <p className="muted">只读扫描，不运行项目代码。目录和历史快照保存在本机，自动更新不调用模型。</p>
    <div className="gap"><input aria-label="本地代码目录" placeholder="粘贴项目根目录的绝对路径" value={path}
      onChange={e => { setPath(e.target.value); setPreview(undefined) }} />
      <button onClick={() => void submit('choose')}><i>folder_open</i>选择目录</button></div>
    <label>额外排除项 · 每行一条，可留空
      <textarea rows={2} placeholder="例如：generated/**" value={exclusions}
        onChange={e => { setExclusions(e.target.value); setPreview(undefined) }} />
    </label>
    {preview && <>
      <p>将纳入 {preview.count} 个文件 · {Object.entries(preview.skipped).map(([k,n]) => k + ' ' + n).join(' · ')}</p>
      <details><summary>查看纳入样例（最多 40 个）</summary>{preview.sample.map(p => <p key={p}>{p}</p>)}</details>
    </>}
    <footer><small>{busy ? '处理中…' : '项目：' + project}</small>
      <button className="primary" disabled={!path.trim()} onClick={() => void submit(preview ? 'bind' : 'preview')}>
        {preview ? '确认接入并自动更新' : '预览范围'}</button></footer>
    {error && <p role="alert" className="error">{error}</p>}
  </fieldset>
}

type CompareProps = { profile: Profile; root: Root } & (
  { open: (id: string) => void; choose?: never } | { open?: never; choose: (options: Options) => void }
)
export function Compare({ profile, root, open, choose }: CompareProps) {
  const [mode, setMode] = useState<Mode>(profile.refs.length ? 'workspace' : 'snapshot')
  const [strategy, setStrategy] = useState('merge-base')
  const [base, setBase] = useState('')
  const [target, setTarget] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const key = useRef({ args: '', id: '' })
  const invalidSha = mode === 'commit' && [base, target].some(v => v && !/^(?:[a-f\d]{40}|[a-f\d]{64})$/i.test(v))
  const choices = mode === 'snapshot' ? profile.snapshots.map(s => ({ id: s.id, text: localTime(s.created) + ' · ' + s.id.slice(0, 7) }))
    : profile.refs.map(s => ({ id: s.ref, text: s.ref.replace(/^refs\/(heads|remotes)\//, '') + ' · ' + s.sha.slice(0,7) }))
  async function compare() {
    const body = { root_id: root.id, mode, strategy: mode === 'branch' ? strategy : 'direct', base, target }
    if (choose) { choose(body); return }
    const args = JSON.stringify(body)
    if (key.current.args !== args) key.current = { args, id: crypto.randomUUID() }
    setBusy(true)
    setError('')
    try {
      const response = await api<{ id: string }>('comparisons', body, key.current.id)
      key.current.args = ''
      open(response.id)
    } catch (e) { setError(errorText(e)) } finally { setBusy(false) }
  }
  function end(value: string, change: (v: string) => void, label: string) {
    return mode === 'commit' ? <input aria-label={label} value={value} placeholder={label + '完整 SHA'} onChange={e => change(e.target.value.trim())} />
      : <select aria-label={label} value={value} onChange={e => change(e.target.value)}>
        <option value="">{label}</option>
        {choices.map(c => <option key={c.id} value={c.id}>{c.text}</option>)}</select>
  }
  return <fieldset className="compare" disabled={busy}>
    <header><h2>变更分析</h2><select aria-label="比较方式" value={mode} onChange={e => {
      setMode(e.target.value as Mode); setBase(''); setTarget(''); setError('')
    }}>{Object.entries(modes).map(([k,v]) => <option key={k} value={k} disabled={!profile.refs.length && k !== 'snapshot'}>{v}</option>)}</select></header>
    {mode === 'workspace' ? <p className="muted">对比 HEAD、暂存区和工作目录，包含未跟踪的源码文件。</p> :
      <div className="endpoints">{end(base, setBase, '起点')} <i>arrow_forward</i> {end(target, setTarget, '终点')}</div>}
    {mode === 'branch' && <select aria-label="比较策略" value={strategy} onChange={e => setStrategy(e.target.value)}>
      <option value="merge-base">从共同祖先比较</option><option value="direct">直接比较两端</option>
    </select>}
    {mode === 'snapshot' && choices.length < 2 && <p>已建立首份基线。文件发生变化后可比较两份快照。</p>}
    {invalidSha && <p className="error" role="alert">提交 SHA 必须是完整的 40 或 64 位十六进制字符串。</p>}
    <footer><small>{choose ? '仅选择范围，发送任务时再分析。' : '仅读取当前项目的本地内容'}</small>
      <button className="primary" disabled={!!root.error || invalidSha || (mode !== 'workspace' && (!base || !target))}
        onClick={() => void compare()}>{choose ? '使用此范围' : '分析变更'}</button></footer>
    {error && <p className="error">{error}</p>}
  </fieldset>
}

export function CodePanel({ project, refresh, onReport, attach }: PanelProps) {
  const [, , initialRoot, initialReport] = location.hash.split('/')
  const [roots, setRoots] = useState<Root[]>([])
  const [id, setId] = useState(initialRoot || '')
  const [reportId, setReportId] = useState(initialReport || '')
  const [profile, setProfile] = useState<Profile>()
  const [report, setReport] = useState<Report>()
  const [adding, setAdding] = useState(false)
  const [error, setError] = useState('')
  const [q, setQ] = useState('')
  const [file, setFile] = useState('')
  const [caseId, setCaseId] = useState('')
  const [tick, setTick] = useState(0)
  const root = roots.find(x => x.id === id)
  const rootName = root?.path.split(/[\\/]/).filter(Boolean).at(-1) || '代码目录'
  const current = profile?.snapshots[0]
  const chosen = profile?.items.find(x => x.path === file)
  const item = profile?.cases.find(x => x.id === caseId)
  const reload = async () => setTick(v => v + 1)
  function select(rid: string, report = '') {
    if (rid !== id) { setProfile(undefined); setFile(''); setCaseId(''); setQ('') }
    history.replaceState(null, '', codeURL(project, rid, report))
    setId(rid); setReportId(report); setReport(undefined); setError(''); void reload()
  }
  useEffect(() => {
    let disposed = false
    let timer: number
    let last = ''
    async function load() {
      let wait = 3500
      try {
        const all = await api<Root[]>('code?project=' + encodeURIComponent(project))
        if (disposed) return
        setRoots(all)
        if (!id && all.length) { setId(all[0].id); return }
        const source = all.find(x => x.id === id)
        if (source?.busy || (source?.active && !source.current_id)) wait = 700
        if (source?.active && source.current_id && source.current_id !== last) {
          const data = await api<Profile>('code/' + id + '?q=' + encodeURIComponent(q))
          if (disposed) return
          last = source.current_id
          setProfile(data)
        }
        if (reportId && source) {
          const value = await api<Report>('comparisons/' + reportId)
          if (disposed) return
          if (value.root_id !== id) throw new Error('报告不属于当前目录')
          if (['queued', 'running'].includes(value.state) || ['queued', 'unlocking', 'sending'].includes(value.advice[0]?.state)) wait = 800
          setReport(value)
        }
      } catch (e) { if (!disposed) setError(errorText(e)) }
      if (!disposed) timer = window.setTimeout(load, wait)
    }
    timer = window.setTimeout(load, q ? 220 : 0)
    return () => { disposed = true; window.clearTimeout(timer) }
  }, [id, q, project, reportId, tick])

  async function update(action: string, body: object = {}) {
    setError('')
    try {
      await api('code/' + id + '/' + action, body)
      if (action === 'revoke') {
        setProfile(undefined)
        setRoots(list => list.map(r => r.id === id ? { ...r, active: 0 } : r))
      }
      await reload()
    } catch (e) { setError(errorText(e)) }
  }

  return <section className="detail codePanel">
    <header><h1>代码与回归</h1><button className="primary" onClick={() => setAdding(true)}><i>add</i>接入目录</button></header>
    {adding && <Directory project={project} cancel={() => setAdding(false)} done={async rid => {
      setAdding(false); select(rid); await refresh()
    }} />}
    {error && <p role="alert" className="error">{error}</p>}
    {!roots.length && !adding && <p className="muted">选择代码目录建立本地画像。没有 Git 仓库时也可以比较目录快照。</p>}
    {!!roots.length && <select className="roots" value={id} aria-label="代码目录" onChange={e => select(e.target.value)}>
      {roots.map(r => <option key={r.id} value={r.id}>{r.active ? '' : '已撤销 · '}{r.path}</option>)}</select>}
    {!!root?.active && <section className="portrait">
      <header><h2>系统画像</h2><span>{root.busy || (!current && !root.error) ? '扫描中' : root.error ? '更新失败' : '自动更新中'}</span>
        {root.current_id && current?.id === root.current_id && !root.error && !root.busy &&
          <button onClick={() => attach({ kind: 'code', id: root.id, root_id: root.id, title: rootName })}>
            <i aria-hidden="true">attach_file</i>引用代码到对话</button>}
        <button onClick={() => void update('refresh')}>重新扫描</button>
        <button onClick={() => { if (confirm('停止监听和发送此目录的代码。已保存的快照与报告仍保留在本机。')) void update('revoke') }}>撤销授权</button></header>
      {root.error && <p className="error">{root.error}</p>}
      {current && profile && <>
        <div className="facts">{['文件','符号','静态依赖','路由'].map((name, i) => <div key={name}>
          <strong>{[current.files, current.symbols, current.edges, current.routes][i]}</strong><small>{name}</small></div>)}</div>
        <small>快照 {profile.snapshots.length} · {localTime(current.created)} · 新增 {current.added} / 修改 {current.modified} / 移除 {current.removed} · 解析 {current.parsed} 份 · {current.ms} ms</small>
        <details><summary>浏览源码证据与关联用例</summary>
          <input placeholder="搜索路径、符号、路由" aria-label="搜索源码" value={q} maxLength={200} onChange={e => setQ(e.target.value)} />
          <select aria-label="源码文件" value={file} onChange={e => setFile(e.target.value)}>
            <option value="">选择文件 · {profile.total} 个匹配，最多展示 100 个</option>
            {profile.items.map(x => <option key={x.path}>{x.path}</option>)}
          </select>
          {chosen && <><p>{chosen.status}</p>
            <small>{chosen.symbols.map(([n,line]) => n + ':' + line).join(' · ')}</small>
            {chosen.routes.map(([v,n]) => <p key={n + v}>{v} · 第 {n} 行</p>)}
            {profile.edges.filter(e => e.from === file || e.to === file).map((e,i) =>
              <p key={i}>{e.from}:{e.line} → {e.to} · {e.kind}</p>)}
            <div className="gap">
              <select aria-label="关联用例" value={caseId} onChange={e => setCaseId(e.target.value)}>
                <option value="">选择当前项目的用例</option>
                {profile.cases.map(c => <option key={c.id} value={c.id}>{c.number} · {c.title} · v{c.revision}</option>)}
              </select>
              <button disabled={!item} onClick={() => void update('link', { path: file, case_id: item?.id, revision: item?.revision })}>关联当前版本</button></div>
          </>}
          {profile.links.map(l => <div className="gap" key={l.path + l.case_id}>
            <span>{l.path} · {profile.cases.find(c => c.id === l.case_id)?.title} v{l.revision}</span>
            <button onClick={() => void update('link', { path: l.path, case_id: l.case_id, revision: l.revision, remove: true })}>取消关联</button></div>)}
        </details>
        <details><summary>未解析项和排除范围 · {current.unresolved} 条未解析引用</summary>
          <small>{Object.entries(current.skipped).map(([k,n]) => k + ' ' + n).join(' · ')} {root.exclusions}</small>
          {profile.unknown.map(([p,n,v],i) => <p key={i}>{p}:{n} · {v}</p>)}
        </details>
      </>}
    </section>}
    {!!root?.active && profile && <Compare key={id} profile={profile} root={root} open={r => select(id, r)} />}
    {!!root?.reports.length && <select className="roots" value={reportId} aria-label="历史报告" onChange={e => select(id, e.target.value)}>
      <option value="">历史报告 · {root.reports.length}</option>
      {root.reports.map(r => <option key={r.id} value={r.id}>{localTime(r.created)} · {modes[r.args.mode]} · {states[r.state]}</option>)}
    </select>}
    {report?.state === 'done' && report.active && !!root?.active && <footer>
      <button onClick={() => attach({ kind: 'report', id: report.id, root_id: report.root_id,
        title: rootName + ' · ' + modes[report.args.mode] + ' · ' + report.id.slice(0, 8) })}>
        <i aria-hidden="true">attach_file</i>引用报告到对话</button>
      <button onClick={() => onReport({ root_id: report.root_id, report_id: report.id })}>
        <i aria-hidden="true">auto_awesome</i>用此报告新建 Agent 任务</button>
    </footer>}
    {report && <ImpactReport key={report.id} report={report}
      draft={text => onReport({ root_id: report.root_id, report_id: report.id }, text)} refresh={reload} />}
  </section>
}
