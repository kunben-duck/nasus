import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { ChatPromptInput } from '../shared/ui/chat-composer/ChatPromptInput'
import { statusLabels, type Summary } from './api'
import type { DocumentSource } from './FileImport'
import { modes as comparisonModes } from './code'
import { TaskComparison } from './TaskComparison'
import { TaskDelivery } from './TaskDelivery'
import {
  defaultBudget, maxBudget, roleLabels, roles, taskLabels, taskPending,
  type Comparison, type Intent, type RoleProps, type TaskCommand, type TaskDetail, type TaskMode, type TaskOptions,
} from './tasks'

type Props = RoleProps & {
  task?: TaskDetail; project: string; prompt: string; setPrompt: (value: string) => void; busy: boolean
  options: TaskOptions; setOptions: (options: TaskOptions) => void
  submit: (command: TaskCommand) => Promise<boolean>; settings: () => void; refresh: () => Promise<void>
  designs: Summary[]; source?: DocumentSource; removeSource: () => void; importFile: () => void
  showCode: () => void; setDirty: (dirty: boolean) => void
  newDesign: () => void
}
const modes = { auto: '自动推进', staged: '分阶段确认' }
const MarkdownRenderer = lazy(() => import('../shared/ui/MarkdownRenderer'))
const boundaries = '代码只读。Agent 可分析变更、起草用例，只有你确认后才会写入用例库。'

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

function Usage({ title, used, reserved, max }: { title: string; used: number; reserved: number; max: number }) {
  return <div>
    <div><strong>{title} {used} / {max}</strong><small>预留 {reserved}</small></div>
    <progress aria-label={title + '已用与预留'} max={max} value={used + reserved} />
  </div>
}

function TaskControl({ task, busy, submit }: Required<Pick<Props, 'task' | 'busy' | 'submit'>>) {
  const [calls, setCalls] = useState('')
  const [tokens, setTokens] = useState('')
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
    {status === 'budget' && <form className="taskAction" onSubmit={e => {
      e.preventDefault()
      if (Number(calls) > 0 || Number(tokens) > 0) void submit({
        action: 'extend', add_calls: Number(calls) || undefined, add_tokens: Number(tokens) || undefined,
      })
    }}>
      <p>预算不足。追加一项或两项额度后，任务将自动恢复并可能产生费用。</p>
      <label>追加调用次数<input type="number" placeholder="0" min={0} max={maxBudget.max_calls}
        value={calls} onChange={e => setCalls(e.target.value)} disabled={busy} /></label>
      <label>追加 Token<input type="number" placeholder="0" min={0} max={maxBudget.max_tokens}
        value={tokens} onChange={e => setTokens(e.target.value)} disabled={busy} /></label>
      <button disabled={busy || !(Number(calls) > 0 || Number(tokens) > 0)}>追加并恢复</button>
    </form>}
    {(status === 'failed' || status === 'unknown') && <div className="taskAction">
      <span>{taskLabels[status]}，不会自动重发。重试可能重复计费，也可以另发新消息。</span>
      <button disabled={busy} onClick={() => void submit({ action: 'retry' })}>重试上一轮</button>
    </div>}
  </>
}

function Transcript({ task }: { task: TaskDetail }) {
  const log = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const box = log.current
    if (box?.lastElementChild instanceof HTMLElement) box.scrollTop = box.lastElementChild.offsetTop
  }, [task.messages.length])
  return <div ref={log} className="transcript" role="log" aria-label="任务对话" tabIndex={0}>
    {task.messages.map(m => <article key={m.id} className={m.role}>
      <h3>{m.role === 'user' ? '你' : 'Agent'}<small>{time(m.created_at)}</small></h3>
      {m.role === 'assistant'
        ? <div className="taskMarkdown"><Suspense fallback={<p>{m.content}</p>}>
          <MarkdownRenderer content={m.content} /></Suspense></div>
        : <p>{m.content}</p>}
    </article>)}
  </div>
}

