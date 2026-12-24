import { useEffect, useEffectEvent, useRef, useState } from 'react'
import { pending, type Summary } from './api'
import type { RoleProps } from './tasks'
import { hasCoverageGap, matchesChat, preparationStatus, type ChatOrigin } from './delegation'
import { cycleLabels, issueLabels, latestProblem, type Cycle } from './cycles'
import { DelegateSetup } from './DelegateSetup'
import { BatchProgress } from './CycleBatches'
import { DelegateProgress, DelegateSupplement } from './DelegateProgress'
import { MasterPlan } from './MasterPlan'
import { CycleOutput, type OutputTarget } from './CycleOutput'
import { CycleLogin } from './LoginPanel'
import { BrowserOrigins } from './BrowserOrigins'
import { IssueControls, ReportView, RunControls, RunSummary } from './TestCycles'
import { useCycle } from './useCycle'
import './chat-test.css'

type Props = RoleProps & {
  chat: ChatOrigin; latest: boolean; project: string; projectId: string; designs: Summary[]
  busy: boolean; settings: () => void; refresh: () => Promise<void>
}

export function ChatTest({ chat, latest, project, projectId, busy, refresh, designs, ...models }: Props) {
  const [setup, configure] = useState(false)
  const [started, bind] = useState('')
  const [expanded, toggle] = useState<boolean>()
  const { proposal } = chat
  const batch = proposal.requirements
  const id = (batch ? proposal.batch_id : proposal.cycle_id) || started
  const selected = (batch ?? [proposal]).map(pin => designs.find(d => d.project_id === projectId &&
    d.id === pin.design_id && d.revision === pin.design_revision && d.mode !== 'imported' && d.mode !== 'delegated'))
  const open = expanded ?? latest
  const href = '#workspace/' + encodeURIComponent(project) + '/cycles/' + (batch ? 'batch/' : '') + encodeURIComponent(id)
  const card = useRef<HTMLElement>(null)
  function reveal() {
    requestAnimationFrame(() => card.current?.scrollIntoView({ block: 'start' }))
  }
  return <section className="cyPage chatTest" ref={card} aria-label="对话全程测试">
    {id ? <>
      <div className="cyLine">
        <button type="button" className="chatTestToggle" aria-expanded={open} onClick={() => toggle(!open)}>
          <i aria-hidden="true">{open ? 'expand_more' : 'chevron_right'}</i>{batch ? '已授权批量测试' : '已授权全程测试'}
        </button>
        <a className="cyPush" href={href}>{batch ? '打开批次详情' : '打开周期详情'}</a>
      </div>
      {!open ? <p className="cyHint">{proposal.summary || (proposal.status ? cycleLabels[proposal.status] : '已提交测试')}</p>
        : batch ? <BatchProgress key={id} id={id} projectId={projectId} project={project} expected={batch} />
        : <LiveTest key={id} id={id} projectId={projectId} chat={chat} busy={busy} refresh={refresh} />}
    </> : setup ? <fieldset disabled={busy}>
      <DelegateSetup {...models} project={project} projectId={projectId} chat={chat} designs={designs}
        reconcile={refresh} cancel={() => configure(false)} done={cycleId => {
          bind(cycleId)
          toggle(true)
          void refresh()
          reveal()
        }} />
    </fieldset> : <>
      <div className="cyLine">
        <strong>{batch ? '批量测试提案 · ' + batch.length + ' 条需求' : '全程测试提案 · 需求 v' + proposal.design_revision}</strong>
        <small className="cyPush">尚未执行</small>
      </div>
      {selected.every(design => !!design) ? <>
        {selected.map(design => <a key={design.id} href={'#' + design.id}>{design.title}{batch && ' · v' + design.revision}</a>)}
        <p className="cyHint">核对需求和测试环境后再授权。测试会调用外部模型，可能产生费用。</p>
        <button type="button" className="primary" disabled={busy || selected.some(design => pending(design.status))}
          onClick={() => { configure(true); reveal() }}>设置环境并核对授权</button>
      </> : <p className="cyWarn">本轮需求版本已失效，请引用最新需求重新发起。</p>}
    </>}
  </section>
}

