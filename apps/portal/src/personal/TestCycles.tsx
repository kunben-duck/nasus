import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { api, errorText, readOutput } from './api'
import { CycleSetup, SupplementSetup } from './CycleSetup'
import { AutoCycleSetup } from './AutoCycleSetup'
import { CycleOutput } from './CycleOutput'
import { DelegateSetup, type DelegateProps } from './DelegateSetup'
import { DelegateProgress, DelegateSupplement } from './DelegateProgress'
import { CycleLogin } from './LoginPanel'
import { position, stages } from './delegation'
import { exploreLabels, isAdjustment, readExploration, type BrowserTarget } from './browserTracks'
import {
  cycleLabels, cyclePath, issueLabels, resultLabels, runLabels, supportsBrowser, browserLabels, uiStepText,
  type Action, type Cycle,
  type CycleStatus, type CycleSummary, type Issue, type Report, type Result, type Run,
} from './cycles'
import './cycles.css'

const MarkdownRenderer = lazy(() => import('../shared/ui/MarkdownRenderer'))
type Props = DelegateProps & {
  projectId?: string; project: string; onAsk: (text: string) => void
  route: string; navigate: (route: string) => void; enabled: boolean
}
type Command = Omit<Action, 'revision'>
type Controls = { disabled: boolean; send: (body: Command) => Promise<boolean> }
type Tab = 'results' | 'issues' | 'report' | 'plan' | 'history'
const tabs: Record<Tab, string> = {
  results: '执行证据', issues: '缺陷跟踪', report: '报告与准出', plan: '测试范围', history: '活动记录',
}
function active(status: CycleStatus) {
  return status === 'queued' || status === 'running'
}
function time(raw: string) {
  if (!raw) return '—'
  const stamp = Date.parse(raw.replace(' ', 'T') + (/^[\d-]+[ T][\d:.]+$/.test(raw) ? 'Z' : ''))
  return Number.isFinite(stamp) ? new Date(stamp).toLocaleString('zh-CN', { hour12: false }) : raw
}
function textOf(data: unknown) {
  return typeof data === 'string' ? data : JSON.stringify(data)
}

// Poll after each response. Project/cycle changes and writes retire the old reader.
function useReading<T extends Cycle | CycleSummary[]>(path: string) {
  const [version, setVersion] = useState(0)
  const [state, setState] = useState<{ version: number; value?: T; error?: string }>({ version: -1 })
  useEffect(() => {
    let disposed = false
    let timer: number
    async function read() {
      let delay = 5000
      try {
        const value = await api<T>(path)
        if (disposed) return
        setState({ value, version })
        if (!Array.isArray(value) && value.status === 'released') return
        if (!Array.isArray(value) && active(value.status)) delay = 1300
      } catch (e) {
        if (disposed) return
        setState(old => ({ ...old, version, error: errorText(e) }))
      }
      if (!document.hidden) timer = window.setTimeout(read, delay)
    }
    function visible() {
      if (document.hidden) window.clearTimeout(timer)
      else setVersion(v => v + 1)
    }
    document.addEventListener('visibilitychange', visible)
    void read()
    return () => {
      disposed = true
      window.clearTimeout(timer)
      document.removeEventListener('visibilitychange', visible)
    }
  }, [path, version])
  return { ...state, refresh: () => setVersion(v => v + 1), refreshing: state.version !== version }
}

export function Cycles(props: Props) {
  return <section className="cyPage" aria-label="测试周期">
    {!props.enabled && <p className="cyWarn">当前已停用测试执行，重新启用后即可继续。</p>}
    {props.projectId ? <ProjectCycles key={props.projectId + '/' + props.route} {...props} projectId={props.projectId} />
      : <div className="cyEmpty"><h1>测试周期</h1><p>请先选择项目，或新增需求开启测试。</p>
        <button className="primary" onClick={props.importDocument}>新增需求</button></div>}
  </section>
}

function ProjectCycles({ projectId, project, onAsk, route, navigate, enabled, ...delegation }: Props & { projectId: string }) {
  const [creating, create] = useState<'manual' | 'auto'>()
  const [mode, designId] = route.split('/')
  if (mode === 'start' && enabled) return <DelegateSetup {...delegation} project={project} projectId={projectId}
    initialId={designId ?? ''} done={navigate} cancel={() => navigate('')} />
  if (creating === 'auto') return <div className="cySetup"><AutoCycleSetup projectId={projectId}
    onDone={navigate} onCancel={() => create(undefined)} /></div>
  if (creating) return <div className="cySetup"><CycleSetup projectId={projectId}
    onDone={navigate} onCancel={() => create(undefined)} /></div>
  if (route && mode !== 'start') return <CyclePage id={route} projectId={projectId} onAsk={onAsk}
    back={() => navigate('')} start={create} delegate={id => navigate('start/' + id)} enabled={enabled} />
  return <CycleList projectId={projectId} project={project} open={navigate} start={create} enabled={enabled} />
}

