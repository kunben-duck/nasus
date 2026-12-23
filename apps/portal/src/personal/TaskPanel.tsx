import { lazy, Suspense, useEffect, useMemo, useRef, useState } from 'react'
import { ChatPromptInput } from '../shared/ui/chat-composer/ChatPromptInput'
import type { Summary } from './api'
import { batchLimit } from './batchPlan'
import type { DocumentSource } from './FileImport'
import { modes as comparisonModes } from './code'
import { TaskDelivery } from './TaskDelivery'
import { TaskOutput } from './TaskOutput'
import { CaseSearch, Coverage } from './TaskEvidence'
import { ResourceChips, ResourcePicker } from './ResourcePicker'
import { MAX_RESOURCES, resourceKey, type Resource } from './resources'
import {
  deliveriesByTurn, roleLabels, roles, taskLabels, taskPending, testInputError,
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
const ChatTest = lazy(() => import('./ChatTest').then(m => ({ default: m.ChatTest })))
const MarkdownRenderer = lazy(() => import('../shared/ui/MarkdownRenderer'))
const boundaries = '代码只读。普通对话生成的用例需复核。全程测试需单独授权。'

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

function Transcript({ task, designs, project, disabled, submit, setDirty, reply, test }: {
  task: TaskDetail; disabled: boolean; reply: (question: string) => void
  test: RoleProps & Pick<Props, 'busy' | 'settings' | 'refresh'>
} & Pick<Props, 'designs' | 'project' | 'submit' | 'setDirty'>) {
  const log = useRef<HTMLDivElement>(null)
  const editedTurns = useRef(new Set<string>())
  const turns = useMemo(() => deliveriesByTurn(task.delivery), [task.delivery])
  const latestTest = task.messages.findLast(m => m.role === 'assistant' && m.test_proposal)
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
        {m.role === 'assistant' && m.test_proposal ? null : m.role === 'assistant'
          ? <div className="taskMarkdown"><Suspense fallback={<p>{m.content}</p>}>
            <MarkdownRenderer content={m.content} /></Suspense></div>
          : <p>{m.content}</p>}
        {m.resources && <ResourceChips items={m.resources} />}
        {m.requirement_id && !m.test_proposal && <a className="draftLink" href={'#' + m.requirement_id}>查看需求草稿</a>}
        {m.role === 'assistant' && m.test_proposal && <Suspense fallback={<small>正在读取全程测试…</small>}>
          <ChatTest {...test} project={project} projectId={task.project_id} designs={designs} latest={m === latestTest}
            chat={{ task_id: task.id, turn_id: m.turn_id, proposal: m.test_proposal }} />
        </Suspense>}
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
  const { mode, design_id, comparison, intent } = options
  const testing = intent === 'delegate'
  const budget = task?.budget
  const lastEvent = task?.events.at(-1)
  const currentProgress = lastEvent?.kind === 'test.progress'
    ? task?.messages.find(m => m.turn_id === lastEvent.turn_id && m.test_proposal)?.test_proposal?.summary
    : undefined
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
  const limit = testing ? batchLimit : MAX_RESOURCES
  const invalid = resources.length > limit || resources.some(item =>
    !projectId || item.kind === 'import' || (item.kind === 'conversation' && item.id === task?.id))
  const testError = testInputError(options, resources, !!source)
  const batch = testing && requirements.length > 1
  const readySource = testing && !!(single || source || batch)
  const text = (readySource && (!prompt.trim() || (source && prompt.trim() === '请根据所附需求设计测试用例。')))
    ? '请帮我全程测试。' : prompt.trim()
  // The server recognizes plain-language test requests and progress questions before chat tools.
  const canSend = !disabled && !testError && !missingDesign && !invalid && !!text && (!!task || !!project.trim())
  function updateResources(items: Resource[]) {
    setOptions({ ...options, resources: items, design_id: items.some(r => r.kind === 'requirement' && r.id === design_id)
      ? design_id : undefined })
  }
  function closePicker() {
    setPicking(false)
    requestAnimationFrame(() => form.current?.querySelector('textarea')?.focus())
  }
  const composer = <><form className="composer taskComposer" ref={form} onKeyDownCapture={e => {
    if (!(e.target instanceof HTMLTextAreaElement) || busy || !project.trim() || (testing && source) || e.nativeEvent.isComposing
        || e.repeat || (e.key !== '@' && e.key !== '＠')) return
    // Keep email addresses intact and leave composition events to the IME.
    if (/[a-z0-9._%+-]$/i.test(e.target.value.slice(0, e.target.selectionStart))) return
    e.preventDefault()
    setPicking(true)
  }} onSubmit={e => {
    e.preventDefault()
    if (!canSend) return
    const message = {
      intent, parallel_review: (!testing && options.parallel_review) || undefined,
      message: text, source_id: source?.id,
      design_id: source || requirements.length > 1 ? undefined : design_id ?? single,
      comparison, document_text: source?.text,
      resources: resources.length ? resources.map(({ kind, id, revision }) => ({ kind, id, revision })) : undefined,
    }
    void submit(task ? message : { mode, ...message })
  }}>
    <fieldset className="taskInputs" disabled={busy}>
      <button type="button" className="resourceTrigger" onClick={() => setPicking(true)} aria-haspopup="dialog"
        disabled={!project.trim() || (testing && !!source)} title={testing ? '引用本项目的一份或多份需求' : '输入 @ 引用本项目的对话、需求、用例、代码或回归报告'}>
        <i aria-hidden="true">alternate_email</i>引用资料</button>
      <button type="button" onClick={importFile} disabled={!project.trim() || (testing && !!resources.length)}>
        <i aria-hidden="true">attach_file</i>附加需求文档</button>
      <button type="button" onClick={() => setComparing(true)} disabled={!project.trim() || testing}>
        <i aria-hidden="true">account_tree</i>比较范围</button>
      <button type="button" aria-pressed={!!options.parallel_review} disabled={testing}
        title="本轮同时核查需求质量和用例覆盖，会增加模型调用"
        onClick={() => setOptions({ ...options, parallel_review: !options.parallel_review })}>
        <i aria-hidden="true">{options.parallel_review ? 'check_box' : 'check_box_outline_blank'}</i>并行评审</button>
      <button type="button" aria-pressed={testing} className="testShortcut" title="先准备本轮需求，核对环境并授权后再执行"
        onClick={() => setOptions({ ...options, intent: testing ? undefined : 'delegate', parallel_review: false })}>
        <i aria-hidden="true">play_arrow</i>全程测试</button>
      {source && <button type="button" className="fileChip" onClick={removeSource} title="移除需求附件">
        <i aria-hidden="true">description</i>{source.name}<i aria-hidden="true">close</i></button>}
      {comparison && <button type="button" className="fileChip" title={'移除比较范围 · ' + comparison.root_id}
        onClick={() => setOptions({ ...options, comparison: undefined })}>
        <i aria-hidden="true">account_tree</i>{comparisonLabel(comparison)}<i aria-hidden="true">close</i></button>}
      {missingDesign && <button type="button" className="fileChip" onClick={() => setOptions({ ...options, design_id: undefined })}>
        引用的需求已失效，点击移除<i aria-hidden="true">close</i></button>}
      <ResourceChips items={resources} remove={item => updateResources(resources.filter(r => resourceKey(r) !== resourceKey(item)))} />
    </fieldset>
    {testing && <small className="resourceNotice">{batch
      ? '已选 ' + requirements.length + ' 条需求。每条独立执行，请直接准备批量测试。补充说明请写入对应需求。'
      : '本轮可输入需求、用 @ 多选需求或附加需求文档。'}
      核对环境并授权后才会调用模型并执行测试，可能产生费用。</small>}
    {testError && <p className="error" role="alert">{testError}</p>}
    {options.parallel_review && <small className="resourceNotice">仅本轮开启。两名分析员会分别核查需求质量和用例覆盖，将增加模型调用和费用。</small>}
    {invalid && <p className="error" role="alert">请移除无效或多余的引用，最多可选 {limit} 份本项目资料。</p>}
    {!testing && !!resources.length && <small className="resourceNotice">发送时将向外部模型提供所选 {resources.length} 份资料的相关内容。</small>}
    {!comparison && resources.filter(r => r.kind === 'code' || r.kind === 'report').length > 1 &&
      <small className="resourceNotice">如需重新分析变更或补测，请在「比较范围」指定要比较的目录或报告。</small>}
    <ChatPromptInput testId="personal-task-prompt" prompt={prompt} setPrompt={setPrompt} busy={disabled}
      disabled={busy} promptHistory={task?.messages.filter(m => m.role === 'user').map(m => m.content)}
      placeholder={batch ? '直接点击“准备批量测试”，无需重复输入需求' : readySource ? '可以补充操作或预期，也可直接点击“准备全程测试”' : testing ? '描述操作和预期，或输入 @ 引用已保存的需求…'
        : !task ? '描述你的目标，输入 @ 引用资料，或试试“请帮我全程测试，点击查询后页面显示可配送”'
        : taskPending(task.status) ? '可先写下问题，本轮结束后发送…' : '继续提问，输入 @ 引用项目资料…'}
      runPrompt={() => form.current?.requestSubmit()} />
    <footer>
      <button type="button" className="provider" onClick={settings} aria-label="模型设置" title="模型设置">
        <i aria-hidden="true">tune</i>{testing ? '测试模型设置' : controller.id ? '主控 · ' + controller.name : '配置外部模型'}</button>
      {!task && !testing && <select aria-label="任务模式" value={mode} disabled={busy}
        onChange={e => setOptions({ ...options, mode: e.target.value as TaskMode })}>
        <option value="auto">{modes.auto}</option><option value="staged">{modes.staged}</option>
      </select>}
      <button className="primary" disabled={!canSend}>
        {batch ? '准备批量测试' : testing ? '准备全程测试' : task ? '发送新消息' : '开始任务'}<i aria-hidden="true">arrow_upward</i></button>
    </footer>
  </form>
    {picking && <ResourcePicker key={'picker:' + (projectId ?? project)} project={project} projectId={projectId} taskId={task?.id}
      initial={resources} requirementsOnly={testing} close={closePicker} choose={items => { updateResources(items); closePicker() }} />}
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
    {!testing && <p className="muted">普通对话会将相关项目内容发送给所选外部模型，可能产生费用。</p>}
    {roleError && <div className="error" role="alert">{roleError}<button onClick={reloadRoles}>重新读取模型设置</button></div>}
    {untested && !testing && <button className="codeEntry" onClick={settings}>普通对话需先配置主控与分析模型并测试工具调用。全程测试可使用支持 JSON 的模型。</button>}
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
    {task.messages.some(m => m.test_proposal) && <small>以上用量仅统计对话，未包含全程测试的模型调用。</small>}
    {!task.messages.at(-1)?.test_proposal && <TaskOutput key={task.id} task={task} />}
    <details className="taskEvents">
      <summary>执行步骤 · {task.events.length} 条 · {currentProgress || lastEvent?.text || '尚无记录'}</summary>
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
      test={{ models, config, roleError, reloadRoles, settings, refresh, busy }}
      submit={submit} setDirty={setDirty} reply={question => {
        if (!prompt.trim()) setPrompt('关于“' + question + '”：')
        form.current?.querySelector('textarea')?.focus()
      }} />
    <TaskControl key={task.status} task={task} busy={busy} submit={submit} />
    {composer}
  </section>
}
