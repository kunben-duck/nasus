import { useMemo, useState, type ReactNode } from 'react'
import type { BrowserFocus } from './browserTracks'
import { cycleLabels, supportsBrowser, type Cycle } from './cycles'
import { DependencyGraph } from './DependencyGraph'
import { ExplorationPath } from './ExplorationPath'
import type { OutputEvent } from './nodeOutput'
import { projectFlow, type Flow, type StageChoice } from './flowProjection'
import './test-flow.css'

type Props = {
  cycle: Cycle; events: OutputEvent[]; cursor: number; replay: boolean
  choice?: StageChoice; choose: (next?: StageChoice) => void
  browser: (run: string, focus: BrowserFocus) => void
  output: (events: OutputEvent[], id: string) => ReactNode
}

function tone(state: string) {
  if (['已完成', '已签署'].includes(state)) return 'done'
  if (['待签署', '进行中', '修正中'].includes(state)) return 'active'
  if (['待开始', '按需执行', '沿用用例', '复用历史'].includes(state)) return 'idle'
  return 'alert'
}
function step(index: number) { return String(index + 1).padStart(2, '0') }

function Overview({ cycle, flow, replay, choose, expand }: Pick<Props, 'cycle' | 'replay' | 'choose'> & {
  flow: Flow; expand: () => void
}) {
  const { stages, current, control } = flow
  const recent = stages.flatMap(s => s.part ? [...s.part.nodes.values()].map(n => ({ n, part: s.part! })) : [])
    .sort((a, b) => b.n.last.seq - a.n.last.seq).slice(0, 3)
  const live = !replay && (!flow.lastRun || cycle.runs.at(-1)?.id === flow.lastRun)
  const total = stages.reduce((sum, s) => sum + (s.part?.nodes.size ?? 0), 0)
  const corrections = stages.reduce((sum, s) => sum + (s.part?.corrections ?? 0), 0)
  const newest = recent[0]?.n.last
  const headline = newest && newest.seq > (control?.seq ?? 0) ? newest.text : control?.text
  return <section className="tfOverview" aria-label="测试全流程图">
    <div className="tfInner">
      <div className="tfSummary">
        <h3>测试全流程</h3>
        <span>{cycle.delegation ? '需求 v' + cycle.delegation.design_revision : '从已确认用例开始'}</span>
        <span>{total} 个节点</span>
        {!!corrections && <span>已纠错 {corrections} 轮</span>}
        <b>{live ? cycleLabels[cycle.status] : replay ? '事件回放' : '历史运行'}</b>
        {!!flow.lastRun && <button type="button" onClick={expand}>本轮全部节点</button>}
      </div>
      <div className="tfGrid">
        {stages.map((s, i) => {
          const data = s.part
          const meta = data ? [data.nodes.size + ' 个节点', data.corrections ? data.corrections + ' 次纠错'
            : data.events.some(e => e.role === 'browser') ? '浏览器路径' : '协作图'].join(' · ') : s.hint
          return <button key={s.id} type="button" className="tfStage" data-stage={s.id}
            data-tone={tone(s.state)} data-current={s.id === current && !!flow.lastRun}
            aria-label={s.label + ' · ' + s.state} aria-expanded={false}
            onClick={() => choose({ stage: s.id })}>
            <span className="tfTop"><em>{step(i)}</em><span>{s.state}</span></span>
            <strong><i aria-hidden="true">{s.icon}</i>{s.label}</strong>
            <span className="tfMeta">{meta}</span>
            <span className="tfSource" title={data?.title}>{data?.title ?? (s.id === 'regression' ? '条件分支' : '')}</span>
            {data && <span className="tfDrill" aria-hidden="true">›</span>}
          </button>
        })}
      </div>
      <div className="tfNote">点击阶段查看协作与输出。每次运行都会生成报告，有新构建时可回归验证。</div>
      <div className="tfStream">
        <div className="tfStreamTitle">
          <strong>{replay ? '回放位置' : '最新动态'}</strong>
          <span>{headline || '等待首个运行节点'}</span>
        </div>
        {recent.map(({ n, part }) => <button key={part.runId + '/' + n.first.activity_id} type="button"
          aria-label={'打开节点 ' + n.first.label} data-tone={tone(n.state)}
          onClick={() => choose({ stage: n.stage, node: n.first.activity_id, runId: part.runId })}>
          <b>{n.first.label}</b><span>{n.last.text || '等待输出'}</span><small>{n.state}</small>
        </button>)}
      </div>
    </div>
  </section>
}