function ApplicationMemory({ projectId, project }: { projectId: string; project: string }) {
  const [count, setCount] = useState<number>()
  const [busy, setBusy] = useState(false)
  const [error, warn] = useState('')
  const [confirming, confirm] = useState(false)
  async function update(clear = false) {
    if (busy) return
    setBusy(true)
    confirm(false)
    warn('')
    try {
      const path = cyclePath(projectId) + '/memory'
      const data = await api<{ count: number }>(clear ? path + '/clear' : path, clear ? {} : undefined)
      if (!Number.isSafeInteger(data.count) || data.count < 0) throw new Error('应用记忆数量无效。')
      setCount(data.count)
    } catch (e) {
      setCount(undefined)
      warn((clear ? '清除结果尚未确认，请重新读取。' : '') + errorText(e))
    } finally {
      setBusy(false)
    }
  }
  return <details className="cyMemory" onToggle={e => {
    if (e.currentTarget.open) void update()
    else confirm(false)
  }}>
    <summary>应用记忆 · 管理本项目的路径和控件提示</summary>
    <div className="cyOverview">
      <div className="cyLine">
        <strong role="status">{busy ? '正在更新…' : count === undefined ? '应用记忆' : '本机可用记忆 · ' + count + ' 条'}</strong>
        <button type="button" className="cyLink cyPush" disabled={busy} onClick={() => void update()}>重新读取</button>
        {!confirming && <button type="button" disabled={busy || !count} onClick={() => confirm(true)}>清除应用记忆</button>}
      </div>
      <p>仅在本项目的入口和业务目标匹配时，nasus 才参考过往成功路径与控件结构。记忆不含表单值，每次执行都会重新核对当前页面。</p>
      {error && <p role="alert" className="cyWarn">{error}</p>}
      {confirming && <div className="cyLine">
        <span>清除「{project}」的全部应用记忆？历史报告、回放和正在执行的用例不受影响。</span>
        <button type="button" className="cyLink" onClick={() => confirm(false)}>取消</button>
        <button type="button" className="cyWarn" onClick={() => void update(true)}>确认清除</button>
      </div>}
    </div>
  </details>
}

function CycleList({ projectId, project, open, start, enabled }: {
  enabled: boolean
  projectId: string; project: string; open: (id: string) => void; start: (mode: 'manual' | 'auto') => void
}) {
  const { value, error, refresh, refreshing } = useReading<CycleSummary[]>(cyclePath(projectId))
  const [query, search] = useState('')
  const [filter, select] = useState('全部')
  const rows = (value ?? []).filter(item => {
    const group = active(item.status) ? '执行中' : item.status === 'released' ? '已准出' : '待处理'
    return (filter === '全部' || filter === group)
      && [item.title, item.environment, item.build].join(' ').toLowerCase().includes(query.trim().toLowerCase())
  })
  return <>
    <header className="cyHead">
      <div><h1>测试周期</h1><small>{project} · {value?.length ?? 0} 个周期</small></div>
      <button onClick={refresh} disabled={refreshing} aria-label="刷新测试周期"><i aria-hidden="true">refresh</i></button>
      <button disabled={!enabled} onClick={() => start('manual')}><i aria-hidden="true">add</i>新建测试周期</button>
      <button disabled={!enabled} onClick={() => start('auto')}><i aria-hidden="true">web</i>自主 UI 测试</button>
      <button disabled={!enabled} className="primary" onClick={() => open('start')}>
        <i aria-hidden="true">play_arrow</i>交给 nasus 全程测试</button>
    </header>
    {error && <p className="cyError" role="alert">{error}</p>}
    <ApplicationMemory projectId={projectId} project={project} />
    <div className="cyTabs" role="group" aria-label="按周期状态筛选">
      {['全部', '执行中', '待处理', '已准出'].map(f =>
        <button key={f} aria-pressed={filter === f} onClick={() => select(f)}>{f}</button>)}
      <input type="search" aria-label="搜索测试周期" placeholder="搜索名称、环境或构建" value={query} onChange={e => search(e.target.value)} />
    </div>
    {!value && !error && <p role="status" className="cyEmpty">正在读取测试周期…</p>}
    {value && !rows.length && <div className="cyEmpty">
      {value.length ? '没有匹配的测试周期。' : <>
        <i aria-hidden="true">fact_check</i><h2>从一份需求开始</h2>
        <p>选中需求并授权后，nasus 会负责评审、生成用例、执行和出具报告，最后由你签署。已有用例可选择「自主 UI 测试」或「新建测试周期」。</p>
        <button className="cyLink" disabled={!enabled} onClick={() => open('start')}>选择测试需求</button>
      </>}
    </div>}
    {rows.map(row => <button key={row.id} className="cyRow" onClick={() => open(row.id)}>
      <div><strong>{row.title}</strong><small>
        {row.stage && '全程测试 · ' + (stages[position(row.stage, row.status)] ?? '已签署') + ' · '}
        {row.environment} · 构建 {row.build}</small></div>
      <span className="cyBadge" data-state={row.status}>{cycleLabels[row.status]}</span>
      <small>{time(row.updated_at)}</small><i aria-hidden="true">chevron_right</i>
    </button>)}
  </>
}

