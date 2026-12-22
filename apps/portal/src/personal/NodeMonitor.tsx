import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { activityRole, cycleRoles, type OutputEvent } from './nodeOutput'
import { resultLabels, runLabels, type Cycle } from './cycles'
import { BrowserPreview } from './BrowserPreview'
import { CycleBrowser } from './CycleBrowser'
import { explorationEvent, exploreLabels, type BrowserFocus, type BrowserTarget, type Exploration } from './browserTracks'
import { CaseArtifacts } from './CaseArtifacts'
import { DependencyGraph } from './DependencyGraph'
import { TestFlow } from './TestFlow'
import type { StageChoice } from './flowProjection'
import './node-monitor.css'

const views = { output: '节点输出', graph: '依赖图', cases: '用例表', scripts: '脚本差异', browser: '浏览器' } as const
type View = keyof typeof views
type Show = (view: View, focus?: BrowserFocus) => void
const artifacts: Record<string, View> = {
  'case.updated': 'cases', 'script.updated': 'scripts', 'browser.frame': 'browser', 'activity.dependencies': 'graph',
}

type Props = {
  events: OutputEvent[]; canStart: boolean; connection: string; currentTurn: string; onClose: () => void
  cycleBrowser?: { initial: boolean; target?: BrowserTarget }
  cycleData?: Cycle; initialView?: View
}
type Destination = { view: View; node?: string; focus?: BrowserFocus }
type Run = { key: string; turn: number; attempt: number; events: OutputEvent[] }
type Entry = Pick<OutputEvent, 'seq' | 'created_at' | 'kind' | 'text' | 'detail'> & {
  updates: number; problem?: boolean; decision?: Exploration
}
type Activity = { id: string; number: number; first: OutputEvent; entries: Entry[]; status: string }
type Reading = { top: number; seen: number }
const categories = ['全部', '正文', '工具', '产物', '异常']
const executionCategories = ['全部', '执行', '正文', '工具', '产物', '异常']
const statuses: Record<string, string> = {
  'activity.completed': '已完成', 'activity.failed': '失败', 'activity.stopped': '已停止',
  'activity.unknown': '结果未知', 'activity.waiting': '等待中', 'activity.started': '进行中', 'activity.blocked': '已阻塞', 'activity.pending': '待开始',
}
const names: Record<string, string> = {
  'execution.step': '执行步骤', 'execution.result': '用例结果', 'issue.updated': '缺陷更新',
  'browser.explore': '页面探索',
  'report.created': '报告生成', 'release.signed': '人工准出',
  'activity.started': '开始', 'activity.completed': '结束', 'activity.failed': '失败',
  'activity.stopped': '已停止', 'activity.unknown': '结果未知', 'activity.waiting': '等待中',
  'tool.started': '调用工具', 'tool.completed': '工具结果', 'tool.failed': '工具失败',
  'activity.dependencies': '前置依赖', 'case.updated': '用例变更', 'script.updated': '候选脚本',
  'browser.frame': '浏览器记录', 'activity.pending': '待开始', 'activity.blocked': '已阻塞',
  'artifact.updated': '产物更新', 'output.delta': '生成中', 'output.completed': '正文',
}
const roles: Record<string, string> = {
  ...cycleRoles,
  script: '脚本开发', reviewer: '结果复核', browser: '浏览器', controller: '主控', analyst: '分析员', generator: '用例生成', tool: '工具', task: '任务',
}
const format = new Intl.DateTimeFormat('zh-CN', { hour12: false, timeStyle: 'medium' })
function timestamp(raw: string) {
  return Date.parse(raw.replace(' ', 'T') + (/^[\d-]+[ T][\d:.]+$/.test(raw) ? 'Z' : ''))
}
function clock(raw: string) {
  const ms = timestamp(raw)
  return Number.isNaN(ms) ? raw : format.format(ms)
}
function category(kind: string) {
  if (kind.endsWith('.failed') || kind.endsWith('.unknown') || kind === 'activity.blocked' || kind === 'error') return '异常'
  if (kind.startsWith('execution.') || kind === 'browser.explore') return '执行'
  if (kind.startsWith('issue.') || kind.startsWith('report.') || kind.startsWith('release.')) return '产物'
  if (kind.startsWith('output.')) return '正文'
  if (kind.startsWith('tool.')) return '工具'
  if (kind.startsWith('artifact.') || (artifacts[kind] && kind !== 'activity.dependencies')) return '产物'
  return '进度'
}

