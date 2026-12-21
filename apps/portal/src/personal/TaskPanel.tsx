import { lazy, Suspense, useEffect, useMemo, useRef, useState } from 'react'
import { ChatPromptInput } from '../shared/ui/chat-composer/ChatPromptInput'
import type { Summary } from './api'
import type { DocumentSource } from './FileImport'
import { modes as comparisonModes } from './code'
import { TaskDelivery } from './TaskDelivery'
import { TaskOutput } from './TaskOutput'
import { CaseSearch, Coverage } from './TaskEvidence'
import { ResourceChips, ResourcePicker } from './ResourcePicker'
import { MAX_RESOURCES, resourceKey, type Resource } from './resources'
import {
  deliveriesByTurn, roleLabels, roles, taskLabels, taskPending,
  type Comparison, type RoleProps, type TaskCommand, type TaskDetail, type TaskMode, type TaskOptions,
} from './tasks'

type Props = RoleProps & {
  projectId?: string
  task?: TaskDetail; project: string; prompt: string; setPrompt: (value: string) => void; busy: boolean
  options: TaskOptions; setOptions: (options: TaskOptions) => void
  submit: (command: TaskCommand) => Promise<boolean>; settings: () => void; refresh: () => Promise<void>
  designs: Summary[]; source?: DocumentSource; removeSource: () => void; importFile: () => void
  showCode: () => void; setDirty: (dirty: boolean) => void
}
const modes = { auto: '自动推进', staged: '分阶段确认' }
const TaskComparison = lazy(() => import('./TaskComparison').then(m => ({ default: m.TaskComparison })))
const MarkdownRenderer = lazy(() => import('../shared/ui/MarkdownRenderer'))
const boundaries = '代码只读。生成的用例会进入用例库待复核，确认后才成为已确认版本。'

function comparisonLabel(scope: Comparison) {
  if (scope.report_id) return '历史报告 · ' + scope.report_id.slice(0, 8)
  const range = scope.base && scope.target ? ' · ' + scope.base + ' → ' + scope.target : ''
  return (scope.kind ? comparisonModes[scope.kind] : '比较范围') + range
    + (scope.kind === 'branch' ? scope.direct ? ' · 直接比较' : ' · 共同祖先' : '')
}

function time(value: string) {
  const date = new Date(value.replace(' ', 'T') + (/^[\d-]+[ T][\d:.]+$/.test(value) ? 'Z' : ''))
  return Number.isNaN(date.valueOf()) ? value : date.toLocaleString('zh-CN', { hour12: false })
}

function Usage({ title, used, reserved }: { title: string; used: number; reserved: number }) {
  return <div><strong>{title} {used.toLocaleString()}</strong>
    {reserved > 0 && <small>未结算 {reserved.toLocaleString()}</small>}
  </div>
}

function TaskControl({ task, busy, submit }: Required<Pick<Props, 'task' | 'busy' | 'submit'>>) {
  const status = task.status
  return <>
    {task.error && <p className="error" role="alert">{task.error}</p>}
    {taskPending(status) && <div className="progress" role="status">
      <i aria-hidden="true">progress_activity</i>{taskLabels[status]} · 已发出的请求仍可能计费
      <button disabled={busy} onClick={() => void submit({ action: 'stop' })}>停止</button>
    </div>}
    {status === 'stopped' && <div className="taskAction">
      <span>可以恢复上一轮，或直接发送新消息。</span>
      <button disabled={busy} onClick={() => void submit({ action: 'resume' })}>恢复任务</button>
    </div>}
    {(status === 'failed' || status === 'unknown') && <div className="taskAction">
      <span>{taskLabels[status]}，不会自动重发。重试可能重复计费，也可以另发新消息。</span>
      <button disabled={busy} onClick={() => void submit({ action: 'retry' })}>重试上一轮</button>
    </div>}
  </>
}