function CyclePage({ id, projectId, onAsk, back, start, delegate, enabled }: {
  delegate: (id: string) => void; enabled: boolean
  id: string; projectId: string; onAsk: Props['onAsk']; back: () => void; start: (mode: 'manual' | 'auto') => void
}) {
  const path = cyclePath(projectId) + '/' + encodeURIComponent(id)
  const { value: cycle, error, refresh, refreshing } = useReading<Cycle>(path)
  const [writing, setWriting] = useState(false)
  const [warning, warn] = useState('')
  const [supplement, edit] = useState(false)
  const pending = useRef(false)
  const keys = useRef(new Map<string, string>())
  const disabled = !enabled || writing || refreshing || !!error

  async function send(command: Command) {
    if (!cycle || pending.current || disabled) return false
    const body = { ...command, revision: cycle.revision }
    const input = JSON.stringify(body)
    // An ambiguous POST may already have reached the launcher. Reuse that
    // command's key on explicit resubmission, never auto-repeat a write.
    const key = keys.current.get(input) ?? crypto.randomUUID()
    keys.current.set(input, key)
    pending.current = true
    setWriting(true)
    warn('')
    try {
      await api(path + '/actions', body, key)
      return true
    } catch (e) {
      warn(errorText(e) + (e instanceof TypeError ? ' 操作可能已送达，请先核对最新记录。' : ''))
      return false
    } finally {
      pending.current = false
      setWriting(false)
      refresh()
    }
  }
  return <>
    <div className="cyLine">
      <button className="cyLink" disabled={writing} onClick={back}><i aria-hidden="true">arrow_back</i>返回周期列表</button>
      <button className="cyPush" disabled={writing || refreshing} onClick={refresh}><i aria-hidden="true">refresh</i>刷新</button>
    </div>
    {(error || warning) && <div role="alert" className="cyError">{error || warning}</div>}
    {!cycle && !error && <p role="status" className="cyEmpty">正在读取周期详情…</p>}
    {cycle && (supplement && cycle.status === 'returned'
      ? <div className="cySetup">{cycle.delegation
        ? <DelegateSupplement cycle={cycle} disabled={disabled} send={send} cancel={() => edit(false)} />
        : cycle.auto_ui
        ? <AutoCycleSetup projectId={projectId} cycle={cycle} onCancel={() => edit(false)}
          onSubmit={async (note, auto_cases) => {
            if (await send({ action: 'supplement', note, auto_cases, browser_authorized: true })) edit(false)
            else throw new Error('补测未确认，请核对周期提示和最新状态。')
          }} />
        : <SupplementSetup projectId={projectId} cycle={cycle} onCancel={() => edit(false)}
          onSubmit={async (note, cases, browser_authorized) => {
            if (await send({ action: 'supplement', note, cases, ...(browser_authorized && { browser_authorized }) })) edit(false)
            else throw new Error('补测未确认，请核对周期提示和最新状态。')
          }} />}</div>
      : <CycleDetails cycle={cycle} path={path} send={send} disabled={disabled} onAsk={onAsk}
          start={() => cycle.delegation ? delegate(cycle.delegation.design_id) : start(cycle.auto_ui ? 'auto' : 'manual')}
          supplement={() => edit(true)} />)}
  </>
}

function reference(cycle: Cycle, run?: Run) {
  const report = run?.report
  return [
    '请根据以下本机测试记录分析风险和下一步。仅用于讨论，准出由人工决定。',
    '周期 ' + cycle.title + ' · ' + cycle.environment + ' · 构建 ' + (run?.build ?? cycle.build),
    '周期当前状态 ' + cycleLabels[cycle.status] + (run ? ' · 所选运行 ' + runLabels[run.kind] + ' ' + run.id : ''),
    report && '报告 ' + report.id + ' · 共 ' + report.total + '，通过 ' + report.passed + '，失败 ' + report.failed + '，未验证 ' + report.unverified,
    ...(report?.blockers ?? []),
    ...(run?.results ?? []).filter(r => r.status !== 'passed').map(r =>
      (cycle.cases.find(c => c.case_id === r.case_id)?.number || r.case_id) + ' · ' + resultLabels[r.status] + ' · ' + r.summary),
    ...cycle.issues.filter(i => i.state !== 'closed').map(i => i.id + ' · ' + i.title + ' · ' + issueLabels[i.state]),
  ].filter(Boolean).join('\n').slice(0, 4000)
}