export function TestFlow({ cycle, events, cursor, replay, choice, choose, browser, output }: Props) {
  const [expanded, expand] = useState(false)
  const [activity, selectActivity] = useState('')
  const flow = useMemo(() => projectFlow(events, cycle, cursor, !replay), [events, cycle, cursor, replay])
  const stage = flow.stages.find(s => s.id === choice?.stage)
  const part = stage?.list.find(p => p.runId === choice?.runId) ?? stage?.part
  const members = part?.nodes
  const active = flow.runs.get(flow.lastRun)
  if (expanded && active) return <section className="tfDetail" aria-label="本轮全部节点">
    <div className="tfBar">
      <button type="button" onClick={() => expand(false)}><i aria-hidden="true">arrow_back</i>返回全流程</button>
      <strong>本轮全部节点</strong><small>{flow.title}</small>
    </div>
    <div className="tfSplit">
      <DependencyGraph events={active} replay={replay} selected={activity} onSelect={selectActivity} />
      <section className="tfOutput" aria-label="节点实时记录">
        {output(active, active.some(e => e.activity_id === activity) ? activity : active.at(-1)!.activity_id)}
      </section>
    </div>
  </section>
  if (!stage || !choice) return <Overview cycle={cycle} flow={flow} replay={replay} choose={choose}
    expand={() => expand(true)} />

  const run = part ? flow.runs.get(part.runId)! : []
  const history = replay || part?.runId !== flow.lastRun || part?.runId !== cycle.runs.at(-1)?.id
  const pinned = choice.node && (choice.node === part?.runId || members?.has(choice.node))
  const selected = pinned ? choice.node : part?.latest.first.activity_id
  const hasPath = part?.events.some(e => e.role === 'browser') ||
    ((stage.id === 'execution' || stage.id === 'regression') && supportsBrowser(cycle))
  const path = hasPath && choice.path
  const select = (node: string) => choose({ ...choice, runId: part?.runId, node })
  const status = part && part !== stage.part ? part.state : stage.state
  return <section className="tfDetail" aria-label="阶段详情">
    <div className="tfBar">
      <button type="button" onClick={() => choose()}><i aria-hidden="true">arrow_back</i>返回全流程</button>
      <select aria-label="选择阶段" value={stage.id} onChange={e => {
        const next = flow.stages.find(s => s.id === e.target.value)
        if (next) choose({ stage: next.id })
      }}>
        {flow.stages.map((s, i) => <option key={s.id} value={s.id}>{step(i)} · {s.label}</option>)}
      </select>
      <span className="tfStatus" data-tone={tone(status)}>{status}</span>
      {stage.list.length > 1 || (!part && stage.list.length > 0)
        ? <select aria-label="选择阶段运行记录" value={part?.runId ?? ''}
          onChange={e => choose({ stage: stage.id, runId: e.target.value, path: choice.path })}>
          {!stage.part && <option value="">当前运行 · 尚无记录</option>}
          {stage.list.map(p => <option key={p.runId} value={p.runId}>{p.title}</option>)}
        </select> : <small>{part?.title}</small>}
      <div className="tfTabs" role="group" aria-label="阶段视图">
        <button type="button" aria-pressed={!path} onClick={() => choose({ ...choice, path: false })}>协作图</button>
        {hasPath && <button type="button" aria-pressed={!!path}
          onClick={() => choose({ ...choice, path: true })}>探索路径</button>}
      </div>
    </div>
    {part && selected ? <div className="tfSplit">
      {path ? <div className="tfPath" key={part.runId}>
        <ExplorationPath events={part.events} replay={history} onSelect={select}
          onFollow={() => choose({ ...choice, node: undefined })} onFocus={focus => browser(part.runId, focus)} />
      </div> : <DependencyGraph key={stage.id + part.runId} events={run} members={members} selected={selected}
        replay={history} onSelect={select} />}
      <section className="tfOutput" aria-label="节点实时记录">
        <div className="tfOutputTitle"><strong>{history ? '节点回放' : '实时输出'}</strong>
          {pinned ? <button type="button" onClick={() => choose({ ...choice, node: undefined })}>
            跟随阶段最新</button> : <small>跟随阶段最新</small>}
        </div>
        {output(run, selected)}
      </section>
    </div> : <div className="nmEmpty">
      <h3>{stage.label} · {stage.hint}</h3>
      <p>{status === '沿用用例' ? '本周期使用已确认用例，未委托此阶段。'
        : status === '复用历史' ? '本次沿用历史用例，未单独生成。'
        : replay ? '回放位置尚无本阶段记录。' : '本阶段暂无记录，开始后将在这里显示。'}</p>
    </div>}
  </section>
}