export function TaskPanel({ task, project, models, config, roleError, reloadRoles, prompt, setPrompt,
  designs, source, removeSource, importFile, showCode, setDirty, options, setOptions, busy, submit,
  settings, refresh, newDesign }: Props) {
  const form = useRef<HTMLFormElement>(null)
  const [comparing, setComparing] = useState(false)
  const { mode, calls, tokens, intent, design_id, comparison, imported } = options
  const goal = source && intent !== 'analyze' ? 'design' : intent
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
  const requirements = designs.filter(d => d.mode ? d.mode !== 'imported' : !d.title.startsWith('历史用例 · '))
  const missingDesign = design_id && !requirements.some(d => d.id === design_id)
  const canSend = !disabled && !untested && !missingDesign && !!prompt.trim() && (!!task || !!project.trim())
  const defaults = config ?? defaultBudget
  const composer = <><form className="composer taskComposer" ref={form} onSubmit={e => {
    e.preventDefault()
    if (!canSend) return
    const message = {
      message: prompt.trim(), source_id: source?.id, design_id: source ? undefined : design_id,
      comparison, intent: goal === 'auto' ? undefined : goal,
    }
    void submit(task ? message : {
      mode, ...message, max_calls: calls ? Number(calls) : undefined, max_tokens: tokens ? Number(tokens) : undefined,
    })
  }}>
    <fieldset className="taskInputs" disabled={busy}>
      <select aria-label="任务目标" value={goal} onChange={e => setOptions({ ...options, intent: e.target.value as Intent })}>
        <option value="auto" disabled={!!source}>自动识别目标</option><option value="design">设计用例</option>
        <option value="analyze">分析变更</option><option value="supplement" disabled={!!source}>补充用例</option>
      </select>
      {!source && <select className="taskDesign" aria-label="已有需求" value={design_id ?? ''}
        onChange={e => setOptions({ ...options, design_id: e.target.value || undefined })}>
        <option value="">{requirements.length ? '选择已有需求' : '暂无已有需求'}</option>
        {missingDesign && <option value={design_id} disabled>引用已失效，请重选</option>}
        {requirements.map(d => <option value={d.id} key={d.id}>{d.title} · {statusLabels[d.status]}</option>)}
      </select>}
      <button type="button" onClick={importFile} disabled={!project.trim()}><i aria-hidden="true">upload_file</i>导入文件</button>
      <button type="button" onClick={() => setComparing(true)} disabled={!project.trim()}>
        <i aria-hidden="true">account_tree</i>比较范围</button>
      {source && <button type="button" className="fileChip" onClick={removeSource} title="移除来源，保留正文">
        <i aria-hidden="true">description</i>{source.name}<i aria-hidden="true">close</i></button>}
      {comparison && <button type="button" className="fileChip" title={'移除比较范围 · ' + comparison.root_id}
        onClick={() => setOptions({ ...options, comparison: undefined })}>
        <i aria-hidden="true">account_tree</i>{comparisonLabel(comparison)}<i aria-hidden="true">close</i></button>}
    </fieldset>
    {imported && <p className="good" role="status">历史用例已导入本项目 · <a href={'#' + imported}>查看导入记录</a></p>}
    <ChatPromptInput testId="personal-task-prompt" prompt={prompt} setPrompt={setPrompt} busy={disabled}
      disabled={busy} promptHistory={task?.messages.filter(m => m.role === 'user').map(m => m.content)}
      placeholder={!task ? '描述你的目标，例如：分析订单退款流程中容易漏测的场景…'
        : taskPending(task.status) ? '可先写下问题，本轮结束后发送…' : '补充信息，或继续提问…'}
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
    {!task && <details className="taskLimits">
      <summary>本次预算 · {calls || defaults.max_calls} 次调用 · {tokens || defaults.max_tokens} Token</summary>
      <div className="budgetFields">
        <label>调用次数上限<input type="number" min={1} max={maxBudget.max_calls} placeholder={String(defaults.max_calls)}
          value={calls} onChange={e => setOptions({ ...options, calls: e.target.value })} disabled={busy} /></label>
        <label>Token 上限<input type="number" min={1000} max={maxBudget.max_tokens} placeholder={String(defaults.max_tokens)}
          value={tokens} onChange={e => setOptions({ ...options, tokens: e.target.value })} disabled={busy} /></label>
      </div>
      <small>留空使用模型设置中的默认预算。多轮对话共用同一份预算。</small>
    </details>}
  </form>
    {comparing && <TaskComparison project={project.trim()} initial={comparison} showCode={showCode}
      close={() => setComparing(false)} choose={scope => {
        setOptions({ ...options, comparison: scope })
        setComparing(false)
      }} />}
  </>

  if (!task || !budget) return <section className="start taskStart">
    <h1>新建 Agent 任务<i aria-hidden="true">auto_awesome</i></h1>
    <p className="muted">{boundaries}</p>
    {composer}
    <p className="muted">开始后，相关项目内容会发送给所选外部模型，可能产生费用。</p>
    {roleError && <div className="error" role="alert">{roleError}<button onClick={reloadRoles}>重新读取模型设置</button></div>}
    {untested && <button className="codeEntry" onClick={settings}>请先在模型设置中配置主控与分析模型，并完成工具调用测试。</button>}
    <button className="codeEntry" disabled={busy} onClick={newDesign}>返回新需求</button>
  </section>

  return <section className="detail taskPanel">
    <header><h1 title={task.title}>{task.title}</h1>
      <span role="status" data-status={task.status}>{taskLabels[task.status]}</span>
      <button className="icon" aria-label="刷新任务" disabled={busy} onClick={() => void refresh()}>
        <i aria-hidden="true">refresh</i></button></header>
    <small>{modes[task.mode]} · {boundaries}</small>
    <div className="taskUsage">
      <Usage title="调用" used={budget.used_calls} reserved={budget.reserved_calls} max={budget.max_calls} />
      <Usage title="Token" used={budget.used_tokens} reserved={budget.reserved_tokens} max={budget.max_tokens} />
    </div>
    <details className="taskEvents">
      <summary>执行步骤 · {task.events.length} 条 · {task.events.at(-1)?.text || '尚无记录'}</summary>
      <p>{assignments.map(({ role, name, id }) => <span key={role} title={id}>{roleLabels[role]}：{name}</span>)}</p>
      <ol>{task.events.map(event => <li key={event.seq} title={event.kind}>
        <small>{time(event.created_at)}</small> {event.text}</li>)}</ol>
      <small>最后更新 {time(task.updated_at)} · 版本 {task.revision}</small>
    </details>
    <Transcript task={task} />
    <TaskControl key={task.status} task={task} busy={busy} submit={submit} />
    {task.delivery && <TaskDelivery delivery={task.delivery} designs={designs} project={project} disabled={disabled} status={task.status}
      submit={submit} setDirty={setDirty} />}
    {composer}
  </section>
}