function Transcript({ task, designs, project, disabled, submit, setDirty, reply }: {
  task: TaskDetail; disabled: boolean; reply: (question: string) => void
} & Pick<Props, 'designs' | 'project' | 'submit' | 'setDirty'>) {
  const log = useRef<HTMLDivElement>(null)
  const editedTurns = useRef(new Set<string>())
  const turns = useMemo(() => deliveriesByTurn(task.delivery), [task.delivery])
  const [link] = useState(() => {
    const id = location.hash.match(/^#task\/[^/]+\/draft\/([^/]+)$/)?.[1]
    if (!id) return
    const draft = task.delivery?.drafts.find(item => item.id === id)
    return { id, turn: draft?.turn_id, count: task.messages.length }
  })
  useEffect(() => {
    // On a library deep link the draft editor, even in an older turn, owns the initial scroll.
    if (link?.turn && link.count === task.messages.length) return
    const box = log.current
    if (box?.lastElementChild instanceof HTMLElement) box.scrollTop = box.lastElementChild.offsetTop
  }, [task.messages.length, link])
  function markEdited(turn: string, changed: boolean) {
    if (changed) editedTurns.current.add(turn)
    else editedTurns.current.delete(turn)
    setDirty(editedTurns.current.size > 0)
  }
  return <div ref={log} className="transcript" role="log" aria-label="任务对话" tabIndex={0}>
    {link && !link.turn && <p className="changeWarning" role="status">未找到链接中的草稿，请从用例库重新选择。</p>}
    {task.messages.map((m, index) => {
      // A stopped turn may have saved work before producing an assistant message.
      const next = task.messages[index + 1]
      const result = m.turn_id !== next?.turn_id ? turns.get(m.turn_id) : undefined
      return <article key={m.id} className={m.role}>
        <h3>{m.role === 'user' ? '你' : 'nasus'}<small>{time(m.created_at)}</small></h3>
        {m.role === 'assistant'
          ? <div className="taskMarkdown"><Suspense fallback={<p>{m.content}</p>}>
            <MarkdownRenderer content={m.content} /></Suspense></div>
          : <p>{m.content}</p>}
        {m.resources && <ResourceChips items={m.resources} />}
        {m.requirement_id && <a className="draftLink" href={'#' + m.requirement_id}>查看需求草稿</a>}
        {result && <TaskDelivery delivery={result} latest={!next} designs={designs} project={project}
          linkedDraft={link?.turn === m.turn_id ? link.id : undefined}
          disabled={disabled} status={task.status} submit={submit} reply={reply}
          setDirty={changed => markEdited(m.turn_id, changed)} />}
      </article>
    })}
  </div>
}

export function TaskPanel({ task, project, projectId, models, config, roleError, reloadRoles, prompt, setPrompt,
  designs, source, removeSource, importFile, showCode, setDirty, options, setOptions, busy, submit,
  settings, refresh }: Props) {
  const form = useRef<HTMLFormElement>(null)
  const [comparing, setComparing] = useState(false)
  const [picking, setPicking] = useState(false)
  const { mode, design_id, comparison } = options
  const budget = task?.budget
  const active = models.find(m => m.active)
  const assignments = roles.map(role => {
    const id = task?.models[role] ?? config?.[role] ?? active?.id
    return { role, id, name: models.find(m => m.id === id)?.name ?? id ?? '未配置' }
  })
  const controller = assignments[0]
  const untested = !task && config && assignments.some(({ role, id }) =>
    role !== 'generator' && (!id || !config.capabilities[id]?.tools))
  const disabled = busy || taskPending(task?.status) || (!task && !config)
  // Legacy links carry design_id. Treat it as an ordinary, removable reference.
  const linked = design_id && designs.find(d => d.id === design_id && d.mode !== 'imported')
  const selected = new Map((options.resources ?? []).map(item => [resourceKey(item), item]))
  if (linked) {
    const item: Resource = { kind: 'requirement', id: linked.id, title: linked.title, revision: linked.revision }
    if (!selected.has(resourceKey(item))) selected.set(resourceKey(item), item)
  }
  const resources = [...selected.values()]
  const requirements = resources.filter(r => r.kind === 'requirement' || r.kind === 'scope')
  const single = requirements.length === 1 && requirements[0].kind === 'requirement' ? requirements[0].id : undefined
  const missingDesign = design_id && !linked
  const invalid = resources.length > MAX_RESOURCES || resources.some(item =>
    !projectId || item.kind === 'import' || (item.kind === 'conversation' && item.id === task?.id))
  const canSend = !disabled && !untested && !missingDesign && !invalid && !!prompt.trim() && (!!task || !!project.trim())
  function updateResources(items: Resource[]) {
    setOptions({ ...options, resources: items, design_id: items.some(r => r.kind === 'requirement' && r.id === design_id)
      ? design_id : undefined })
  }
  function closePicker() {
    setPicking(false)
    requestAnimationFrame(() => form.current?.querySelector('textarea')?.focus())
  }
  const composer = <><form className="composer taskComposer" ref={form} onKeyDownCapture={e => {
    if (!(e.target instanceof HTMLTextAreaElement) || busy || !project.trim() || e.nativeEvent.isComposing
        || e.repeat || (e.key !== '@' && e.key !== '＠')) return
    // Keep email addresses intact and leave composition events to the IME.
    if (/[a-z0-9._%+-]$/i.test(e.target.value.slice(0, e.target.selectionStart))) return
    e.preventDefault()
    setPicking(true)
  }} onSubmit={e => {
    e.preventDefault()
    if (!canSend) return
    const message = {
      parallel_review: options.parallel_review || undefined,
      message: prompt.trim(), source_id: source?.id,
      design_id: source ? undefined : design_id ?? single,
      comparison, document_text: source?.text,
      resources: resources.length ? resources.map(({ kind, id, revision }) => ({ kind, id, revision })) : undefined,
    }
    void submit(task ? message : { mode, ...message })
  }}>
    <fieldset className="taskInputs" disabled={busy}>
      <button type="button" className="resourceTrigger" onClick={() => setPicking(true)} aria-haspopup="dialog"
        disabled={!project.trim()} title="输入 @ 引用本项目的对话、需求、用例、代码或回归报告">
        <i aria-hidden="true">alternate_email</i>引用资料</button>
      <button type="button" onClick={importFile} disabled={!project.trim()}><i aria-hidden="true">attach_file</i>附加需求文档</button>
      <button type="button" onClick={() => setComparing(true)} disabled={!project.trim()}>
        <i aria-hidden="true">account_tree</i>比较范围</button>
      <button type="button" aria-pressed={!!options.parallel_review}
        title="本轮同时核查需求质量和用例覆盖，会增加模型调用"
        onClick={() => setOptions({ ...options, parallel_review: !options.parallel_review })}>
        <i aria-hidden="true">{options.parallel_review ? 'check_box' : 'check_box_outline_blank'}</i>并行评审</button>
      {source && <button type="button" className="fileChip" onClick={removeSource} title="移除需求附件">
        <i aria-hidden="true">description</i>{source.name}<i aria-hidden="true">close</i></button>}
      {comparison && <button type="button" className="fileChip" title={'移除比较范围 · ' + comparison.root_id}
        onClick={() => setOptions({ ...options, comparison: undefined })}>
        <i aria-hidden="true">account_tree</i>{comparisonLabel(comparison)}<i aria-hidden="true">close</i></button>}
      {missingDesign && <button type="button" className="fileChip" onClick={() => setOptions({ ...options, design_id: undefined })}>
        引用的需求已失效，点击移除<i aria-hidden="true">close</i></button>}
      <ResourceChips items={resources} remove={item => updateResources(resources.filter(r => resourceKey(r) !== resourceKey(item)))} />
    </fieldset>
    {options.parallel_review && <small className="resourceNotice">仅本轮开启。两名分析员会分别核查需求质量和用例覆盖，将增加模型调用和费用。</small>}
    {invalid && <p className="error" role="alert">请移除无效或多余的引用，最多可选 {MAX_RESOURCES} 份本项目资料。</p>}
    {!!resources.length && <small className="resourceNotice">发送时将向外部模型提供所选 {resources.length} 份资料的相关内容。</small>}
    {!comparison && resources.filter(r => r.kind === 'code' || r.kind === 'report').length > 1 &&
      <small className="resourceNotice">如需重新分析变更或补测，请在「比较范围」指定要比较的目录或报告。</small>}
    <ChatPromptInput testId="personal-task-prompt" prompt={prompt} setPrompt={setPrompt} busy={disabled}
      disabled={busy} promptHistory={task?.messages.filter(m => m.role === 'user').map(m => m.content)}
      placeholder={!task ? '描述你的目标，输入 @ 引用项目资料…'
        : taskPending(task.status) ? '可先写下问题，本轮结束后发送…' : '继续提问，输入 @ 引用项目资料…'}
      runPrompt={() => form.current?.requestSubmit()} />
    <footer>
      <button type="button" className="provider" onClick={settings} aria-label="模型设置" title="模型设置">
        <i aria-hidden="true">tune</i>{controller.id ? '主控 · ' + controller.name : '配置外部模型'}</button>
      {!task && <select aria-label="任务模式" value={mode} disabled={busy}
        onChange={e => setOptions({ ...options, mode: e.target.value as TaskMode })}>
        <option value="auto">{modes.auto}</option><option value="staged">{modes.staged}</option>
      </select>}
      <button className="primary" disabled={!canSend}>
        {task ? '发送新消息' : '开始任务'}<i aria-hidden="true">arrow_upward</i></button>
    </footer>
  </form>
    {picking && <ResourcePicker key={'picker:' + (projectId ?? project)} project={project} projectId={projectId} taskId={task?.id}
      initial={resources} close={closePicker} choose={items => { updateResources(items); closePicker() }} />}
    {projectId && <CaseSearch key={projectId} projectId={projectId} revision={task?.revision} />}
    {comparing && <Suspense><TaskComparison project={project.trim()} initial={comparison} showCode={showCode}
      close={() => setComparing(false)} choose={scope => {
        setOptions({ ...options, comparison: scope })
        setComparing(false)
      }} /></Suspense>}
  </>

  if (!task || !budget) return <section className="start taskStart">
    <h1>新建对话<i aria-hidden="true">auto_awesome</i></h1>
    <p className="muted">{boundaries}</p>
    {composer}
    <p className="muted">开始后，相关项目内容会发送给所选外部模型，可能产生费用。</p>
    {roleError && <div className="error" role="alert">{roleError}<button onClick={reloadRoles}>重新读取模型设置</button></div>}
    {untested && <button className="codeEntry" onClick={settings}>请先在模型设置中配置主控与分析模型，并完成工具调用测试。</button>}
    <button className="codeEntry" disabled={busy || !project.trim()} onClick={showCode}>接入代码或分析变更</button>
  </section>

  return <section className="detail taskPanel">
    <header><h1 title={task.title}>{task.title}</h1>
      <span role="status" data-status={task.status}>{taskLabels[task.status]}</span>
      <button className="icon" aria-label="刷新任务" disabled={busy} onClick={() => void refresh()}>
        <i aria-hidden="true">refresh</i></button></header>
    <small>{modes[task.mode]} · {boundaries}</small>
    <div className="taskUsage">
      <Usage title="已结算调用" used={budget.used_calls} reserved={budget.reserved_calls} />
      <Usage title="已记录 Token" used={budget.used_tokens} reserved={budget.reserved_tokens} />
    </div>
    <TaskOutput key={task.id} task={task} />
    <details className="taskEvents">
      <summary>执行步骤 · {task.events.length} 条 · {task.events.at(-1)?.text || '尚无记录'}</summary>
      <p>{assignments.map(({ role, name, id }) => <span key={role} title={id}>{roleLabels[role]}：{name}</span>)}</p>
      <ol>{task.events.map(event => <li key={event.seq} title={event.kind}>
        <small>{time(event.created_at)}</small> {event.text}</li>)}</ol>
      <small>最后更新 {time(task.updated_at)} · 版本 {task.revision}</small>
    </details>
    {!!task.delivery?.coverage?.length && <Coverage rows={task.delivery.coverage}
      fill={disabled || source || prompt.trim() ? undefined : rule => {
        setOptions({ ...options, design_id: undefined, comparison: undefined })
        setPrompt('请为这条需求补充用例：' + rule)
        form.current?.scrollIntoView({ block: 'center' })
        form.current?.querySelector('textarea')?.focus()
      }} />}
    <Transcript task={task} designs={designs} project={project} disabled={disabled}
      submit={submit} setDirty={setDirty} reply={question => {
        if (!prompt.trim()) setPrompt('关于“' + question + '”：')
        form.current?.querySelector('textarea')?.focus()
      }} />
    <TaskControl key={task.status} task={task} busy={busy} submit={submit} />
    {composer}
  </section>
}
