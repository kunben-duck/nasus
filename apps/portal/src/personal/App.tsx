import { useEffect, useEffectEvent, useRef, useState } from 'react'
import { ChatPromptInput } from '../shared/ui/chat-composer/ChatPromptInput'
import { api, download, errorText, pending, statusLabels, type Design, type Workspace, type Status, type Scope } from './api'
import { Cases } from './Cases'
import { ModelSettings } from './ModelSettings'
import { FileImport, type DocumentSource } from './FileImport'
import { ScopeEditor } from './ScopeEditor'
import { CodePanel } from './CodePanel'
import { codeURL } from './code'
import { TaskPanel } from './TaskPanel'
import {
  defaultTaskOptions, taskLabels, taskPending, type Comparison, type ModelRoles, type TaskCommand, type TaskDetail, type TaskOptions,
} from './tasks'
import './tasks.css'

const empty: Workspace = { projects: [], models: [], designs: [], tasks: [], generator_id: null }
function taskRoute(path: string) {
  return path === 'task' || path.startsWith('task/') ? path : ''
}
function draftKey(path: string, project: string) {
  if (path === 'task') return 'task:' + project
  return path || 'new:' + project
}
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
  const [taskPath, setTaskPath] = useState(() => taskRoute(location.hash.slice(1)))
  const [task, setTask] = useState<TaskDetail>()
  const [taskOptions, setTaskOptions] = useState(defaultTaskOptions)
  const [roleConfig, setRoleConfig] = useState<ModelRoles>()
  const [roleError, setRoleError] = useState('')
  const [roleRequest, setRoleRequest] = useState(0)
  const [loadError, setLoadError] = useState('')
  const [opening, setOpening] = useState(!!location.hash)
  const [project, setProject] = useState('我的项目')
  const [codeProject, setCodeProject] = useState('')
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
  const taskCommands = useRef(new Map<string, { input: string; key: string }>())
  const active = space.models.find(m => m.active)
  const generator = space.models.find(m => m.id === space.generator_id) ?? active
  const last = design?.jobs.at(-1)
  const waiting = design?.status === 'waiting'
  const model = waiting ? space.models.find(m => m.id === last?.model_id) : generator
  const sending = pending(design?.status)
  const drafts = useRef(new Map<string, { prompt: string; source?: DocumentSource; options?: TaskOptions }>())

  const enabled = space.agent_enabled !== false
  const hasJobs = space.designs.some(d => pending(d.status)) || (enabled && (
    space.tasks.some(t => taskPending(t.status)) || taskPending(task?.status)))
  const needsRoles = taskPath === 'task' || settings
  const taskProjectId = task?.project_id ?? space.projects.find(p => p.name === project.trim())?.id
  const currentDraft = draftKey(taskPath || design?.id || '', project)
  const requestId = useRef(0)
  const firstVisit = useRef(!location.hash)
  const [notice, setNotice] = useState('')
  const selectedCount = design?.scope.filter(p => p.included).length ?? 0
  const partial = !!design?.points.length && !['ready', 'confirmed'].includes(design.status)

  useEffect(() => {
    if (!needsRoles) return
    let disposed = false
    api<ModelRoles>('model-roles').then(value => {
      if (!disposed) { setRoleConfig(value); setRoleError('') }
    }).catch(e => {
      if (!disposed) { setRoleError(errorText(e)); setRoleConfig(undefined) }
    })
    return () => { disposed = true }
  }, [needsRoles, roleRequest])

  useEffect(() => {
    if (!scopeDirty) return
    function preventLoss(e: BeforeUnloadEvent) { e.preventDefault() }
    window.addEventListener('beforeunload', preventLoss)
    return () => window.removeEventListener('beforeunload', preventLoss)
  }, [scopeDirty])

  async function refresh() {
    const request = ++requestId.current
    const id = location.hash.slice(1)
    const current = () => id === location.hash.slice(1) && request === requestId.current
    try {
      const result = await api<Workspace>('workspace')
      if (!current()) return
      result.tasks ??= []
      setSpace(result)
      const openAgent = firstVisit.current && !id && result.agent_ready && result.agent_enabled
      firstVisit.current = false
      if (openAgent) {
        history.replaceState(null, '', '#task')
        setTaskPath('task')
        setOpening(false)
        return
      }
      const [designId] = id.split('/case/')
      const found = result.designs.find(d => d.id === designId)
      const detail = found ? await api<Design>('designs/' + found.id) : undefined
      const summary = result.tasks.find(t => 'task/' + t.id === id)
      if (id.startsWith('task/') && !summary) throw new Error('未找到此任务，请刷新或从项目历史选择其他任务。')
      const conversation = summary ? await api<TaskDetail>('tasks/' + summary.id) : undefined
      if (!current()) return
      setDesign(detail)
      setTask(conversation)
      const code = id.startsWith('code/') ? decodeURIComponent(id.split('/')[1]) : ''
      setCodeProject(code)
      if (code) setProject(code)
      const group = result.projects.find(p => p.id === (conversation ?? detail)?.project_id)
      if (group) setProject(group.name)
      setLoadError('')
    } catch (e) {
      if (current()) throw e
    } finally {
      if (current()) setOpening(false)
    }
  }

  async function reload() {
    try { await refresh() } catch (e) { setLoadError(errorText(e)) }
  }

  const poll = useEffectEvent(reload)
  useEffect(() => { void poll() }, [])

  useEffect(() => {
    // Navigation and commands already read back the selected conversation.
    if (!hasJobs || busy || opening) return
    let stopped = false
    let timer = window.setTimeout(update, 1100)
    async function update() {
      await poll()
      if (!stopped) timer = window.setTimeout(update, 1100)
    }
    return () => { stopped = true; window.clearTimeout(timer) }
  }, [hasJobs, busy, opening])

  async function navigate(id = '', nextProject?: string, prefill?: string, comparison?: Comparison) {
    if (busy || (id && (design?.id === id || taskPath === id) && !loadError && !opening)) {
      if (window.innerWidth < 800) setCollapsed(true)
      return
    }
    if ((editing || scopeDirty) && !window.confirm('尚有未保存的修改，确定放弃本次编辑吗？')) return
    setEditing(false)
    setScopeDirty(false)
    setNotice('')
    setError('')
    setLoadError('')
    if (!codeProject && !opening) drafts.current.set(currentDraft, {
      prompt, source, options: taskPath ? taskOptions : undefined,
    })
    history.replaceState(null, '', location.pathname + (id ? '#' + id : ''))
    setTaskPath(taskRoute(id))
    setTask(undefined)
    setDesign(undefined)
    setCodeProject('')
    setOpening(true)
    const previous = drafts.current.get(draftKey(id, nextProject ?? project))
    const restore = id === 'task' && !!previous?.prompt
    const options = previous?.options ?? defaultTaskOptions
    setPrompt(restore ? previous.prompt : prefill ?? previous?.prompt ?? '')
    setTaskOptions(comparison ? { ...options, comparison } : options)
    setSource(restore || !prefill ? previous?.source : id === 'task' ? source : undefined)
    if (nextProject) setProject(nextProject)
    if (window.innerWidth < 800) setCollapsed(true)
    await reload()
  }

  const followTaskLink = useEffectEvent((event: HashChangeEvent) => {
    const path = location.hash.slice(1)
    if (event.newURL !== location.href || (!taskPath && !taskRoute(path))) return
    // Restore the old address first in case the current edit prevents navigation.
    history.replaceState(null, '', event.oldURL)
    void navigate(path)
  })
  useEffect(() => {
    window.addEventListener('hashchange', followTaskLink)
    return () => window.removeEventListener('hashchange', followTaskLink)
  }, [])

  function showCode(name: string) {
    if (name.trim()) void navigate(codeURL(name.trim()).slice(1), name.trim())
  }

  async function runTask(commandBody: TaskCommand) {
    if (busy || opening || loadError || location.hash.slice(1) !== taskPath) return false
    const creating = 'mode' in commandBody
    if (creating ? !project.trim() || taskPath !== 'task' : !task || taskPath !== 'task/' + task.id) return false
    if (creating && !space.models.length) { setSettings(true); return false }
    const isMessage = 'message' in commandBody
    const isDecision = 'target' in commandBody
    if ((isMessage || isDecision) && taskPending(task?.status)) return false
    if (isMessage && !commandBody.message.trim()) return false
    if (!isMessage && commandBody.action === 'retry' &&
      !window.confirm('重试会再次调用外部模型。上次请求可能已经计费，继续可能产生额外费用。确定重试吗？')) return false
    const operation = isMessage ? 'messages' : isDecision ? 'decisions' : 'actions'
    const target = creating ? 'tasks' : 'tasks/' + task?.id + '/' + operation
    const body = creating ? { project: project.trim(), ...commandBody } : { ...commandBody, revision: task?.revision }
    const input = JSON.stringify([target, body])
    const previous = taskCommands.current.get(currentDraft)
    const key = previous?.input === input ? previous.key : crypto.randomUUID()
    taskCommands.current.set(currentDraft, { input, key })
    setBusy(true)
    setError('')
    try {
      const result = await api<{ id: string; turn_id?: string }>(target, body, key)
      taskCommands.current.delete(currentDraft)
      if (isMessage) {
        drafts.current.delete(currentDraft)
        setPrompt('')
        setSource(undefined)
        setTaskOptions(defaultTaskOptions)
      }
      if (creating) {
        const path = 'task/' + result.id
        history.replaceState(null, '', '#' + path)
        setTaskPath(path)
        setOpening(true)
      }
      return true
    } catch (e) {
      setError(errorText(e) + (e instanceof TypeError ? '提交可能已经送达，请核对项目历史。不会自动重发。' : ''))
      return false
    } finally {
      // Even a lost response may have committed. Reconcile with reads, never replay a command.
      await reload()
      setBusy(false)
    }
  }

  async function run(action: 'send' | 'save' | 'retry' | 'cancel' | 'start' | 'save_scope' | 'confirm_scope' | 'revise_scope' = 'send', points?: Scope[]) {
    if (busy || taskPath || ((!design || waiting) && !prompt.trim())) return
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

  const configProps = { models: space.models, config: roleConfig, roleError, reloadRoles: () => setRoleRequest(n => n + 1) }
  return <div className={'layout' + (collapsed ? ' compact' : '')}>
    {!collapsed && <aside>
      <div className="brand"><img src="/nasus.png" alt="" />Nasus Studio</div>
      <div className="newItems">
        <button className="new" disabled={busy} onClick={() => void navigate()}><i>add</i>新需求</button>
        <button className="new" disabled={busy || !enabled} aria-pressed={taskPath === 'task'}
          onClick={() => void navigate('task')}><i aria-hidden="true">auto_awesome</i>新建 Agent 任务</button>
      </div>
      <nav aria-label="项目历史">
        {space.projects.map(p => <section key={p.id}>
          <button className="project" disabled={busy} onClick={() => void navigate('', p.name)} title="在此项目中新建需求">
            <i>folder</i><span>{p.name}</span><i>add</i>
          </button>
          <button className="history" disabled={busy} aria-pressed={codeProject === p.name} onClick={() => showCode(p.name)}>
            <i>account_tree</i>代码与回归</button>
          {space.tasks.filter(t => t.project_id === p.id).map(t => <button key={t.id} disabled={busy}
            className="history taskHistory" aria-pressed={taskPath === 'task/' + t.id}
            onClick={() => void navigate('task/' + t.id, p.name)} title={t.title}>
            <i aria-hidden="true">auto_awesome</i><span>{titleOf(t.title)}</span>
            <small data-status={t.status}>{t.status !== 'ready' ? taskLabels[t.status]
              : t.pending_input ? '待处理 ' + t.pending_input
                : t.pending_review ? '待复核 ' + t.pending_review : taskLabels[t.status]}</small></button>)}
          {space.designs.filter(d => d.project_id === p.id).map(d => <button key={d.id} disabled={busy}
            className="history" aria-pressed={design?.id === d.id} onClick={() => void navigate(d.id)} title={d.title}>
            <span>{titleOf(d.title)}</span><small>{statusLabels[d.status]}</small></button>)}
        </section>)}
        {!space.projects.length && <p className="muted">保存需求或开启任务后，可以在这里按项目找回。</p>}
      </nav>
      <button onClick={() => setSettings(true)}><i>settings</i>模型设置</button>
    </aside>}
    <main>
      <header className="top">
        <button className="icon" aria-label={collapsed ? '展开侧栏' : '收起侧栏'} onClick={() => setCollapsed(!collapsed)}>
          <i>{collapsed ? 'menu' : 'menu_open'}</i></button>
        {design || codeProject || taskPath.startsWith('task/') ? <strong>{project}</strong> : <label className="projectPicker">
          <i>folder</i><input list="projects" maxLength={80} aria-label="项目名称" title="输入新名称或选择已有项目"
            placeholder="输入项目名称" value={project} disabled={busy || opening} onChange={e => {
              setProject(e.target.value)
              if (taskPath) setTaskOptions({ ...taskOptions, design_id: undefined, comparison: undefined, imported: undefined })
            }} />
          <datalist id="projects">{space.projects.map(p => <option key={p.id}>{p.name}</option>)}</datalist>
        </label>}
        <span className="local"><i>desktop_mac</i>个人版</span>
      </header>
      {!enabled && taskPath && <p className="error taskError">Agent 已停用，历史任务仅供查看。可使用“新需求”继续工作。</p>}
      {error && <p className={taskPath ? 'error taskError' : 'error'} role="alert">{error}</p>}
      {loadError && <div className="error" role="alert">{loadError}
        <button disabled={busy} onClick={() => void reload()}><i aria-hidden="true">refresh</i>重新读取</button></div>}
      {opening ? <p className="detail muted" role="status">正在读取…</p> : taskPath ? (
        taskPath === 'task' || task ? <TaskPanel key={taskPath} {...configProps} task={task}
          project={project} prompt={prompt} setPrompt={setPrompt} busy={!enabled || busy || !!loadError}
          designs={space.designs.filter(d => d.project_id === taskProjectId)}
          source={source} removeSource={() => setSource(undefined)} importFile={() => setImporting(true)}
          showCode={() => showCode(project)} setDirty={setScopeDirty}
          options={taskOptions} setOptions={setTaskOptions} submit={runTask} settings={() => setSettings(true)} refresh={reload}
          newDesign={() => void navigate()} /> : null
      ) : codeProject ? <CodePanel key={codeProject} project={codeProject} model={active} refresh={refresh}
        onReport={comparison => void navigate('task', project, undefined, comparison)}
        draft={text => {
          if (drafts.current.get('new:' + project)?.prompt && !confirm('用补测建议替换未提交的需求草稿？')) return
          setStaged(true)
          void navigate('', project, text)
        }} /> : !design ? <section className="start">
        <h1>从需求生成测试用例<i>auto_awesome</i></h1>
        {composer}
        <div className="startLinks">
          <button className="codeEntry" disabled={busy || !enabled} onClick={() => void navigate('task', project, prompt || undefined)}>
            <i aria-hidden="true">auto_awesome</i>开启 Agent 任务</button>
          <button className="codeEntry" disabled={!project.trim() || busy} onClick={() => showCode(project)}>
            <i>account_tree</i>接入代码或分析变更</button>
        </div>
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
          model={generator?.name} submit={run} dirty={scopeDirty} setDirty={setScopeDirty} />}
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
          {generator ? (design.mode === 'staged' ? '设计测试点 · ' : '生成用例 · ') + generator.name : '配置外部模型'}</button>}
        {['failed', 'unknown', 'cancelled', 'paused'].includes(design.status) && <div className="error">
          <p>{last?.error || '已停止。已发出的请求仍可能计费。'}</p>
          {design.status !== 'unknown' && last?.phase === 'batch' && !design.points.length &&
            <button disabled={busy} onClick={() => void run('revise_scope')}>重新核对测试范围</button>}
          <button disabled={busy} onClick={() => void run('retry')}>继续当前步骤 · {generator?.name}</button>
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
    {settings && <ModelSettings {...configProps} saved={setRoleConfig} refresh={refresh} close={() => setSettings(false)} />}
    {importing && <FileImport project={project} forTask={!!taskPath} close={() => setImporting(false)}
      onText={file => {
        if (prompt.trim() && !window.confirm('用导入正文替换当前输入？')) return
        if (taskPath) setTaskOptions({ ...taskOptions, design_id: undefined })
        setSource(file)
        setPrompt(file.text)
        setImporting(false)
      }}
      onCases={id => {
        setImporting(false)
        if (!taskPath) { void navigate(id); return }
        setTaskOptions({ ...taskOptions, imported: id })
        void reload()
      }} />}
  </div>
}
