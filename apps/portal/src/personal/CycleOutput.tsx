import { lazy, Suspense, useEffect, useState } from 'react'
import { readOutput } from './api'
import { runLabels, supportsBrowser, type Cycle } from './cycles'
import { CycleBrowser } from './CycleBrowser'
import type { BrowserTarget } from './browserTracks'
import { followOutput, type OutputEvent } from './nodeOutput'
import { latestActivities } from './delegation'
import { PlanningBatches } from './PlanningBatches'
import { useModelLogs } from './useModelLogs'

const NodeMonitor = lazy(() => import('./NodeMonitor').then(module => ({ default: module.NodeMonitor })))

type Props = { cycle: Cycle; target?: BrowserTarget }
type ActivityTarget = { activityId: string }
export type OutputTarget = BrowserTarget | ActivityTarget
type Mode = 'browser' | 'output' | ActivityTarget
const labels: Record<string, string> = {
  'activity.completed': '已完成', 'activity.started': '进行中', 'activity.failed': '失败',
  'activity.unknown': '待核实', 'activity.blocked': '已阻塞', 'activity.waiting': '等待中',
  'activity.pending': '待开始', 'activity.stopped': '已停止',
}

// One read-only subscription shared by the inline view and the full monitor.
// Neither closing a view nor replaying a run can issue execution commands.
function CycleWatch({ cycle, mode, target, onClose }: Props & { mode?: Mode; onClose: () => void }) {
  const [events, setEvents] = useState<OutputEvent[]>([])
  const [connection, setConnection] = useState('正在同步')
  const id = cycle.id
  useEffect(() => {
    const control = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    let pending: OutputEvent[] = []
    function flush() {
      timer = undefined
      if (control.signal.aborted || !pending.length) return
      const batch = pending
      pending = []
      setEvents(previous => previous.concat(batch))
    }
    void followOutput({
      id, source: 'cycles', active: true, watch: true, after: 0, signal: control.signal,
      read: readOutput, status: setConnection,
      receive(rows) {
        pending.push(...rows)
        timer ??= setTimeout(flush, 60)
      },
    }).then(flush)
    return () => {
      control.abort()
      clearTimeout(timer)
    }
  }, [id])

  const latest = cycle.runs.at(-1)?.id ?? ''
  if (!mode && !supportsBrowser(cycle)) {
    const activities = latestActivities(events, latest)
    return <section className="dgActivity" aria-label="协作动态">
      <small>协作动态 · {connection}</small>
      {activities.map(([id, node]) => <div key={id} data-state={node.state}>
        <strong title={node.label}>{node.label}</strong>
        <span title={node.detail}>{node.detail}</span>
        <small>{labels[node.state] ?? '更新中'}</small>
      </div>)}
    </section>
  }
  if (!mode) return <CycleBrowser key={latest} compact events={events} runId={latest} connection={connection} />
  return <Suspense fallback={<small>正在打开周期节点记录…</small>}>
    <NodeMonitor events={events} currentTurn={latest} cycleRuns={cycle.runs}
      initialActivityId={typeof mode === 'object' ? mode.activityId : undefined}
      cycleBrowser={supportsBrowser(cycle) ? { initial: mode === 'browser', target } : undefined}
      connection={connection} canStart={false} onClose={onClose} />
  </Suspense>
}

export function CycleOutput({ cycle, target }: { cycle: Cycle; target?: OutputTarget }) {
  const openLogs = useModelLogs()
  const [opened, open] = useState<Mode>()
  const [dismissed, dismiss] = useState<OutputTarget>()
  const latest = cycle.runs.at(-1)
  const active = cycle.status === 'queued' || cycle.status === 'running'
  const browser = supportsBrowser(cycle)
  const focus = target !== dismissed ? target : undefined
  const frame = focus && 'runId' in focus ? focus : undefined
  const mode = focus && 'activityId' in focus ? focus : frame ? 'browser' : opened
  return <>
    {cycle.delegation?.planning_batches && <PlanningBatches key={'planning-' + cycle.id}
      batches={cycle.delegation.planning_batches} planning={cycle.delegation.stage === 'planning'}
      inspect={activityId => open({ activityId })} />}
    <div className="taskAction">
      <span>{latest ? runLabels[latest.kind] + ' · ' + latest.build + ' · 共 ' + cycle.runs.length + ' 次运行'
        : '等待首个运行节点'}</span>
      {browser && <button type="button" aria-haspopup="dialog" onClick={() => open('browser')}>查看浏览器</button>}
      <button type="button" aria-haspopup="dialog" onClick={() => openLogs({ task_id: cycle.id, label: '本周期' })}>模型日志</button>
      <button type="button" aria-haspopup="dialog" onClick={() => open('output')}>
        {active ? '查看实时输出' : '查看节点回放'}
      </button>
    </div>
    {(mode || (active && (browser || cycle.delegation))) && <CycleWatch key={cycle.id} cycle={cycle} mode={mode} target={frame}
      onClose={() => { dismiss(target); open(undefined) }} />}
  </>
}