function CycleDetails({ cycle, path, onAsk, start, supplement, ...controls }: Controls & {
  cycle: Cycle; path: string; onAsk: Props['onAsk']; start: () => void; supplement: () => void
}) {
  const [tab, change] = useState<Tab>('results')
  const [selected, select] = useState('')
  const [focus, highlight] = useState('')
  const [target, setTarget] = useState<BrowserTarget>()
  const latest = cycle.runs.at(-1)
  const run = cycle.runs.find(r => r.id === selected) ?? latest
  const outstanding = cycle.issues.filter(issue => issue.state !== 'closed').length
  const status = cycle.status
  const preparing = !!cycle.delegation && cycle.delegation.stage !== 'execution'
  const needsAnswer = status === 'blocked' && preparing && !!cycle.delegation?.questions.length
  function show(next: Tab, runId = '', caseId = '') {
    change(next)
    select(runId)
    highlight(caseId)
  }
  return <>
    <header className="cyHead">
      <div><h1>{cycle.title}</h1><small>{cycle.environment} · 构建 {cycle.build} · 更新于 {time(cycle.updated_at)}</small></div>
      <span className="cyBadge" data-state={status}>{needsAnswer ? '待确认业务规则' : cycleLabels[status]}</span>
      <button className="cyLink" onClick={() => onAsk(reference(cycle, run))}>引用到对话</button>
    </header>
    <div className="cyOverview">
      <DelegateProgress cycle={cycle} {...controls} />
      {!preparing && <div className="cyLine">
        <strong>已纳入 {cycle.cases.length} 条用例</strong>
        <small>{cycle.runs.length} 次运行 · {outstanding} 项未关闭</small>
        <small className="cyPush">{cycle.auto_bug ? '自动创建本地缺陷' : '人工确认提单'} · {cycle.auto_regress ? '自动感知构建' : '手动回归'}</small>
      </div>}
      {cycle.auto_ui && <div className="cyLine">
        <small>{cycle.delegation ? '全程测试' : '自主 UI 测试'} · {cycle.origin}{cycle.entry_path}</small>
        {cycle.explore && <small>自主探索{cycle.visual_assist && ' · 允许模型辅助选路'}</small>}
        {cycle.build_source === 'unknown' && <small>构建版本未核实</small>}
        {!preparing && <button className="cyLink" onClick={() => show('plan')}>
          查看执行计划 · 已生成 {cycle.cases.filter(c => c.steps.length).length} / {cycle.cases.length} 条
        </button>}
      </div>}
      {status === 'paused' && <p className="cyHint">已暂停调度。已发出的请求会保留结果。</p>}
      {cycle.login_required && <CycleLogin key={status} cycle={cycle} {...controls} />}
      {cycle.stale_reason && <p className="cyWarn">{cycle.stale_reason}</p>}
      {cycle.watch_message && <p className="cyHint">{cycle.watch_message}</p>}
      <div className="cyLine cyActions">
        {status === 'stale' && <button disabled={controls.disabled} onClick={start}>基于最新版本新建周期</button>}
        {status === 'returned' && <button onClick={supplement} disabled={controls.disabled}>补充测试并重新执行</button>}
        {status === 'awaiting_issue' && <button onClick={() => show('issues')}>核对待提交缺陷</button>}
        {status === 'awaiting_signoff' && <button onClick={() => show('report')}>审阅最新报告并准出</button>}
        {status === 'released' && <button onClick={() => show('report')}>查看签署记录</button>}
        {(!preparing || active(status) || status === 'paused') &&
          <RunControls key={status + cycle.build} cycle={cycle} {...controls} />}
      </div>
    </div>
    <CycleOutput cycle={cycle} target={target} />
    {preparing ? <h3>活动记录</h3> : <div className="cyTabs" role="group" aria-label="周期详情">
      {(Object.keys(tabs) as Tab[]).map(t =>
        <button key={t} aria-pressed={tab === t} onClick={() => show(t, t === 'report' || t === 'results' ? selected : '')}>
          {tabs[t]}{t === 'issues' && outstanding > 0 ? ' · ' + outstanding : ''}
        </button>)}
    </div>}
    {!preparing && (tab === 'results' || tab === 'report') && <>
      <div className="cyLine cyRuns">
        <select value={selected} aria-label="选择运行记录" onChange={e => show(tab, e.target.value)}>
          <option value="">跟随最新运行</option>
          {cycle.runs.slice().reverse().map(r => <option key={r.id} value={r.id}>
            {runLabels[r.kind]} · {r.build} · {time(r.started_at)}</option>)}
        </select>
        {run && <small>{run !== latest ? '历史记录 · ' : ''}{runLabels[run.kind]} · {run.build} · {time(run.started_at)}
          {run.finished_at && ' 至 ' + time(run.finished_at)}</small>}
      </div>
      {!run && <p className="cyEmpty">已保存测试范围，等待执行器开始。</p>}
      {run && <RunSummary run={run} total={run.case_ids?.length ?? (run === latest ? cycle.cases.length : run.results.length)} />}
      {run && tab === 'results' && <Results key={run.id + focus} cycle={cycle} run={run} focus={focus} inspect={setTarget} />}
      {run && tab === 'report' && <ReportView key={run.id + (run.report?.id ?? '')} path={path}
        cycle={cycle} run={run} latest={run === latest} {...controls} />}
    </>}
    {tab === 'issues' && <Issues cycle={cycle} inspect={setTarget} {...controls}
      evidence={(runId, caseId) => show('results', runId, caseId)} />}
    {tab === 'plan' && <Plan cycle={cycle} />}
    {(tab === 'history' || preparing) && <ul className="cyTimeline">
      {cycle.history.slice().reverse().map((item, i) => <li key={i}><small>{time(item.at)}</small>{item.text}</li>)}
    </ul>}
  </>
}

