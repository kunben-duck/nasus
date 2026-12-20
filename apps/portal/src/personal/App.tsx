import { useEffect, useEffectEvent, useRef, useState } from 'react'
import { api, download, errorText, pending, statusLabels, type Design, type Workspace, type Status } from './api'
import { Cases } from './Cases'
import { ModelSettings } from './ModelSettings'
import { FileImport, type DocumentSource } from './FileImport'
import { CodePanel } from './CodePanel'
import { codeURL } from './code'
import { TaskPanel } from './TaskPanel'
import { CaseSearch, Coverage } from './TaskEvidence'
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

export function App() {
  const [space, setSpace] = useState(empty)
  const [design, setDesign] = useState<Design>()
  const [taskPath, setTaskPath] = useState(() => taskRoute(location.hash.slice(1) || 'task'))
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
  const [importing, setImporting] = useState(false)
  const [source, setSource] = useState<DocumentSource>()
  const [collapsed, setCollapsed] = useState(window.innerWidth < 800)
  const [error, setError] = useState('')
  const taskCommands = useRef(new Map<string, { input: string; key: string }>())
  const last = design?.jobs.at(-1)
  const sending = pending(design?.status)
  const drafts = useRef(new Map<string, { prompt: string; source?: DocumentSource; options?: TaskOptions }>())

  const enabled = space.agent_enabled !== false
  const hasJobs = space.designs.some(d => pending(d.status)) || (enabled && (
    space.tasks.some(t => taskPending(t.status)) || taskPending(task?.status)))
  const needsRoles = taskPath === 'task' || settings
  const taskProjectId = task?.project_id ?? space.projects.find(p => p.name === project.trim())?.id
  const currentDraft = draftKey(taskPath || design?.id || '', project)
  const requestId = useRef(0)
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
    if (!location.hash) history.replaceState(null, '', '#task')
    const id = location.hash.slice(1)
    const current = () => id === location.hash.slice(1) && request === requestId.current
    try {
      const result = await api<Workspace>('workspace')
      if (!current()) return
      result.tasks ??= []
      setSpace(result)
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

  async function navigate(id = 'task', nextProject?: string, prefill?: string, comparison?: Comparison, designId?: string) {
    if (busy || (id && (design?.id === id || taskPath === id) && (!nextProject || nextProject === project) && !prefill && !comparison && !designId && !loadError && !opening)) {
      if (window.innerWidth < 800) setCollapsed(true)
      return
    }
    if ((editing || scopeDirty) && !window.confirm('尚有未保存的修改，确定放弃本次编辑吗？')) return
    setEditing(false)
    setScopeDirty(false)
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
    const restore = !prefill && !designId && !!previous?.prompt
    const options = previous?.options ?? defaultTaskOptions
    setPrompt(designId ? (prefill ?? '') : restore ? previous.prompt : prefill ?? previous?.prompt ?? '')
    setTaskOptions(designId || comparison ? { ...defaultTaskOptions, design_id: designId, comparison } : options)
    setSource(!designId && !prefill ? previous?.source : undefined)
    if (nextProject) setProject(nextProject)
    if (window.innerWidth < 800) setCollapsed(true)
    await reload()
  }

  const followTaskLink = useEffectEvent((event: HashChangeEvent) => {
    const path = location.hash.slice(1)
    if (event.newURL !== location.href || (!taskPath && !taskRoute(path))) return
    // Restore the old address first in case the current edit prevents navigation.
    history.replaceState(null, '', event.oldURL)
    void navigate(path || 'task')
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

  async function stopLegacyJob() {
    if (!design || busy) return
    setBusy(true)
    try {
      await api('designs/' + design.id + '/actions', { action: 'cancel', revision: design.revision }, crypto.randomUUID())
      await refresh()
    } catch (e) { setError(errorText(e)) } finally { setBusy(false) }
  }

  async function exportFile(format: string) {
    if (!design) return
    try { await download(design, format) } catch (e) { setError(errorText(e)) }
  }

  const configProps = { models: space.models, config: roleConfig, roleError, reloadRoles: () => setRoleRequest(n => n + 1) }
  return <div className={'layout' + (collapsed ? ' compact' : '')}>
    {!collapsed && <aside>
      <div className="brand"><img src="/nasus.png" alt="" />Nasus Studio</div>
      <div className="newItems">
        <button className="new" disabled={busy || !enabled} aria-pressed={taskPath === 'task'}
          onClick={() => void navigate('task')}><i aria-hidden="true">auto_awesome</i>新建 Agent 任务</button>
      </div>
      <nav aria-label="项目历史">
        {space.projects.map(p => <section key={p.id}>
          <button className="project" disabled={busy} onClick={() => void navigate('task', p.name)} title="在此项目中开启对话">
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
              setSource(undefined)
              if (taskPath) setTaskOptions({ ...taskOptions, design_id: undefined, comparison: undefined, imported: undefined })
            }} />
          <datalist id="projects">{space.projects.map(p => <option key={p.id}>{p.name}</option>)}</datalist>
        </label>}
        <span className="local"><i>desktop_mac</i>个人版</span>
      </header>
      {!enabled && taskPath && <p className="error taskError">Agent 已停用，历史任务仅供查看。重新启用后即可继续对话。</p>}
      {error && <p className={taskPath ? 'error taskError' : 'error'} role="alert">{error}</p>}
      {loadError && <div className="error" role="alert">{loadError}
        <button disabled={busy} onClick={() => void reload()}><i aria-hidden="true">refresh</i>重新读取</button></div>}
      {opening ? <p className="detail muted" role="status">正在读取…</p> : taskPath ? (
        taskPath === 'task' || task ? <TaskPanel key={taskPath} {...configProps} task={task}
          project={project} prompt={prompt} setPrompt={setPrompt} busy={!enabled || busy || !!loadError}
          projectId={taskProjectId} designs={space.designs.filter(d => d.project_id === taskProjectId)}
          source={source} removeSource={() => setSource(undefined)} importFile={() => setImporting(true)}
          showCode={() => showCode(project)} setDirty={setScopeDirty}
          options={taskOptions} setOptions={setTaskOptions} submit={runTask} settings={() => setSettings(true)} refresh={reload} /> : null
      ) : codeProject ? <CodePanel key={codeProject} project={codeProject} refresh={refresh}
        onReport={(comparison, text) => void navigate('task', project, text, comparison)} /> : !design ? <section className="start">
        <p>未找到该记录。</p><button onClick={() => void navigate()}>返回主控对话</button>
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
        {design.mode !== 'imported' && <button disabled={busy || sending} onClick={() =>
          void navigate('task', project, undefined, undefined, design.id)}>带入主控对话</button>}
        {design.status === 'scope' && <details open><summary>历史测试范围</summary>
          <ul>{design.scope.map((p, i) => <li key={i}>{p.title}</li>)}</ul></details>}
        {!!selectedCount && design.status !== 'scope' && <p className="muted">
          已生成 {design.points.length}/{selectedCount} 个测试点的用例{partial ? ' · 部分结果，完成后可编辑' : ''}
        </p>}
        {design.dialogue.map((d, i) => <div key={i} className="dialogue">
          <h3><i aria-hidden="true">auto_awesome</i>{d.answer ? '需求澄清' : '请补充以下信息'}</h3>
          <ol>{d.questions.map((q, n) => <li key={n}>{q}</li>)}</ol>
          {d.answer && <p>{d.answer}</p>}
        </div>)}
        {sending && last && <div className="progress" role="status">
          <i>progress_activity</i>{design.status === 'unlocking' ? '正在读取系统凭据，请查看授权弹窗' : stage[last.phase]} · {last.model}
          <button disabled={busy} onClick={() => void stopLegacyJob()}>停止</button></div>}
        {last?.error && <p className="error">{last.error}</p>}
        {!!design.criteria.length && <details open={!design.points.length}>
          <summary>AI 整理的需求条件 · {design.criteria.length} 条</summary>
          <ol>{design.criteria.map((c, i) => <li key={i}>{c}</li>)}</ol>
        </details>}
        {!!design.coverage?.length && <Coverage rows={design.coverage}
          fill={editing || busy || scopeDirty ? undefined : rule => {
            void navigate('task', project, rule, undefined, design.id)
          }} />}
        {!!design.points.length && <Cases design={design} refresh={refresh} editing={editing} setEditing={setEditing} />}
        <CaseSearch projectId={design.project_id} revision={design.revision} />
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
        if (taskPath) setTaskOptions({ ...taskOptions, design_id: undefined })
        setSource(file)
        if (!prompt.trim()) setPrompt('请根据所附需求设计测试用例。')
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