function stepEvidence(detail: string) {
  try {
    const data = JSON.parse(detail)
    const status: unknown = data.status
    if ((status === 'failed' || status === 'passed' || status === 'unverified')
      && Number.isSafeInteger(data.index) && Number.isFinite(data.duration_ms)
      && [data.method, data.path, data.expected, data.actual].every(value => typeof value === 'string')) {
      const rows = [
        '步骤 ' + data.index + ' · ' + data.method + ' ' + data.path,
        resultLabels[status] + ' · ' + data.duration_ms + ' ms',
        '预期  ' + data.expected, '实际  ' + data.actual,
      ]
      return { detail: rows.join('\n'), problem: status !== 'passed' }
    }
  } catch {
    // Keep other events readable when a historical record is incomplete.
  }
  return { detail: '本步骤没有完整的执行证据', problem: true }
}

// The stream has one increasing cursor per subscription. Group by actual attempts,
// not role or label: parallel analysts and retried calls can share both.
function runsOf(events: OutputEvent[]) {
  const runs = new Map<string, Run>()
  const turns = new Map<string, number>()
  const attempts = new Map<string, number>()
  for (const event of events) {
    const key = JSON.stringify([event.task_id, event.turn_id, event.run_id])
    let run = runs.get(key)
    if (!run) {
      const turn = turns.get(event.turn_id) ?? turns.size + 1
      const attempt = (attempts.get(event.turn_id) ?? 0) + 1
      turns.set(event.turn_id, turn)
      attempts.set(event.turn_id, attempt)
      run = { key, turn, attempt, events: [] }
      runs.set(key, run)
    }
    run.events.push(event)
  }
  return [...runs.values()]
}

// Replay reads exactly the selected prefix. No announcements, answers or errors
// from a later point on the timeline should be visible in an earlier frame.
function activitiesAt(events: OutputEvent[], count: number) {
  const nodes = new Map<string, Activity>()
  const streams = new Map<string, Map<string, Entry>>()
  for (let i = 0; i < count; i++) {
    const e = events[i]
    const id = e.activity_id
    let node = nodes.get(id)
    if (!node) {
      node = { id, number: nodes.size + 1, first: e, status: '进行中', entries: [] }
      nodes.set(id, node)
      streams.set(id, new Map())
    }
    if (statuses[e.kind]) node.status = statuses[e.kind]
    const items = streams.get(id)!
    const body = e.kind === 'output.completed' || e.kind === 'output.delta'
    let entry = body ? items.get(e.item_id) : undefined
    if (!entry) {
      if (e.kind === 'output.completed' && !e.text && !e.detail) continue
      entry = { seq: e.seq, kind: e.kind, text: e.text, created_at: e.created_at, detail: e.detail, updates: 1 }
      if (e.kind === 'activity.started' && e.turn_id === e.run_id) entry.detail = ''
      if (e.kind === 'execution.step') Object.assign(entry, stepEvidence(e.detail))
      if (e.kind === 'browser.explore') {
        entry.detail = ''
        entry.decision = explorationEvent(e)?.step
        entry.problem = entry.decision?.phase === 'stop'
      }
      node.entries.push(entry)
      if (e.kind === 'output.delta') items.set(e.item_id, entry)
    } else {
      if (e.kind === 'output.delta') entry.text += e.text
      else {
        // A provider can correct a draft, or signal completion without repeating it.
        if (e.text) entry.text = e.text
        entry.kind = e.kind
        items.delete(e.item_id)
      }
      entry.updates++
      if (e.detail) entry.detail = e.detail
    }
  }
  return nodes
}

