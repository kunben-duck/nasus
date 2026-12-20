import { useEffect, useRef, useState } from 'react'
import { ChatPromptInput } from '../shared/ui/chat-composer/ChatPromptInput'
import { api, download, errorText, pending, statusLabels, type Design, type Workspace, type Status, type Scope } from './api'
import { Cases } from './Cases'
import { ModelSettings } from './ModelSettings'
import { FileImport, type DocumentSource } from './FileImport'
import { ScopeEditor } from './ScopeEditor'

const empty: Workspace = { projects: [], models: [], designs: [] }
const stage = { review: '分析需求', generate: '生成用例', outline: '设计测试点', batch: '分批生成用例' }
const jobLabels: Record<string, string> = { done: '已完成', received: '已收到回复', failed: '校验或调用失败' }
function titleOf(text: string) {
  const first = text.split('\n', 1)[0].trim().replace(/^#+\s+/, '')
  return first.length > 64 ? first.slice(0, 64) + '…' : first
}
const examples = ['支持修改文章', '购物车中可以修改商品数量', '订单列表按时间筛选']

export function App() {
  const [space, setSpace] = useState(empty)
  const [design, setDesign] = useState<Design>()
  const [project, setProject] = useState('我的项目')
  const [prompt, setPrompt] = useState('')
  const [settings, setSettings] = useState(false)
  const [busy, setBusy] = useState(false)
  const [editing, setEditing] = useState(false)
  const [scopeDirty, setScopeDirty] = useState(false)
  const [staged, setStaged] = useState(false)
  const [importing, setImporting] = useState(false)
  const [source, setSource] = useState<DocumentSource>()
  const [collapsed, setCollapsed] = useState(window.innerWidth < 800)
  const [error, setError] = useState('')
  const command = useRef<{ input: string; key: string } | null>(null)
  const active = space.models.find(m => m.active)
  const last = design?.jobs.at(-1)
  const waiting = design?.status === 'waiting'
  const model = waiting ? space.models.find(m => m.id === last?.model_id) : active
  const sending = pending(design?.status)
  const drafts = useRef(new Map<string, { prompt: string; source?: DocumentSource }>())

  const hasJobs = space.designs.some(d => pending(d.status))
  const requestId = useRef(0)
  const [notice, setNotice] = useState('')
  const selectedCount = design?.scope.filter(p => p.included).length ?? 0
  const partial = !!design?.points.length && !['ready', 'confirmed'].includes(design.status)

  useEffect(() => {
    if (!scopeDirty) return
    function preventLoss(e: BeforeUnloadEvent) { e.preventDefault() }
    window.addEventListener('beforeunload', preventLoss)
    return () => window.removeEventListener('beforeunload', preventLoss)
  }, [scopeDirty])

  async function refresh() {
    const request = ++requestId.current
    const id = location.hash.slice(1)
    const result = await api<Workspace>('workspace')
    const found = result.designs.find(d => d.id === id)
    const detail = found ? await api<Design>('designs/' + id) : undefined
    if (id !== location.hash.slice(1) || request !== requestId.current) return
    setSpace(result)
    setDesign(detail)
    const group = result.projects.find(p => p.id === detail?.project_id)
    if (group) setProject(group.name)
    setError('')
  }

  useEffect(() => {
    // Poll while any local job is live, including work in another conversation.
    let stopped = false
    let timer: number
    async function update() {
      try {
        await refresh()
      } catch (e) {
        if (!stopped) setError(errorText(e))
      }
      if (!stopped && hasJobs) timer = window.setTimeout(update, 1100)
    }
    void update()
    return () => { stopped = true; window.clearTimeout(timer) }
  }, [hasJobs])

  async function navigate(id = '', nextProject?: string) {
    if (id && design?.id === id) return
    if ((editing || scopeDirty) && !window.confirm('尚有未保存的修改，确定放弃本次编辑吗？')) return
    setEditing(false)
    setScopeDirty(false)
    setNotice('')
    drafts.current.set(design?.id ?? 'new:' + project, { prompt, source })
    history.replaceState(null, '', location.pathname + (id ? '#' + id : ''))
    const previous = drafts.current.get(id || 'new:' + (nextProject ?? project))
    setPrompt(previous?.prompt ?? '')
    setSource(previous?.source)
    if (nextProject) setProject(nextProject)
    if (window.innerWidth < 800) setCollapsed(true)
    try { await refresh() } catch (e) { setError(errorText(e)) }
  }

  async function run(action: 'send' | 'save' | 'retry' | 'cancel' | 'start' | 'save_scope' | 'confirm_scope' | 'revise_scope' = 'send', points?: Scope[]) {
    if (busy || ((!design || waiting) && !prompt.trim())) return
    if (!['save', 'save_scope', 'revise_scope', 'cancel'].includes(action) && !model) { setSettings(true); return }
    if (action === 'retry' && !window.confirm('这会向当前模型重新发送本步请求，可能产生新的费用。继续吗？')) return
    setBusy(true)
    setNotice('')
    setError('')
    const target = design ? 'designs/' + design.id + '/actions' : 'designs'
    const body = design ? {
      revision: design.revision, action: action === 'send' ? 'answer' : action,
      answer: waiting ? prompt : undefined, model_id: model?.id, scope: points ? { points } : undefined,
    } : { project, requirement: prompt, model_id: action === 'save' ? undefined : model?.id,
      mode: staged ? 'staged' : 'auto', source_id: source?.id }
    const input = JSON.stringify([target, body])
    if (command.current?.input !== input) command.current = { input, key: crypto.randomUUID() }
    try {
      const result = await api<{ id: string }>(target, body, command.current.key)
      history.replaceState(null, '', '#' + result.id)
      setPrompt('')
      setSource(undefined)
      setScopeDirty(false)
      if (action === 'save_scope') setNotice('范围草稿已保存，稍后可以继续。')
      drafts.current.delete(design?.id ?? 'new:' + project)
      await refresh()
      command.current = null
    } catch (e) {
      setError(errorText(e))
    } finally { setBusy(false) }
  }

  async function exportFile(format: string) {
    if (!design) return
    try { await download(design, format) } catch (e) { setError(errorText(e)) }
  }

  const historyInputs = design ? [design.requirement, ...design.dialogue.map(d => d.answer ?? '')] :
    space.designs.filter(d => space.projects.find(p => p.id === d.project_id)?.name === project).map(d => d.title).reverse()
  const composer = <div className="composer">
    {!design && source && <button className="fileChip" onClick={() => setSource(undefined)} title="移除来源，保留文字">
      <i>description</i>{source.name}<i>close</i></button>}
    <ChatPromptInput key={design?.id ?? 'new'} testId="personal-prompt" prompt={prompt} setPrompt={setPrompt}
      busy={busy} disabled={busy} promptHistory={historyInputs}
      placeholder={waiting ? '补充你的业务规则和预期…' : '描述一条需求，让 Nasus 帮你设计测试用例…'}
      runPrompt={() => void run()} />
    <footer>
      <button className="provider" title={model?.url} onClick={() => setSettings(true)}>
        <i>tune</i>{model?.name ?? '配置外部模型'}</button>
      {!design && <>
        <button disabled={busy} onClick={() => setImporting(true)}><i>upload_file</i>导入</button>
        <select aria-label="生成方式" value={staged ? 'staged' : 'auto'} disabled={busy}
          onChange={e => setStaged(e.target.value === 'staged')}>
          <option value="auto">一键生成</option><option value="staged">分阶段确认</option>
        </select>
        <button disabled={!prompt.trim() || busy} onClick={() => void run('save')}>保存草稿</button>
      </>}
      <button className="primary" disabled={!prompt.trim() || busy || !project.trim()} onClick={() => void run()}>
        {waiting ? '提交回答' : staged ? '设计测试点' : '生成用例'}<i>arrow_upward</i></button>
    </footer>
  </div>

  return <div className={'layout' + (collapsed ? ' compact' : '')}>
    {!collapsed && <aside>
      <div className="brand"><img src="/nasus.png" alt="" />Nasus Studio</div>
      <button className="new" disabled={busy} onClick={() => void navigate()}><i>add</i>新需求</button>
      <nav aria-label="项目历史">
        {space.projects.map(p => <section key={p.id}>
          <button className="project" disabled={busy} onClick={() => void navigate('', p.name)} title="在此项目中新建需求">
            <i>folder</i><span>{p.name}</span><i>add</i>
          </button>
          {space.designs.filter(d => d.project_id === p.id).map(d => <button key={d.id} disabled={busy}
            className="history" aria-pressed={design?.id === d.id} onClick={() => void navigate(d.id)} title={d.title}>
            <span>{titleOf(d.title)}</span><small>{statusLabels[d.status]}</small></button>)}
        </section>)}
        {!space.projects.length && <p className="muted">保存需求后，可以在这里按项目找回。</p>}
      </nav>
      <button onClick={() => setSettings(true)}><i>settings</i>模型设置</button>
    </aside>}
    <main>
      <header className="top">
        <button className="icon" aria-label={collapsed ? '展开侧栏' : '收起侧栏'} onClick={() => setCollapsed(!collapsed)}>
          <i>{collapsed ? 'menu' : 'menu_open'}</i></button>
        {design ? <strong>{project}</strong> : <label className="projectPicker">
          <i>folder</i><input list="projects" maxLength={80} aria-label="项目名称" title="输入新名称或选择已有项目"
            placeholder="输入项目名称" value={project} onChange={e => setProject(e.target.value)} />
          <datalist id="projects">{space.projects.map(p => <option key={p.id}>{p.name}</option>)}</datalist>
        </label>}
        <span className="local"><i>desktop_mac</i>个人版</span>
      </header>
      {error && <p className="error" role="alert">{error}</p>}
      {!design ? <section className="start">
        <h1>从需求生成测试用例<i>auto_awesome</i></h1>
        {composer}
        <div className="examples">{examples.map(x => <button key={x} onClick={() => { setSource(undefined); setPrompt(x) }}>{x}</button>)}</div>
      </section> : <section key={design.id} className="detail">
        <header><h1>{titleOf(design.requirement)}</h1><span>{statusLabels[design.status]}</span></header>
        <div className="exchange">
          <small title={design.source?.digest}>{design.source?.filename} {design.mode === 'staged' ? '分阶段确认' :
            design.mode === 'imported' ? '本机导入' : '一键生成'}</small>
          {(!!design.scope.length || !!design.points.length) && <select aria-label="导出" value="" disabled={editing || scopeDirty}
            onChange={e => void exportFile(e.target.value)}>
            <option disabled value="">导出</option>
            {design.mode !== 'imported' && <option value="points.xlsx">测试点 · Excel</option>}
            {design.mode !== 'imported' && <option value="points.md">测试点 · Markdown</option>}
            {!!design.points.length && <option value="cases.xlsx">{partial ? '已有' : ''}用例 · Excel</option>}
            {!!design.points.length && <option value="cases.csv">{partial ? '已有' : ''}用例 · CSV</option>}
          </select>}
        </div>
        {titleOf(design.requirement) !== design.requirement && <details className="requirementText">
          <summary>{design.mode === 'imported' ? '导入记录' : '需求原文'}</summary>
          <p>{design.requirement}</p>
        </details>}
        {notice && <p className="good" role="status">{notice}</p>}
        {design.status === 'scope' && <ScopeEditor key={design.revision} design={design} busy={busy}
          model={active?.name} submit={run} dirty={scopeDirty} setDirty={setScopeDirty} />}
        {!!selectedCount && design.status !== 'scope' && <p className="muted">
          已生成 {design.points.length}/{selectedCount} 个测试点的用例{partial ? ' · 部分结果，完成后可编辑' : ''}
        </p>}
        {design.dialogue.map((d, i) => <div key={i} className="dialogue">
          <h3><i aria-hidden="true">auto_awesome</i>{d.answer ? '需求澄清' : '请补充以下信息'}</h3>
          <ol>{d.questions.map((q, n) => <li key={n}>{q}</li>)}</ol>
          {d.answer && <p>{d.answer}</p>}
        </div>)}
        {waiting && composer}
        {sending && last && <div className="progress" role="status">
          <i>progress_activity</i>{design.status === 'unlocking' ? '正在读取系统凭据，请查看授权弹窗' : stage[last.phase]} · {last.model}
          <button disabled={busy} onClick={() => void run('cancel')}>停止</button></div>}
        {design.status === 'draft' && <button disabled={busy} className="primary" onClick={() => void run('start')}>
          {active ? (design.mode === 'staged' ? '设计测试点 · ' : '生成用例 · ') + active.name : '配置外部模型'}</button>}
        {['failed', 'unknown', 'cancelled', 'paused'].includes(design.status) && <div className="error">
          <p>{last?.error || '已停止。已发出的请求仍可能计费。'}</p>
          {design.status !== 'unknown' && last?.phase === 'batch' && !design.points.length &&
            <button disabled={busy} onClick={() => void run('revise_scope')}>重新核对测试范围</button>}
          <button disabled={busy} onClick={() => void run('retry')}>继续当前步骤 · {active?.name}</button>
        </div>}
        {!!design.criteria.length && <details open={!design.points.length}>
          <summary>AI 整理的需求条件 · {design.criteria.length} 条</summary>
          <ol>{design.criteria.map((c, i) => <li key={i}>{c}</li>)}</ol>
        </details>}
        {!!design.points.length && <Cases design={design} refresh={refresh} editing={editing} setEditing={setEditing} />}
        {last && <details>
          <summary>模型任务记录 · {design.jobs.length} 条 · 已记录 {
            design.jobs.reduce((sum, job) => sum + (job.usage.total_tokens ?? 0), 0)} tokens</summary>
          {design.jobs.map(job => <p key={job.id} title={job.id}>{stage[job.phase]}
            {!!job.point_numbers.length && '（测试点 ' + job.point_numbers.join('、') + '）'} · {
              job.served_model || job.model} · {jobLabels[job.state] ?? statusLabels[job.state as Status] ?? job.state}
            {job.usage.total_tokens ? ' · ' + job.usage.total_tokens + ' tokens' : ''}
            {job.error && <small> · {job.error}</small>}</p>)}
        </details>}
      </section>}
    </main>
    {settings && <ModelSettings models={space.models} refresh={refresh} close={() => setSettings(false)} />}
    {importing && <FileImport project={project} close={() => setImporting(false)}
      onText={file => {
        if (prompt.trim() && !window.confirm('用导入正文替换当前输入？')) return
        setSource(file)
        setPrompt(file.text)
        setImporting(false)
      }}
      onCases={id => { setImporting(false); void navigate(id) }} />}
  </div>
}