function RunControls({ cycle, send, disabled }: Controls & { cycle: Cycle }) {
  const [action, setAction] = useState<'retry' | 'regress'>()
  const [build, setBuild] = useState('')
  const [agreed, consent] = useState(false)
  const { status } = cycle
  const validBuild = action === 'retry' || (!!build.trim() && !cycle.runs.some(r => r.build === build.trim()))
  const browser = supportsBrowser(cycle)
  const writes = cycle.allow_writes && (browser || cycle.cases.some(c => c.steps.some(s => s.method !== 'GET')))
  function choose(next?: typeof action) {
    setAction(next)
    consent(false)
    setBuild('')
  }
  return <>
    {(active(status) || status === 'waiting_fix') &&
      <button onClick={() => void send({ action: 'pause' })} disabled={disabled}>暂停</button>}
    {status === 'paused' &&
      <button onClick={() => void send({ action: 'resume' })} disabled={disabled}>恢复执行</button>}
    {status === 'blocked' &&
      <button disabled={disabled} onClick={() => choose('retry')}>重试当前构建</button>}
    {['waiting_fix', 'awaiting_signoff', 'blocked'].includes(status) &&
      <button disabled={disabled} onClick={() => choose('regress')}>新构建回归</button>}
    {action && <fieldset className="cyConfirm" disabled={disabled}>
      {action === 'regress' && <label>新构建标识
        <input value={build} maxLength={120} placeholder={'需与当前构建 ' + cycle.build + ' 不同'}
          onChange={e => { setBuild(e.target.value); consent(false) }} />
      </label>}
      {action === 'regress' && !!build.trim() && !validBuild && <p className="cyWarn">该构建已有运行记录，请使用新构建。</p>}
      <p>目标 {cycle.environment} · {cycle.origin}{cycle.entry_path} · {cycle.cases.length} 条用例。请先核对测试范围。</p>
      {cycle.login_required && <p>本次将复用专用窗口的登录，登录失效时暂停并等待你重新登录。</p>}
      {browser && <p>本次将{cycle.login_required ? '使用专用浏览器' : '重新启动隔离浏览器'}，并在本机保存新的操作画面。</p>}
      {cycle.auto_ui && browser && <p>已生成的步骤保持不变，执行时重新识别页面元素。未生成计划的用例将重新解析。</p>}
      {cycle.explore && browser && <p>将根据当前页面重新探索路径。{cycle.visual_assist && '仍允许分析模型根据控件布局辅助选路，可能计费。'}</p>}
      {cycle.model_planning && cycle.cases.some(c => !c.steps.length) &&
        <p>本地无法解析的用例将发送给分析模型，可能产生费用。</p>}
      {writes && <p className="cyWarn">本次可能再次提交写入请求。请先检查上次的执行结果和测试数据。</p>}
      {cycle.parallel_review && <p>已启用并行评审，外部模型调用可能计费。</p>}
      <label className="cyCheck"><input type="checkbox" checked={agreed} disabled={!validBuild}
        onChange={e => consent(e.target.checked)} />我确认在该环境重新执行已授权的{browser ? '测试步骤' : '接口步骤'}</label>
      <div className="cyLine">
        <button className="primary" disabled={!agreed || !validBuild} onClick={async () => {
          if (await send(action === 'retry' ? { action } : { action, build: build.trim() })) choose()
        }}>{action === 'retry' ? '确认重试' : '开始回归'}</button>
        <button onClick={() => choose()}>取消</button>
      </div>
    </fieldset>}
  </>
}

function RunSummary({ run, total }: { run: Run; total: number }) {
  const report = run.report
  const size = report?.total ?? total
  return <>
    <div className="cyStats">
      <strong>{report ? '共 ' + size + ' 条' : '已返回 ' + run.results.length + ' / ' + size}</strong>
      {(['passed', 'failed', 'unverified'] as const).map(s =>
        <span key={s} data-state={s}>{resultLabels[s]} <b>{report?.[s] ?? run.results.filter(r => r.status === s).length}</b></span>)}
    </div>
    {run.reason && <p className="cyHint">{run.reason}</p>}
    {run.error && <p className="cyWarn">{run.error}</p>}
  </>
}

function RecordedPath({ result, replay }: { result: Result; replay: (step: number, record: BrowserTarget['record']) => void }) {
  const events = (result.exploration ?? []).map(readExploration).filter(row => row !== undefined)
  const [expanded, expand] = useState(false)
  if (!events.length) return null
  const route = result.route?.filter(label => typeof label === 'string' && label).join(' → ')
  const adjustments = events.filter(isAdjustment)
  function locate(index: number) {
    const entry = events[index]
    replay(entry.step, { index, phase: entry.phase })
  }
  return <div className="cyEvidence cyPath">
    <div className="cyLine">
      <strong>{route ? '实际路径 · ' + route : '页面探索'}</strong>
      <button className="cyLink cyPush" type="button" onClick={() => replay(events[0].step, undefined)}>回放探索路径</button>
    </div>
    {!!adjustments.length && <button className="cyLink" type="button"
      onClick={() => locate(events.indexOf(adjustments[0]))}>查看调整原因 · {adjustments.length} 条</button>}
    <details onToggle={e => expand(e.currentTarget.open)}>
      <summary>探索记录 · {events.length} 条</summary>
      {expanded && <ol>{events.map((entry, index) => <li key={index}>
        <div className="cyLine">
          <strong>{exploreLabels[entry.phase]}{entry.label && !entry.text.includes(entry.label) && ' · ' + entry.label}</strong>
          <small>步骤 {entry.step}{entry.target && ' · ' + entry.target}</small>
          <button type="button" className="cyLink cyPush" onClick={() => locate(index)}>定位决策</button>
        </div>
        <p>{entry.text}</p>
      </li>)}</ol>}
    </details>
  </div>
}