function OutputLog({ node, filter, history, memory, replay, show }: {
  show: Show
  node: Activity; filter: string; history: Map<string, Reading>; memory: string; replay: boolean
}) {
  const box = useRef<HTMLDivElement>(null)
  const [seen, setSeen] = useState(() => history.get(memory)?.seen)
  const rows = filter === '全部' ? node.entries : node.entries.filter(e =>
    category(e.kind) === filter || (filter === '异常' && e.problem))
  const count = rows.reduce((sum, e) => sum + e.updates, 0)
  const before = seen === undefined ? 0 : Math.max(0, count - seen)

  useLayoutEffect(() => {
    const saved = history.get(memory)
    if (box.current && saved) box.current.scrollTop = saved.top
  }, [history, memory])
  useLayoutEffect(() => {
    const el = box.current
    if (el && seen === undefined) el.scrollTop = el.scrollHeight
  }, [count, seen, node.status])
  useLayoutEffect(() => {
    const el = box.current
    if (!el || seen !== undefined || typeof ResizeObserver === 'undefined') return
    const resize = new ResizeObserver(() => { el.scrollTop = el.scrollHeight })
    resize.observe(el)
    return () => resize.disconnect()
  }, [seen])

  function pause(top: number) {
    const position = { top, seen: seen ?? count }
    history.set(memory, position)
    setSeen(position.seen)
  }
  function follow() {
    history.delete(memory)
    setSeen(undefined)
  }
  return <>
    <div ref={box} className="nmLog" tabIndex={0} role="log" aria-live="off"
      aria-label={node.first.label + '输出'} onScroll={e => {
        const el = e.currentTarget
        if (el.scrollHeight - el.clientHeight - el.scrollTop > 6) pause(el.scrollTop)
        else if (seen !== undefined && el.scrollTop > (history.get(memory)?.top ?? 0)) follow()
      }}>
      {!rows.length && <div className="nmEmpty">此分类暂无记录</div>}
      {rows.map(row => <div className="nmEntry" data-type={row.problem ? '异常' : category(row.kind)} key={row.seq}>
        <div className="nmCaption">
          <time dateTime={row.created_at}>{clock(row.created_at)}</time>
          <strong>{row.decision ? exploreLabels[row.decision.phase] + ' · 步骤 ' + row.decision.step
            : row.kind === 'output.delta' && node.status !== '进行中'
            ? '未完成正文' : names[row.kind] ?? category(row.kind)}</strong>
        </div>
        {!!row.text && <div className="nmBody" data-writing={!replay && row.kind === 'output.delta'
          && node.status === '进行中'}>{row.text}</div>}
        {row.decision && <button className="nmJump" type="button" onClick={() =>
          show('browser', { decision: row.seq })}>查看决策与画面</button>}
        {artifacts[row.kind] && <button className="nmJump" type="button" onClick={() =>
          show(artifacts[row.kind], row.kind === 'browser.frame' ? { seq: row.seq } : undefined)}>
          查看{views[artifacts[row.kind]]}</button>}
        {!!row.detail && !artifacts[row.kind] && (node.first.role !== 'browser' || row.kind === 'execution.step') && <details onToggle={event => {
          if (event.currentTarget.open && box.current) pause(box.current.scrollTop)
        }}>
          <summary>查看详情</summary>
          <pre>{row.detail}</pre>
        </details>}
      </div>)}
    </div>
    <div className="nmTail">
      <small>{rows.length} 条记录{before > 0 && ' · 新增 ' + before + ' 次更新'}</small>
      {seen === undefined
        ? <button type="button" onClick={() => pause(box.current?.scrollTop ?? 0)}>暂停跟随</button>
        : <button type="button" onClick={follow}>回到最新</button>}
    </div>
  </>
}

function NodeBadge({ node }: { node: Activity }) {
  return <span className="nmBadge" data-state={node.status}>{node.status}</span>
}

