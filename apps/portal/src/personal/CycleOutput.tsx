import { lazy, Suspense, useEffect, useState } from 'react'
import { readOutput } from './api'
import { runLabels, type Cycle } from './cycles'
import { followOutput, type OutputEvent } from './nodeOutput'

const NodeMonitor = lazy(() => import('./NodeMonitor').then(module => ({ default: module.NodeMonitor })))

// Keep the reader mounted across status changes, operator actions and builds.
// Closing the monitor cancels only this read. No cycle command is sent.
function CycleWatch({ cycle, onClose }: { cycle: Cycle; onClose: () => void }) {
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

  return <Suspense fallback={<small>正在打开周期节点记录…</small>}>
    <NodeMonitor events={events} currentTurn={cycle.runs.at(-1)?.id ?? ''} cycleRuns={cycle.runs}
      connection={connection} canStart={false} onClose={onClose} />
  </Suspense>
}

export function CycleOutput({ cycle }: { cycle: Cycle }) {
  const [opened, setOpened] = useState<string>()
  const latest = cycle.runs.at(-1)
  const active = cycle.status === 'queued' || cycle.status === 'running'
  return <div className="taskAction">
    <span>{latest ? runLabels[latest.kind] + ' · ' + latest.build + ' · 共 ' + cycle.runs.length + ' 次运行'
      : '等待首个运行节点'}</span>
    <button type="button" aria-haspopup="dialog" onClick={() => setOpened(cycle.id)}>
      {active ? '查看实时输出' : '查看节点回放'}
    </button>
    {opened === cycle.id && <CycleWatch key={cycle.id} cycle={cycle} onClose={() => setOpened(undefined)} />}
  </div>
}
