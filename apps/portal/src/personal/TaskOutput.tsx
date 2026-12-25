import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { readOutput } from './api'
import { followOutput, type OutputEvent } from './nodeOutput'
import { taskPending, type TaskDetail } from './tasks'
import { useModelLogs } from './useModelLogs'

const NodeMonitor = lazy(() => import('./NodeMonitor').then(module => ({ default: module.NodeMonitor })))

function summary(events: OutputEvent[], turn: string, active: boolean) {
  const last = events.findLast(e => e.turn_id === turn && e.role === 'controller' && e.kind === 'activity.started')
  if (last?.turn_id !== turn) return active ? '等待本轮开始' : '历史节点记录'
  const nodes = new Map<string, OutputEvent>()
  for (let i = events.length - 1; i >= 0; i--) {
    const row = events[i]
    if (row.seq < last.seq) break
    if (row.run_id !== last.run_id || row.turn_id !== turn || row.kind === 'activity.dependencies') continue
    if (row.kind.startsWith('activity.') && !nodes.has(row.activity_id)) nodes.set(row.activity_id, row)
  }
  const running = [...nodes.values()].filter(row => row.kind === 'activity.started')
  if (active && running.length) {
    const label = running.find(row => row.parent_activity_id)?.label ?? running[0].label
    return label + ' · ' + running.length + ' 个节点进行中'
  }
  return '本轮 ' + nodes.size + ' 个节点'
}

export function TaskOutput({ task }: { task: TaskDetail }) {
  const openLogs = useModelLogs()
  const [events, setEvents] = useState<OutputEvent[]>([])
  const [open, setOpen] = useState(false)
  const [connection, setConnection] = useState('正在同步')
  const cursor = useRef(0)
  const { id, turn_id, revision } = task
  const active = taskPending(task.status)

  useEffect(() => {
    const control = new AbortController()
    let pending: OutputEvent[] = []
    let timer: ReturnType<typeof setTimeout> | undefined
    function flush() {
      timer = undefined
      if (!pending.length || control.signal.aborted) return
      const batch = pending
      pending = []
      cursor.current = batch.at(-1)!.seq
      setEvents(previous => previous.concat(batch))
    }
    void followOutput({
      id, active, watch: open, after: cursor.current, signal: control.signal, read: readOutput, status: setConnection,
      receive(rows) {
        pending.push(...rows)
        timer ??= setTimeout(flush, 60)
      },
    }).then(flush)
    return () => {
      control.abort()
      clearTimeout(timer)
    }
    // A retry can finish between two polls without changing the task status.
  }, [id, turn_id, active, revision, open])

  const interrupted = connection.startsWith('连接中断')
  if (!open && !active && !events.length && !interrupted) return null
  return <div className="taskAction">
    <span>{interrupted ? connection : summary(events, turn_id, active)}</span>
    <button type="button" aria-haspopup="dialog" onClick={() => openLogs({ task_id: id, label: '本次对话' })}>模型日志</button>
    <button type="button" aria-haspopup="dialog" onClick={() => setOpen(true)}>
      {active ? '查看实时输出' : '查看节点回放'}
    </button>
    {open && <Suspense fallback={<small>正在打开节点记录…</small>}>
      <NodeMonitor events={events} currentTurn={turn_id} connection={connection}
        canStart={task.status === 'ready' || task.status === 'running'} onClose={() => setOpen(false)} />
    </Suspense>}
  </div>
}