function NodeView({ events, count, replay, selected, show }: {
  events: OutputEvent[]; count: number; replay: boolean; selected?: string; show: Show
}) {
  const nodes = useMemo(() => activitiesAt(events, count), [events, count])
  const list = [...nodes.values()]
  const [left, pin] = useState(selected ?? list[0]?.id)
  const [right, compare] = useState<string>()
  const [split, setSplit] = useState(false)
  const [filters, setFilters] = useState(new Map<string, string>())
  const [history] = useState(() => new Map<string, Reading>())
  const first = nodes.get(left) ?? list[0]
  const second = split && right && right !== first.id && nodes.get(right)
  const panes = [first]
  if (split && list.length > 1) panes.push(second || list.find(n => n.id !== first.id)!)
  const running = list.filter(n => n.status === '进行中').length
  return <div className="nmLayout">
    <div className="nmRail">
      <div className="nmRailTitle"><strong>任务节点 · {list.length}</strong>
        {running > 0 && <small>{running} 项进行中</small>}</div>
      <div className="nmNav" aria-label="任务节点">
        {list.map(n => {
          const side = panes.indexOf(n)
          const last = n.entries.findLast(e => e.kind !== 'activity.completed' ||
            !['已完成', '本轮已完成', '已归档本轮报告'].includes(e.text))
          const parent = nodes.get(n.first.parent_activity_id ?? '')
          return <button type="button" key={n.id} data-side={side} aria-pressed={side !== -1}
            onClick={() => {
              if (!split) pin(n.id)
              else if (n.id !== first.id) compare(n.id)
            }}>
            <span className="nmListLabel">
              <span className="nmNumber">{parent && <span title={'上级节点 · ' + parent.first.label}>↳ </span>}
                {n.number}</span>
              <strong title={n.first.label}>{n.first.label}</strong>
              <NodeBadge node={n} />
            </span>
            <span className="nmSample">{last?.text.slice(-110) || '等待输出'}</span>
          </button>
        })}
      </div>
      <div className="nmHint">{panes.length > 1 ? '已固定第一屏，选择其他节点替换第二屏。' : '选择节点，查看独立的输出记录。'}</div>
    </div>
    <div className="nmWorkspace">
      <div className="nmControls">
        <div role="group" aria-label="查看模式">
          <button type="button" aria-pressed={!split} onClick={() => setSplit(false)}>单节点</button>
          <button type="button" aria-pressed={split} disabled={list.length < 2 && !split}
            title={list.length < 2 ? '出现第二个节点后可并排查看' : '并排查看两个节点'}
            onClick={() => setSplit(true)}>双屏对照</button>
        </div>
        {panes.length > 1 && <button type="button" onClick={() => {
          pin(panes[1].id)
          compare(first.id)
        }}>交换位置</button>}
        <small>{panes.length === 2 ? '第一屏固定 · 选择节点切换第二屏' : '暂停跟随不影响任务运行'}</small>
      </div>
      <div className="nmPanes" data-split={panes.length === 2}>
        {panes.map((node, index) => {
          const tabs = node.first.role === 'executor' || node.entries.some(e => category(e.kind) === '执行')
            ? executionCategories : categories
          const filter = filters.get(node.id) ?? '全部'
          const parent = nodes.get(node.first.parent_activity_id ?? '')
          const memory = JSON.stringify([node.id, filter, replay])
          return <section key={node.id} className="nmPane" data-side={index} aria-label={node.first.label}>
            <div className="nmPaneTitle">
              <span className="nmNumber">{node.number}</span>
              <div>
                <h3 title={node.first.label}>{node.first.label}</h3>
                <small title={parent?.first.label}>
                  {activityRole(node.first.role, parent?.first.role, roles)}{parent && ' · 上级 ' + parent.first.label}
                </small>
              </div>
              <NodeBadge node={node} />
            </div>
            <div className="nmFilters" role="group" aria-label="记录分类">
              {tabs.map(c => <button key={c} type="button" aria-pressed={filter === c}
                onClick={() => setFilters(old => new Map(old).set(node.id, c))}>{c}</button>)}
            </div>
            <OutputLog show={show} key={memory} memory={memory} history={history} node={node} filter={filter} replay={replay} />
          </section>
        })}
      </div>
    </div>
  </div>
}

function GraphLog({ events, id, replay, open }: {
  events: OutputEvent[]; id: string; replay: boolean; open: (destination: Destination) => void
}) {
  const [history] = useState(() => new Map<string, Reading>())
  const nodes = useMemo(() => activitiesAt(events, events.length), [events])
  const node = nodes.get(id)
  if (!node) return null
  const memory = JSON.stringify([node.first.run_id, id, replay])
  return <>
    <div className="nmPaneTitle"><span className="nmNumber">{node.number}</span>
      <div><h3 title={node.first.label}>{node.first.label}</h3></div><NodeBadge node={node} /></div>
    <OutputLog key={memory} node={node} replay={replay} filter="全部" memory={memory} history={history}
      show={(view, focus) => open({ view, focus, node: id })} />
    <button type="button" className="tfFull" onClick={() => open({ view: 'output', node: id })}>查看完整输出</button>
  </>
}