function LiveTest({ id, projectId, chat, busy, refresh }: Pick<Props, 'projectId' | 'chat' | 'busy' | 'refresh'> & { id: string }) {
  const reader = useCycle(id, projectId, !busy, true)
  const { cycle, error, warning, refreshing, writing } = reader
  const [supplement, edit] = useState(false)
  const [target, setTarget] = useState<OutputTarget>()
  const syncStatus = useEffectEvent((status: Cycle['status']) => {
    if (status !== chat.proposal.status || status === 'blocked') void refresh()
  })
  useEffect(() => {
    if (cycle?.status) syncStatus(cycle.status)
  }, [cycle?.status, cycle?.revision])
  const matching = cycle && cycle.id === id && cycle.project_id === projectId && matchesChat(cycle, chat)
  const run = cycle?.runs.at(-1)
  const problem = matching && latestProblem(cycle)
  const controls = { disabled: reader.disabled, send: reader.send }
  const preparing = cycle?.delegation?.stage !== 'execution'
  return <>
    <div className="cyLine">
      {matching && <><span className="cyBadge" data-state={cycle.status} role="status">
        {preparationStatus(cycle) ?? cycleLabels[cycle.status]}
      </span><small>{cycle.environment} · 构建 {cycle.build} · {cycle.origin}{cycle.entry_path}</small></>}
      {!cycle && !error && <small>正在读取测试进度…</small>}
      <button type="button" className="cyLink cyPush" disabled={refreshing || writing}
        onClick={reader.refresh}>刷新进度</button>
    </div>
    {(error || warning) && <p role="alert" className="cyWarn">{error || warning}</p>}
    {cycle && !matching && <p role="alert" className="cyWarn">周期与本轮需求不符，请核对周期详情。</p>}
    {matching && <>
      <BrowserOrigins cycle={cycle} {...controls} />
      <DelegateProgress cycle={cycle} inspect={activityId => setTarget({ activityId })} {...controls} />
      <MasterPlan cycle={cycle} run={run} />
      {cycle.stale_reason && <p className="cyWarn">{cycle.stale_reason}</p>}
      {cycle.login_required && <CycleLogin key={cycle.status} cycle={cycle} {...controls} />}
      {!preparing && run && <RunSummary run={run} total={cycle.cases.length} />}
      {problem && <p className="cyWarn">{problem}</p>}
      {cycle.status === 'awaiting_signoff' && !hasCoverageGap(cycle.delegation) &&
        <p className="cyHint">请在周期详情中审阅报告并人工签署或退回补测。</p>}
      {cycle.status === 'waiting_fix' && <p className="cyHint">{cycle.auto_regress
        ? cycle.watch_message || '正在等待新构建，检测到后自动回归。' : '修复后可在这里发起新构建回归。'}</p>}
      <div className="cyLine cyActions">
        {(!preparing || ['queued', 'running', 'paused'].includes(cycle.status)) &&
          <RunControls key={cycle.status + cycle.build} cycle={cycle} {...controls} />}
        {cycle.status === 'returned' && (supplement
          ? <DelegateSupplement cycle={cycle} {...controls} cancel={() => edit(false)} />
          : <button type="button" onClick={() => edit(true)}>补测原需求</button>)}
      </div>
      {!!cycle.issues.length && <details className="cyFold">
        <summary>缺陷跟踪 · 未关闭 {cycle.issues.filter(i => i.state !== 'closed').length} / {cycle.issues.length}</summary>
        {cycle.issues.map(issue => <section key={issue.id} className="cyIssue">
          <strong>{issue.id} · {issue.title}</strong>
          <small>{issueLabels[issue.state]} · {issue.owner || '未分配'} · 步骤 {issue.step}</small>
          {['awaiting_issue', 'waiting_fix', 'blocked'].includes(cycle.status) && !['fixed', 'closed'].includes(issue.state)
            && <IssueControls key={issue.state + issue.owner} issue={issue} {...controls} />}
        </section>)}
      </details>}
      {run?.report && <details key={run.report.id} className="cyFold">
        <summary>查看本轮报告 · {run.build}</summary>
        <ReportView cycle={cycle} run={run} path={reader.path} latest readOnly {...controls} />
      </details>}
      <CycleOutput cycle={cycle} target={target} />
    </>}
  </>
}