function Results({ cycle, run, focus, inspect }: {
  cycle: Cycle; run: Run; focus: string; inspect: (target: BrowserTarget) => void
}) {
  const rows = focus ? run.results.slice().sort((a, b) => Number(b.case_id === focus) - Number(a.case_id === focus)) : run.results
  return <>
    {!rows.length && <p className="cyEmpty">{run.finished_at ? '本轮未取得用例执行证据。' : '正在等待执行器返回首条用例的证据。'}</p>}
    {rows.map(row => {
      const item = cycle.cases.find(c => c.case_id === row.case_id)
      return <details key={row.case_id} className="cyFold" open={focus === row.case_id}>
        <summary><span className="cyBadge" data-state={row.status}>{resultLabels[row.status]}</span>
          {item?.number} {item?.content.title ?? row.case_id}
          <small>{run.priority.includes(row.case_id) ? '优先回归 · ' : ''}{row.duration_ms} ms</small>
        </summary>
        <p>{row.summary}</p>
        {!!item?.criterion_ids?.length && <p className="cyHint">关联验收条件 · {item.criterion_ids.join('、')}</p>}
        <RecordedPath result={row} replay={(step, record) => inspect({
          runId: run.id, caseId: row.case_id, activityId: run.activities?.[row.case_id], step, record,
        })} />
        {row.status === 'unverified' && <p className="cyHint">{item?.auto_ui && !row.steps.length
          ? '请在测试范围中查看执行计划，核对用例中的操作与预期结果。' : '证据不足，请核对环境和构建后再验证。'}</p>}
        {row.steps.map(step => <div key={step.index} className="cyEvidence">
          <div className="cyLine">
            <strong>步骤 {step.index}</strong>
            {step.source_step !== undefined && <small>{step.source_step ? '来自用例第 ' + step.source_step + ' 步' : '起始页'}</small>}
            <code>{step.action ? browserLabels[step.action] : step.method} {step.path}</code>
            {step.actual_action && step.actual_action !== step.action &&
              <small>适配页面 · 改为{browserLabels[step.actual_action]}</small>}
            {step.method === 'UI' && <button className="cyLink" type="button"
              onClick={() => inspect({ runId: run.id, caseId: row.case_id,
                activityId: run.activities?.[row.case_id], step: step.index })}>查看画面</button>}
            <small className="cyPush">{step.duration_ms} ms</small>
            <span className="cyBadge" data-state={step.status}>{resultLabels[step.status]}</span>
          </div>
          <dl><dt>预期</dt><dd>{step.source_step && step.action?.startsWith('expect_')
            ? item?.content.steps[step.source_step - 1]?.expected ?? textOf(step.expected)
            : textOf(step.expected)}</dd><dt>实际</dt><dd>{textOf(step.actual)}</dd></dl>
        </div>)}
      </details>
    })}
    {!!run.notes.length && <details className="cyFold"><summary>并行评审意见 · 仅供参考</summary>
      {run.notes.map((note, i) => <p key={i}>{note}</p>)}
    </details>}
  </>
}