function RunView({ run, latest, followLatest, freeze, canStart, cycle }: {
  canStart: boolean; cycle?: {
    view: View; show: (view: View) => void; browser: boolean; target?: BrowserFocus
    data: Cycle; events: OutputEvent[]; jump: (id: string, destination: Destination) => void; node?: string
    initialStage?: StageChoice
  }
  run: Run; latest: boolean; followLatest: () => void; freeze: () => void
}) {
  const [position, setPosition] = useState<number>()
  const [playing, setPlaying] = useState(false)
  const [speed, setSpeed] = useState(1)
  const [localView, setLocalView] = useState<View>('output')
  const { view, show: switchView } = cycle ?? { view: localView, show: setLocalView }
  const [focus, focusOn] = useState<BrowserFocus | undefined>(cycle?.target)
  function show(next: View, nextFocus?: BrowserFocus) {
    if (next === 'browser') focusOn(nextFocus)
    switchView(next)
  }
  const [selected, select] = useState<string | undefined>(cycle?.node)
  const [stage, choose] = useState<StageChoice | undefined>(cycle?.initialStage)
  const events = run.events
  const total = events.length
  const cursor = Math.min(total, position ?? total)
  const current = events[cursor - 1]
  const next = events[cursor]
  const distance = next ? timestamp(next.created_at) - timestamp(current.created_at) : 0
  const hasNext = !!next
  const nextIsLast = cursor + 1 === total
  const playback = position !== undefined
  const visible = useMemo(() => cursor === total ? events : events.slice(0, cursor), [events, cursor, total])
  const browser = cycle && (cycle.browser || visible.some(e => e.role === 'browser'))
  const counts = useMemo(() => {
    const cases = new Set<string>(), scripts = new Set<string>()
    let frames = 0
    for (const event of visible) {
      if (event.kind === 'browser.frame') frames++
      if (event.kind === 'case.updated') cases.add(event.item_id || String(event.seq))
      if (event.kind === 'script.updated') scripts.add(event.item_id || String(event.seq))
    }
    return { cases: cases.size, scripts: scripts.size, browser: frames, output: 0, graph: 0 }
  }, [visible])
  function openNode(id: string) {
    select(id)
    show('output')
  }
  function openAt(runId: string, destination: Destination) {
    if (runId !== current.run_id) return cycle?.jump(runId, destination)
    select(destination.node)
    show(destination.view, destination.focus)
  }

  // Advance through stored records only. Compress idle gaps without imposing a
  // new timer on each incoming packet while reviewing a long-running task.
  useEffect(() => {
    if (!playing || !hasNext) return
    const timer = window.setTimeout(() => {
      setPosition(cursor + 1)
      if (nextIsLast) setPlaying(false)
    }, Math.max(60, Math.min(distance || 120, 1500) / speed))
    return () => window.clearTimeout(timer)
  }, [cursor, distance, hasNext, nextIsLast, playing, speed])
  return <>
    <div className="nmViews" role="group" aria-label="运行视图">
      {(Object.keys(views) as View[]).filter(key => !cycle || browser || key !== 'browser').map(key => <button type="button" key={key}
        aria-pressed={view === key} onClick={() => show(key)}>
        {views[key]}{counts[key] > 0 && <span>{counts[key]}</span>}
      </button>)}
    </div>
    {view === 'output' && <NodeView events={visible} count={cursor} replay={playback}
      selected={selected} show={show} />}
    {view === 'graph' && (cycle
      ? <TestFlow cycle={cycle.data} events={cycle.events} cursor={current.seq} replay={playback}
        choice={stage} choose={choose} browser={(id, focus) => openAt(id, { view: 'browser', focus })}
        output={(rows, id) => <GraphLog events={rows} id={id} replay={playback || rows[0].run_id !== current.run_id}
          open={destination => openAt(rows[0].run_id, destination)} />} />
      : <DependencyGraph events={visible} replay={playback} onSelect={openNode} />)}
    {(view === 'cases' || view === 'scripts') && <CaseArtifacts events={visible} mode={view}
      onMode={show} replay={playback} onSelect={openNode} />}
    {browser && view === 'browser' && <CycleBrowser key={playback ? 'replay' : 'live'}
      events={visible} runId={current.run_id} replay={playback} focus={focus} onSelect={openNode} />}
    {!cycle && view === 'browser' && <BrowserPreview events={visible} replay={playback}
      canStart={canStart && latest && !playback} onSelect={openNode} />}
    <div className="nmPlayback">
      <button type="button" className="nmPlay" disabled={total < 2} onClick={() => {
        freeze()
        focusOn(undefined)
        if (cursor === total) setPosition(1)
        setPlaying(!playing)
      }}>{playing ? '暂停回放' : cursor < total ? '继续回放' : '从头回放'}</button>
      <button type="button" aria-label={'切换回放速度，当前 ' + speed + ' 倍'}
        onClick={() => setSpeed(speed === 4 ? 1 : speed * 2)}>{speed}×</button>
      <div className="nmTimeline">
        <span>{playback && (playing ? '回放中 · ' : '回看 · ')}{clock(current.created_at)}</span>
        <input type="range" min={1} max={total} value={cursor} aria-label="按事件回看本次运行"
          disabled={total < 2} onChange={event => {
            freeze()
            focusOn(undefined)
            setPosition(Number(event.target.value))
            setPlaying(false)
          }} />
        <span>{cursor} / {total}</span>
      </div>
      <button type="button" disabled={!playback && latest} onClick={() => {
        setPosition(undefined)
        focusOn(undefined)
        setPlaying(false)
        followLatest()
      }}>返回实时</button>
    </div>
  </>
}

