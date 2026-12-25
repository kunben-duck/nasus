import { lazy, Suspense, useEffect, useEffectEvent, useRef, useState } from 'react'
import { api, download, errorText, pending, statusLabels, type Design, type Workspace, type Status } from './api'
import { Cases } from './Cases'
import type { DocumentSource } from './FileImport'
import { codeURL } from './code'
import { cycleLabels } from './cycles'
import { TaskPanel } from './TaskPanel'
import { CaseSearch, Coverage } from './TaskEvidence'
import {
  defaultTaskOptions, taskLabels, taskPending, type Comparison, type ModelRoles, type TaskCommand, type TaskDetail, type TaskOptions,
} from './tasks'
import { ProjectLibrary } from './ProjectLibrary'
import { batchLimit, batchSetupRoute, type RequirementRef } from './batchPlan'
import { MAX_RESOURCES, resourceKey, type Resource } from './resources'
import { ProjectDialog } from './ProjectDialog'
import { SkillManager } from './useProjectSkills'
import { ModelLogContext } from './useModelLogs'
import type { LogTarget } from './modelLogData'
import './tasks.css'
import './workspace.css'

const ModelSettings = lazy(() => import('./ModelSettings').then(m => ({ default: m.ModelSettings })))
const ModelLogs = lazy(() => import('./ModelLogs').then(m => ({ default: m.ModelLogs })))
const ProjectSkills = lazy(() => import('./ProjectSkills').then(m => ({ default: m.ProjectSkills })))
const Cycles = lazy(() => import('./TestCycles').then(m => ({ default: m.Cycles })))
const CodePanel = lazy(() => import('./CodePanel').then(m => ({ default: m.CodePanel })))
const FileImport = lazy(() => import('./FileImport').then(m => ({ default: m.FileImport })))
const empty: Workspace = { projects: [], models: [], designs: [], tasks: [], generator_id: null }
type Page = 'task' | 'cycles' | 'requirements' | 'cases' | 'reports'
type Destination = { resource?: Resource; comparison?: Comparison; prefill?: string }
function workspacePath(project: string, page: Page) {
  return 'workspace/' + encodeURIComponent(project) + '/' + page
}
function workspacePage(path: string) {
  const page = path.split('/')[2]
  return path.startsWith('workspace/') && (page === 'task' || page === 'requirements' ||
    page === 'cycles' || page === 'cases' || page === 'reports') ? page : undefined
}
function routeProject(path: string) {
  if (!path.startsWith('code/') && !workspacePage(path)) return ''
  try { return decodeURIComponent(path.split('/')[1]).trim() } catch { return '' }
}
function taskRoute(path: string) {
  if (path === 'task' || workspacePage(path) === 'task') return 'task'
  return path.startsWith('task/') ? path.split('/draft/')[0] : ''
}
function draftKey(path: string, project: string) {
  return JSON.stringify([project, taskRoute(path)])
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
  const [path, setPath] = useState(() => location.hash.slice(1) || 'task')
  const page = workspacePage(path)
  const taskPath = taskRoute(path)
  const codeProject = path.startsWith('code/') ? routeProject(path) : ''
  const library = page && page !== 'task' && page !== 'cycles' ? page : undefined
  const active = taskPath ? 'task' : page === 'cycles' ? 'cycles' : codeProject || page === 'reports' ? 'code' :
    page === 'cases' || path.includes('/case/') || design?.mode === 'imported' ? 'cases' : 'requirements'
  const [version, setVersion] = useState(0)
  const [newProject, setNewProject] = useState(false)
  const [saved, setSaved] = useState<{ id: string; count?: number; batch?: RequirementRef[] }>()
  const lastChats = useRef(new Map<string, string>())
  const [task, setTask] = useState<TaskDetail>()
  const [taskOptions, setTaskOptions] = useState(defaultTaskOptions)
  const [roleConfig, setRoleConfig] = useState<ModelRoles>()
  const [roleError, setRoleError] = useState('')
  const [roleRequest, setRoleRequest] = useState(0)
  const [loadError, setLoadError] = useState('')
  const [opening, setOpening] = useState(true)
  const [project, setProject] = useState('我的项目')
  const [prompt, setPrompt] = useState('')
  const [settings, setSettings] = useState(false)
  const [logs, openLogs] = useState<LogTarget>()
  const [skills, setSkills] = useState(false)
  const [skillRevision, updateSkills] = useState(0)
  const [busy, setBusy] = useState(false)
  const [editing, setEditing] = useState(false)
  const [scopeDirty, setScopeDirty] = useState(false)
  const [importing, setImporting] = useState<'attachment' | 'requirement' | 'cases'>()
  const [source, setSource] = useState<DocumentSource>()
  const [collapsed, setCollapsed] = useState(window.innerWidth <= 800)
  const [error, setError] = useState('')
  const taskCommands = useRef(new Map<string, { input: string; key: string }>())
  const last = design?.jobs.at(-1)
  const sending = pending(design?.status)
  const drafts = useRef(new Map<string, { prompt: string; source?: DocumentSource; options?: TaskOptions }>())

  const enabled = space.agent_enabled !== false
  const hasJobs = space.designs.some(d => pending(d.status)) || (enabled && (
    space.tasks.some(t => taskPending(t.status)) || taskPending(task?.status)))
  const liveTest = enabled && space.tasks.some(t => t.test_status === 'queued' || t.test_status === 'running')
  const watchingTest = enabled && space.tasks.some(t => t.test_status === 'waiting_fix')
  const needsRoles = !!taskPath || settings || page === 'cycles'
  const taskProjectId = task?.project_id ?? space.projects.find(p => p.name === project.trim())?.id
  const currentDraft = draftKey(path, project)
  const chats = space.tasks.filter(t => t.project_id === taskProjectId)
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
      const summary = result.tasks.find(t => 'task/' + t.id === taskRoute(id))
      if (id.startsWith('task/') && !summary) throw new Error('未找到此任务，请刷新或从项目历史选择其他任务。')
      const conversation = summary ? await api<TaskDetail>('tasks/' + summary.id) : undefined
      if (!current()) return
      setDesign(detail)
      setTask(conversation)
      const group = result.projects.find(p => p.id === (conversation ?? detail)?.project_id)
      const name = routeProject(id) || group?.name || (id === 'task' ?
        result.projects.find(p => p.id === result.tasks[0]?.project_id)?.name ?? result.projects[0]?.name : '') || project
      setProject(name)
      if (id === 'task') {
        const start = workspacePath(name, 'task')
        history.replaceState(null, '', '#' + start)
        setPath(start)
        setOpening(false)
      }
      if (workspacePage(id)) setVersion(v => v + 1)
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
  useEffect(() => {
    const narrow = window.matchMedia('(max-width: 800px)')
    function resize() { if (narrow.matches) setCollapsed(true) }
    narrow.addEventListener('change', resize)
    const initial = window.setTimeout(() => void poll(), 0)
    return () => { window.clearTimeout(initial); narrow.removeEventListener('change', resize) }
  }, [])

  useEffect(() => {
    // Navigation and commands already read back the selected conversation.
    if ((!hasJobs && !liveTest && !watchingTest) || busy || opening) return
    // One background read for the conversation list, regardless of the number of test cycles.
    const interval = hasJobs ? 1100 : liveTest ? 5000 : 30000
    let stopped = false
    let timer = window.setTimeout(update, interval)
    async function update() {
      if (!document.hidden) await poll()
      if (!stopped) timer = window.setTimeout(update, interval)
    }
    return () => { stopped = true; window.clearTimeout(timer) }
  }, [hasJobs, liveTest, watchingTest, busy, opening])

  function chatPath(name: string) {
    const previous = lastChats.current.get(name)
    return previous && previous !== 'task' ? previous : workspacePath(name, 'task')
  }

  async function navigate(id: string, { resource, prefill, comparison }: Destination = {}) {
    if (busy) return
    if (window.innerWidth <= 800) setCollapsed(true)
    if (id === path && !resource && !prefill && !comparison && !loadError && !opening) return
    if ((editing || scopeDirty) && !window.confirm('尚有未保存的修改，确定放弃本次编辑吗？')) return
    const targetTask = space.tasks.find(t => 'task/' + t.id === taskRoute(id))
    const nextProject = routeProject(id) || space.projects.find(p => p.id === targetTask?.project_id)?.name || project
    if (taskPath && !opening && !loadError) {
      drafts.current.set(currentDraft, { prompt, source, options: taskOptions })
      lastChats.current.set(project, taskPath)
    }
    const previous = taskRoute(id) ? drafts.current.get(draftKey(id, nextProject)) : undefined
    const options = previous?.options ?? defaultTaskOptions
    const resources = new Map(options.resources?.map(r => [resourceKey(r), r]))
    if (resource) resources.set(resourceKey(resource), resource)
    const limit = options.intent === 'delegate' ? batchLimit : MAX_RESOURCES
    if (resources.size > limit) {
      setError('每条消息最多引用 ' + limit + ' 项资料，请先在对话中移除部分引用。')
      return
    }
    setEditing(false)
    setScopeDirty(false)
    setError('')
    setLoadError('')
    setSaved(undefined)
    history.replaceState(null, '', '#' + id)
    setPath(id)
    setProject(nextProject)
    setTask(undefined)
    setDesign(undefined)
    setOpening(true)
    setPrompt([previous?.prompt, prefill].filter(Boolean).join('\n'))
    setTaskOptions({ ...options, resources: [...resources.values()], comparison: comparison ?? options.comparison })
    setSource(previous?.source)
    window.scrollTo(0, 0)
    await reload()
    if (resource || prefill || comparison) {
      window.requestAnimationFrame(() => {
        if (location.hash !== '#' + id) return
        const composer = document.querySelector<HTMLTextAreaElement>('.taskComposer textarea')
        composer?.focus({ preventScroll: true })
        composer?.scrollIntoView({ block: 'center' })
      })
    }
  }

  function attach(resource: Resource, prefill?: string) {
    void navigate(chatPath(project), { resource, prefill })
  }

  function switchProject(name: string) {
    const target = taskPath ? chatPath(name) : codeProject ? codeURL(name).slice(1)
      : workspacePath(name, page ?? (active === 'cases' ? 'cases' : 'requirements'))
    void navigate(target)
  }

  const followTaskLink = useEffectEvent((event: HashChangeEvent) => {
    const path = location.hash.slice(1)
    if (event.newURL !== location.href) return
    // Restore the old address first in case the current edit prevents navigation.
    history.replaceState(null, '', event.oldURL)
    void navigate(path || workspacePath(project, 'task'))
  })
  useEffect(() => {
    window.addEventListener('hashchange', followTaskLink)
    return () => window.removeEventListener('hashchange', followTaskLink)
  }, [])

  function showCode(name: string) {
    if (name.trim()) void navigate(codeURL(name.trim()).slice(1))
  }

  function cycleRoute(route = '') {
    void navigate(workspacePath(project, 'cycles') + (route ? '/' + route : ''))
  }
  const delegate = enabled ? (id: string) => cycleRoute('start/' + id) : undefined

  async function runTask(commandBody: TaskCommand) {
    if (busy || opening || loadError || taskRoute(location.hash.slice(1)) !== taskPath) return false
    const creating = 'mode' in commandBody
    if (creating ? !project.trim() || taskPath !== 'task' : !task || taskPath !== 'task/' + task.id) return false
    if (creating && !space.models.length) { setSettings(true); return false }
    const isMessage = 'message' in commandBody
    const isDecision = 'target' in commandBody
    if ((isMessage || isDecision) && taskPending(task?.status)) return false
    if (isMessage && !commandBody.message.trim()) return false
    if (!isMessage && commandBody.action === 'retry' &&
      !window.confirm('重试会再次调用所选模型。上次请求可能已经计费，继续可能产生额外费用。确定重试吗？')) return false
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
        setPath(path)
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

  function attachRequirement(prefill?: string) {
    if (design) attach({ kind: 'requirement', id: design.id, title: titleOf(design.requirement), revision: design.revision }, prefill)
  }

  const configProps = { models: space.models, config: roleConfig, roleError, reloadRoles: () => setRoleRequest(n => n + 1) }
  return <SkillManager value={{ revision: skillRevision, open: () => setSkills(true) }}>
    <ModelLogContext value={openLogs}>
    <div className={'layout' + (collapsed ? ' compact' : '')}>
    {!collapsed && <aside>
      <div className="brand"><img src="/nasus.png" alt="" />nasus</div>
      <div className="newItems">
        <button className="new" disabled={busy || !enabled} aria-pressed={taskPath === 'task'}
          onClick={() => void navigate(workspacePath(project, 'task'))}><i aria-hidden="true">add</i>新建对话</button>
      </div>
      <nav aria-label="对话记录">
        <p className="muted">对话记录</p>
        {chats.map(t => <button key={t.id} disabled={busy}
          className="history taskHistory" aria-pressed={taskPath === 'task/' + t.id}
          onClick={() => void navigate('task/' + t.id)} title={t.title}>
          <i aria-hidden="true">chat_bubble</i><span>{titleOf(t.title)}</span>
          <small data-status={t.status} data-test-status={t.test_status}>{t.status !== 'ready' ? taskLabels[t.status]
            : t.test_status ? cycleLabels[t.test_status]
            : t.pending_input ? '待处理 ' + t.pending_input
              : t.pending_review ? '待复核 ' + t.pending_review : ''}</small></button>)}
        {!opening && !chats.length && <p className="muted">本项目暂无对话</p>}
      </nav>
    </aside>}
    <main>
      <header className="top workspaceTop">
        <button className="icon" aria-label={collapsed ? '展开侧栏' : '收起侧栏'} onClick={() => setCollapsed(!collapsed)}>
          <i aria-hidden="true">{collapsed ? 'menu' : 'menu_open'}</i></button>
        <div className="workspacePicker">
          <i aria-hidden="true">folder</i>
          <select aria-label="切换项目" title={project} value={project} disabled={busy || opening}
            onChange={e => switchProject(e.target.value)}>
            {!space.projects.some(p => p.name === project) && <option>{project}</option>}
            {space.projects.map(p => <option key={p.id}>{p.name}</option>)}
          </select>
          <button disabled={busy || opening} title="新建项目" aria-label="新建项目"
            onClick={() => setNewProject(true)}><i aria-hidden="true">add</i></button>
        </div>
        <nav aria-label="项目导航" className="workTabs">
          <button disabled={busy} aria-current={active === 'task' ? 'page' : undefined}
            onClick={() => { if (!taskPath) void navigate(chatPath(project)) }}>对话</button>
          <button disabled={busy} aria-current={active === 'cycles' ? 'page' : undefined}
            onClick={() => void navigate(workspacePath(project, 'cycles'))}>测试周期</button>
          <button disabled={busy} aria-current={active === 'requirements' ? 'page' : undefined}
            onClick={() => void navigate(workspacePath(project, 'requirements'))}>需求库</button>
          <button disabled={busy} aria-current={active === 'cases' ? 'page' : undefined}
            onClick={() => void navigate(workspacePath(project, 'cases'))}>用例库</button>
          <button disabled={busy} aria-current={active === 'code' ? 'page' : undefined}
            onClick={() => showCode(project)}>代码与回归</button>
        </nav>
        <span className="local">个人版</span>
        <button type="button" className="workspaceSkills" aria-haspopup="dialog" disabled={opening || busy}
          onClick={() => setSkills(true)}><i aria-hidden="true">extension</i>项目技能</button>
        <button type="button" className="workspaceLogs" aria-haspopup="dialog" title="模型调用日志" aria-label="模型调用日志"
          onClick={() => openLogs({})}><i aria-hidden="true">history</i><span>模型日志</span></button>
        <button className="workspaceSettings" aria-label="模型设置" title="模型设置" onClick={() => setSettings(true)}>
          <i aria-hidden="true">settings</i></button>
      </header>
      {active === 'code' && <nav aria-label="代码与回归" className="codeTabs">
        <button disabled={busy} aria-pressed={!!codeProject} onClick={() => showCode(project)}>代码目录与比较</button>
        <button disabled={busy} aria-pressed={page === 'reports'}
          onClick={() => void navigate(workspacePath(project, 'reports'))}>回归报告</button>
      </nav>}
      {saved && <div className="libraryNotice" role="status">
        {saved.batch ? '已保存 ' + saved.batch.length + ' 条需求到需求库'
          : saved.count === undefined ? '已保存到需求库' : '已导入 ' + saved.count + ' 条历史用例'}
        <button onClick={() => void navigate(saved.id)}>{saved.batch ? '查看需求库' : saved.count === undefined ? '查看需求' : '查看本批'}</button>
        {delegate && saved.count === undefined && <button className="libraryDelegate"
          onClick={() => saved.batch ? cycleRoute(batchSetupRoute(saved.batch)) : delegate(saved.id)}>交给 nasus 全程测试</button>}
        <button aria-label="关闭提示" onClick={() => setSaved(undefined)}><i aria-hidden="true">close</i></button>
      </div>}
      {!enabled && taskPath && <p className="error taskError">nasus 对话功能已停用。你仍可查看历史对话，重新启用后即可继续。</p>}
      {error && <p className={taskPath ? 'error taskError' : 'error'} role="alert">{error}</p>}
      {loadError && <div className="error" role="alert">{loadError}
        <button disabled={busy} onClick={() => void reload()}><i aria-hidden="true">refresh</i>重新读取</button></div>}
      {opening ? <p className="detail muted" role="status">正在读取…</p> : taskPath ? (
        taskPath === 'task' || task ? <TaskPanel key={path} {...configProps} task={task}
          project={project} prompt={prompt} setPrompt={setPrompt} busy={!enabled || busy || !!loadError}
          projectId={taskProjectId} designs={space.designs.filter(d => d.project_id === taskProjectId)}
          source={source} removeSource={() => setSource(undefined)} importFile={() => setImporting('attachment')}
          showCode={() => showCode(project)} setDirty={setScopeDirty}
          options={taskOptions} setOptions={setTaskOptions} submit={runTask} settings={() => setSettings(true)} refresh={reload} /> : null
      ) : page === 'cycles' ? <Suspense fallback={<p className="detail muted">正在读取测试周期…</p>}>
        <Cycles key={taskProjectId ?? project} projectId={taskProjectId} project={project}
          route={path.split('/').slice(3).join('/')} navigate={route => {
            if (path === location.hash.slice(1)) cycleRoute(route)
          }}
          enabled={enabled} designs={space.designs.filter(d => d.project_id === taskProjectId && d.mode !== 'imported' && d.mode !== 'delegated')}
          {...configProps} settings={() => setSettings(true)}
          importDocument={() => setImporting('requirement')}
          syncHistory={() => { if (path === location.hash.slice(1)) void reload() }}
          onAsk={text => void navigate(workspacePath(project, 'task'), { prefill: text })} />
      </Suspense> : library ? <ProjectLibrary page={library} projectId={taskProjectId} project={project} version={version}
        open={id => void navigate(id)} attach={attach} busy={busy} delegate={delegate}
        startBatch={enabled ? refs => cycleRoute(batchSetupRoute(refs)) : undefined}
        importCases={() => setImporting('cases')} importDocument={() => setImporting('requirement')} />
      : codeProject ? <Suspense fallback={<p className="detail muted">正在读取代码目录…</p>}>
        <CodePanel key={codeProject} project={codeProject} refresh={refresh} attach={attach}
          onReport={(comparison, prefill) => void navigate(workspacePath(project, 'task'), { comparison, prefill })} />
      </Suspense> : !design ? <section className="start">
        <p>未找到该记录。</p><button onClick={() => void navigate(chatPath(project))}>返回对话</button>
      </section> : <section key={design.id} className="detail">
        <header><h1>{titleOf(design.requirement)}</h1><span>{statusLabels[design.status]}</span></header>
        <div className="exchange">
          <small title={design.source?.digest}>{design.source?.filename} {design.mode === 'staged' ? '分阶段确认' :
            design.mode === 'imported' ? '本机导入' : design.mode === 'delegated' ? '全程测试 · nasus 自动纳入' : '一键生成'}</small>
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
        {design.mode !== 'imported' && design.mode !== 'delegated' && <div className="libraryActions">
          <button disabled={busy || sending} onClick={() => attachRequirement()}>引用到对话</button>
          {delegate && <button className="libraryDelegate" disabled={busy || sending}
            onClick={() => delegate(design.id)}>交给 nasus 全程测试</button>}
        </div>}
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
          <summary>nasus 整理的需求条件 · {design.criteria.length} 条</summary>
          <ol>{design.criteria.map((c, i) => <li key={i}>{c}</li>)}</ol>
        </details>}
        {!!design.coverage?.length && <Coverage rows={design.coverage}
          fill={editing || busy || scopeDirty ? undefined : rule => {
            attachRequirement('请为这条需求补充用例：' + rule)
          }} />}
        {!!design.points.length && <Cases design={design} refresh={refresh} editing={editing} setEditing={setEditing} />}
        <CaseSearch projectId={design.project_id} revision={design.revision} />
        {last && <details>
          <summary>模型任务记录 · {design.jobs.length} 条 · 已记录 {
            design.jobs.reduce((sum, job) => sum + (job.usage.total_tokens ?? 0), 0)} tokens</summary>
          <button type="button" onClick={() => openLogs({ task_id: design.id, label: '需求设计' })}>查看模型日志</button>
          {design.jobs.map(job => <p key={job.id} title={job.id}>{stage[job.phase]}
            {!!job.point_numbers.length && '（测试点 ' + job.point_numbers.join('、') + '）'} · {
              job.served_model || job.model} · {jobLabels[job.state] ?? statusLabels[job.state as Status] ?? job.state}
            {job.usage.total_tokens ? ' · ' + job.usage.total_tokens + ' tokens' : ''}
            {job.error && <small> · {job.error}</small>}</p>)}
        </details>}
      </section>}
    </main>
    {settings && <Suspense><ModelSettings {...configProps} saved={setRoleConfig} refresh={refresh} close={() => setSettings(false)} /></Suspense>}
    {skills && <Suspense><ProjectSkills key={taskProjectId ?? project} projectId={taskProjectId} project={project}
      close={() => { setSkills(false); updateSkills(v => v + 1) }}
      create={() => { setSkills(false); setNewProject(true) }} /></Suspense>}
    {newProject && <ProjectDialog close={() => setNewProject(false)} created={name => {
      setNewProject(false)
      if (name === project) void reload()
      else switchProject(name)
    }} />}
    {importing && <Suspense><FileImport project={project} mode={importing} close={() => setImporting(undefined)}
      onDelegate={delegate && (id => { setImporting(undefined); delegate(id) })}
      onBatch={(pins, files, prepare) => {
        setImporting(undefined)
        if (prepare && importing === 'requirement') {
          cycleRoute(batchSetupRoute(pins))
          return
        }
        if (prepare) {
          const refs = pins.map((pin, i): Resource => ({
            kind: 'requirement', id: pin.design_id, revision: pin.design_revision, title: files[i].name,
          }))
          setSource(undefined)
          if (prompt.trim() === '请根据所附需求设计测试用例。') setPrompt('')
          setTaskOptions({ ...taskOptions, intent: 'delegate', parallel_review: false,
            resources: [...(taskOptions.resources ?? []), ...refs] })
        } else {
          setSaved({ id: workspacePath(project, 'requirements'), batch: pins })
        }
        void reload()
      }}
      onText={file => {
        setSource(file)
        if (!prompt.trim() && !taskOptions.intent) setPrompt('请根据所附需求设计测试用例。')
        setImporting(undefined)
      }}
      onSaved={(id, count) => {
        setImporting(undefined)
        setSaved({ id, count })
        void reload()
      }} /></Suspense>}
    </div>
    {logs && <Suspense fallback={null}>
      <ModelLogs target={logs} space={space} close={() => openLogs(undefined)} />
    </Suspense>}
    </ModelLogContext>
  </SkillManager>
}