function Plan({ cycle }: { cycle: Cycle }) {
  return <>
    <div className="cyOverview">
      <strong>{cycle.environment} · {cycle.origin}{cycle.entry_path}</strong>
      <p>{cycle.build_path ? '构建检查 ' + cycle.build_path + ' · ' + cycle.build_field
        : cycle.auto_ui ? '未通过接口核实构建版本' : '构建标识由人工指定'}</p>
      {cycle.delegation && <p>全程测试 · 本次需求 v{cycle.delegation.design_revision} · nasus 自动纳入 {cycle.delegation.generated} 条 · 复用 {cycle.delegation.reused} 条</p>}
      {cycle.auto_ui && supportsBrowser(cycle) && <p>浏览器步骤 · {cycle.model_planning ? '允许分析模型辅助理解用例' : '仅在本地解析用例'} · 回归时沿用已生成步骤并重新识别页面元素</p>}
      {cycle.explore && <p>自主探索 · 按当前页面规划路径，保留原始操作与预期。各轮执行证据中可查看定位依据和调整原因。
        {cycle.visual_assist && '已允许分析模型根据控件布局辅助选路，含回归，可能计费。'}</p>}
      {supportsBrowser(cycle) && <p>本机隔离浏览器 · 已授权操作与画面记录</p>}
      <p>{cycle.allow_writes ? '已授权计划中的写入步骤' : '仅允许只读请求'} · {cycle.parallel_review ? '已授权并行评审' : '未启用并行评审'}</p>
    </div>
    {cycle.cases.map(item => <details className="cyFold" key={item.case_id}>
      <summary>{item.number} {item.content.title} <small>
        {item.reused !== undefined && (item.reused ? '复用历史 · ' : 'nasus 自动纳入 · ')}
        需求 v{item.design_revision} · 用例 v{item.revision} · {item.auto_ui && !item.steps.length
        ? item.plan_error ? '未生成计划' : '待生成计划'
        : item.steps.length + ' 个' + (item.steps[0]?.method === 'UI' ? '浏览器' : '接口') + '步骤'}</small></summary>
      <h3>需求与测试点</h3>
      {!!item.criterion_ids?.length && <p>关联验收条件 · {item.criterion_ids.join('、')}</p>}
      {item.basis && <p>本次需求依据 · {item.basis}</p>}
      <p>{item.requirement}</p><p>{item.point}</p>
      {item.content.precondition && <p>前置条件 · {item.content.precondition}</p>}
      <ol>{item.content.steps.map((step, i) => <li key={i}>{step.action} → {step.expected}</li>)}</ol>
      <h3>{item.auto_ui ? '自主执行步骤' : '已授权的执行步骤'}
        {item.plan_source === 'workflow' ? ' · 多步骤业务流程'
          : item.plan_source === 'goal' ? ' · 业务目标' : item.plan_source === 'model' ? ' · 模型辅助'
          : item.plan_source === 'local' ? ' · 本地解析' : ''}</h3>
      {item.auto_ui && !item.steps.length && (item.plan_error
        ? <p className="cyWarn">{item.plan_error}</p> : <p>等待 nasus 根据用例生成操作与检查步骤。</p>)}
      {item.steps.map((step, i) => step.method === 'UI'
        ? <div className="cyEvidence cyLine" key={i}><code>{i + 1}. {uiStepText(step)}</code>
          {step.auto && <small className="cyPush">{step.source_step ? '来自用例第 ' + step.source_step + ' 步' : '起始页'}</small>}
        </div>
        : <div className="cyEvidence" key={i}>
        <code>{i + 1}. {step.method} {step.path}</code>
        {step.body && <pre>{JSON.stringify(step.body, null, 2)}</pre>}
        <p>期望 HTTP {step.status} {step.field && ' · ' + step.field + ' = ' + textOf(step.expected)}</p>
      </div>)}
    </details>)}
  </>
}

function FailureFrame({ issue, inspect }: { issue: Issue; inspect: (target: BrowserTarget) => void }) {
  const last = issue.history.findLast(h => h.kind === 'failure')
  if (!last) return null
  return <button className="cyLink" type="button"
    onClick={() => inspect({ runId: last.run_id, caseId: issue.case_id, step: issue.step })}>
    查看失败画面 · {last.build}
  </button>
}

function Issues({ cycle, evidence, inspect, ...controls }: Controls & {
  inspect: (target: BrowserTarget) => void
  cycle: Cycle; evidence: (runId: string, caseId: string) => void
}) {
  if (!cycle.issues.length) return <p className="cyEmpty">本周期尚无缺陷。未验证的用例需补充证据。</p>
  return <>
    <p className="cyHint">缺陷保存在本机。标记修复后，需在新构建中验证原失败步骤才能关闭。</p>
    {cycle.issues.map(issue => <section className="cyIssue" key={issue.id}>
      <div className="cyLine">
        <strong>{issue.id} · {issue.title}</strong>
        <span className="cyBadge" data-state={issue.state}>{issueLabels[issue.state]}</span>
        {cycle.cases.find(c => c.case_id === issue.case_id)?.steps[0]?.method === 'UI' &&
          <FailureFrame issue={issue} inspect={inspect} />}
      </div>
      <small>{cycle.cases.find(c => c.case_id === issue.case_id)?.number || issue.case_id} · 步骤 {issue.step} · {issue.owner || '未分配'}</small>
      {['awaiting_issue', 'waiting_fix', 'blocked'].includes(cycle.status) && !['fixed', 'closed'].includes(issue.state)
        && <IssueControls key={issue.state + issue.owner} issue={issue} {...controls} />}
      <details className="cyFold">
        <summary>跟踪记录 · {issue.history.length}</summary>
        <ul className="cyTimeline">{issue.history.slice().reverse().map((item, i) =>
          <li key={i}><small>{time(item.at)} · {item.build}</small><div>{item.text}</div>
            {cycle.runs.some(r => r.id === item.run_id && r.results.some(result => result.case_id === issue.case_id)) &&
              <button className="cyLink" onClick={() => evidence(item.run_id, issue.case_id)}>查看执行证据</button>}
          </li>)}</ul>
      </details>
    </section>)}
  </>
}