export function NodeMonitor({ events, currentTurn, connection, onClose, canStart, cycleData, cycleBrowser, initialView }: Props) {
  const dialog = useRef<HTMLDialogElement>(null)
  const runs = useMemo(() => runsOf(events), [events])
  const cycleRuns = cycleData?.runs
  const [selection, pick] = useState<string>()
  const [destination, aim] = useState<Destination>()
  const [waitingStage, choose] = useState<StageChoice>()
  // Evidence may be in a later page of the event stream. Never substitute an
  // earlier build's image while the explicitly requested run is still loading.
  const target = selection === undefined ? cycleBrowser?.target : undefined
  const picked = selection ?? (target ? runs.find(r => r.events[0].run_id === target.runId)?.key : '')
  // A new build resets playback but keeps the operator's graph or artifact tab.
  const [cycleView, setCycleView] = useState<View>(cycleBrowser?.initial ? 'browser' : initialView ?? 'graph')
  // The first events of an automatic regression can arrive before the cycle summary refresh.
  const latest = cycleRuns ? runs.at(-1) : runs.findLast(r => r.events[0].turn_id === currentTurn)
  const selected = picked === '' ? latest : runs.find(r => r.key === picked)
  function jump(id: string, next: Destination) {
    const other = runs.find(r => r.events[0].run_id === id)
    if (!other) return
    aim(next)
    pick(other.key)
    setCycleView(next.view)
  }
  function label(run: Run) {
    const info = cycleRuns?.find(item => item.id === run.events[0].run_id)
    if (info) return '第 ' + run.turn + ' 次 · ' + runLabels[info.kind] + ' · ' + info.build
    if (cycleRuns) return '第 ' + run.turn + ' 次运行'
    return '第 ' + run.turn + ' 轮 · 第 ' + run.attempt + ' 次运行'
  }
  useLayoutEffect(() => {
    const el = dialog.current!
    el.showModal()
    return () => el.close()
  }, [])
  return createPortal(<dialog className="nodeMonitor" aria-label="节点实时输出" ref={dialog}
    onCancel={event => { event.preventDefault(); onClose() }}>
    <div className="nmHeading">
      <h2>节点实时输出</h2>
      <small role="status">{connection}</small>
      <select aria-label={cycleRuns ? '选择构建和运行记录' : '选择对话轮次和运行记录'}
        value={picked ?? ''} onChange={e => { aim(undefined); pick(e.target.value) }}>
        <option value="">{cycleRuns ? '跟随最新' + (latest ? ' · ' + label(latest) : '') : '当前轮 · 跟随最新运行'}</option>
        {[...runs].reverse().map(r => <option value={r.key} key={r.key}>
          {label(r)} · {clock(r.events[0].created_at)}
        </option>)}
      </select>
      <button type="button" onClick={onClose} aria-label="关闭节点实时输出"><i aria-hidden="true">close</i>关闭</button>
    </div>
    {selected ? <RunView key={selected.key} run={selected} canStart={canStart}
      cycle={cycleData && { view: cycleView, show: setCycleView, browser: !!cycleBrowser,
        data: cycleData, events, jump, node: destination?.node, target: target ?? destination?.focus,
        initialStage: selection === undefined && selected === runs[0] ? waitingStage : undefined }}
      latest={selected === latest && !picked}
      freeze={() => pick(selected.key)} followLatest={() => { aim(undefined); pick('') }} />
      : cycleData && cycleView === 'graph' ? <TestFlow cycle={cycleData} events={[]} replay={false}
        choose={choose} choice={waitingStage} cursor={0} browser={() => {}} output={() => null} />
      : cycleRuns ? <div className="nmEmpty">等待本周期的运行记录</div>
      : <div className="nmEmpty">当前轮暂无节点记录。{runs.length ? '可以切换查看以往运行。' : '历史任务可能只保留了执行步骤。'}</div>}
  </dialog>, document.body)
}