function IssueControls({ issue, send, disabled }: Controls & { issue: Issue }) {
  const [owner, setOwner] = useState(issue.owner)
  const [note, setNote] = useState('')
  async function submit(action: 'file' | 'assign' | 'fixed') {
    if (await send({ action, issue_id: issue.id, owner: owner.trim() || undefined, note: note.trim() || undefined })) setNote('')
  }
  return <fieldset className="cyLine cyIssueForm" disabled={disabled}>
    <input value={owner} maxLength={80} aria-label={issue.id + ' 负责人'} onChange={e => setOwner(e.target.value)} placeholder="负责人" />
    <input value={note} maxLength={1000} aria-label={issue.id + ' 跟踪说明'} onChange={e => setNote(e.target.value)} placeholder="跟踪说明或修复依据" />
    {issue.state === 'pending'
      ? <button onClick={() => void submit('file')}>创建本地缺陷</button>
      : <>
        <button onClick={() => void submit('assign')} disabled={!owner.trim()}>分配负责人</button>
        <button onClick={() => void submit('fixed')}>标记已修复</button>
      </>}
  </fieldset>
}

function ReportView({ cycle, run, latest, path, ...controls }: Controls & {
  cycle: Cycle; run: Run; latest: boolean; path: string
}) {
  const [error, warn] = useState('')
  const [saving, save] = useState(false)
  const report = run.report
  const signature = cycle.signature
  if (!report) return <p className="cyEmpty">本次运行尚未生成报告，暂不能准出。</p>
  const signed = signature && signature.run_id === run.id && signature.report_id === report.id && signature.build === run.build
  const decision = cycle.history.findLast(entry => entry.report_id === report.id && entry.run_id === run.id)
  const allowed = latest && cycle.status === 'awaiting_signoff' && !cycle.stale_reason && cycle.build === run.build && report.eligible && !signature

  async function download() {
    save(true)
    warn('')
    try {
      const res = await readOutput(path + '/report?run_id=' + encodeURIComponent(run.id), new AbortController().signal)
      const link = document.createElement('a')
      link.download = 'nasus-' + runLabels[run.kind] + '-' + run.id.slice(0, 12) + '.md'
      link.href = URL.createObjectURL(await res.blob())
      link.click()
      setTimeout(() => URL.revokeObjectURL(link.href), 30000)
    } catch { warn('报告下载失败，请刷新后重试。') }
    finally { save(false) }
  }

  return <>
    <div className="cyLine cyReportHead">
      <strong>{signed ? '人工准出已签署' : decision ? '本报告已退回补测' : !latest ? '历史报告'
        : cycle.status === 'stale' ? '版本已变化，报告仅供回看' : report.eligible ? '本次运行满足客观检查条件' : '本次运行存在阻塞项'}</strong>
      <button className="cyPush cyLink" onClick={() => void download()} disabled={saving}>
        <i aria-hidden="true">download</i>下载 Markdown 报告</button>
    </div>
    {error && <p role="alert" className="cyWarn">{error}</p>}
    {report.blockers.map((reason, i) => <p className="cyWarn" key={i}>{reason}</p>)}
    {!signed && decision && <p className="cyHint">{time(decision.at)} · {decision.text}</p>}
    {signed && <div className="cyOverview">
      <strong>{signature.name} · 构建 {signature.build} · {time(signature.at)}</strong><p>{signature.note}</p>
    </div>}
    <div className="cyReport taskMarkdown">
      <Suspense fallback={<pre>{report.markdown}</pre>}><MarkdownRenderer content={report.markdown} /></Suspense>
    </div>
    {latest && cycle.status === 'waiting_login' && cycle.login_resume === 'awaiting_signoff' &&
      <p role="alert" className="cyWarn">登录已失效，本次签署尚未完成。
        <button type="button" className="cyLink"
          onClick={() => document.getElementById('cycle-reauth')?.scrollIntoView({ block: 'center' })}>
          前往登录</button>
      </p>}
    {allowed && <Approval report={report} build={run.build} {...controls} />}
  </>
}

function Approval({ report, build, send, disabled }: Controls & { report: Report; build: string }) {
  const [name, identify] = useState('')
  const [note, explain] = useState('')
  const [confirmed, confirm] = useState(false)
  return <fieldset className="cyConfirm" disabled={disabled}>
    <legend>人工准出 · 构建 {build}</legend>
    <p>本次决定仅适用于报告 {report.id}。</p>
    <label>签署人<input value={name} maxLength={80} onChange={e => { identify(e.target.value); confirm(false) }}
      placeholder="准出时必填" /></label>
    <label>签署理由或退回补测要求<textarea value={note} maxLength={1000} rows={3}
      placeholder="请说明已核对的证据、遗留风险或需要补测的范围"
      onChange={e => { explain(e.target.value); confirm(false) }} /></label>
    <label className="cyCheck"><input type="checkbox" checked={confirmed} disabled={!report.eligible || !name.trim() || !note.trim()}
      onChange={e => confirm(e.target.checked)} />我已核对该构建和报告，确认准出</label>
    <div className="cyLine">
      <button className="primary" disabled={!confirmed || !report.eligible || !name.trim() || !note.trim()}
        onClick={() => void send({ action: 'sign', name: name.trim(), note: note.trim(), report_id: report.id })}>签署准出</button>
      <button disabled={!note.trim()} onClick={() => void send({ action: 'return', note: note.trim(), report_id: report.id })}>退回补测</button>
    </div>
  </fieldset>
}
