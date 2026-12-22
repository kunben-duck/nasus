import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { activityRole, cycleRoles, type OutputEvent } from './nodeOutput'
import './dependency-graph.css'

type Props = {
  events: OutputEvent[]; replay: boolean; onSelect: (activityId: string) => void
  members?: Pick<ReadonlySet<string>, 'has'>; selected?: string
}
type Activity = {
  id: string; number: number; first: OutputEvent; started: number; ended?: number; status: string
  action: string; requires: Set<string>; products: Set<string>; notices: number; frames: number
  parallel: boolean; layer: number; x: number; y: number
}
type Link = { from: Activity; to: Activity; dependency: boolean }
const names: Record<string, string> = {
  ...cycleRoles, controller: '主控', analyst: '分析员', generator: '用例生成', tool: '工具', task: '任务',
  script: '脚本开发', reviewer: '复核', browser: '浏览器',
}
const states: Record<string, string> = {
  'activity.started': '进行中', 'activity.completed': '已完成', 'activity.failed': '失败',
  'activity.unknown': '结果未知', 'activity.stopped': '已停止', 'activity.waiting': '等待中',
  'activity.blocked': '已阻塞', 'activity.pending': '待开始',
}
const cardWidth = 242, cardHeight = 148, gap = 72, margin = 22
const time = (s: string) => Date.parse(s.replace(' ', 'T') + (/^[\d-]+[ T][\d:.]+$/.test(s) ? 'Z' : ''))
const failed = (n: Activity) => n.status === '失败' || n.status === '结果未知'
function duration(ms: number) {
  if (!Number.isFinite(ms) || ms < 0) return '—'
  if (ms < 1000) return ms + ' 毫秒'
  if (ms < 60000) return Math.floor(ms / 1000) + ' 秒'
  return Math.floor(ms / 60000) + ' 分 ' + Math.floor(ms / 1000) % 60 + ' 秒'
}

function metadata(detail: string) {
  try { return JSON.parse(detail) ?? {} } catch { return {} }
}

// Fold only events up to the playback cursor. A delegation link describes ownership,
// never an implicit completion requirement on a still-running parent.
function layout(events: OutputEvent[], members?: Pick<ReadonlySet<string>, 'has'>) {
  const byId = new Map<string, Activity>()
  const running = new Map<string, Set<Activity>>()
  for (const e of events) {
    const id = e.activity_id
    let n = byId.get(id)
    if (!n) {
      n = { id, number: byId.size + 1, first: e, started: time(e.created_at), status: '待开始',
        action: '', requires: new Set(), products: new Set(), notices: 0, frames: 0,
        parallel: false, layer: 0, x: 0, y: 0 }
      byId.set(id, n)
    }
    const status = states[e.kind]
    if (status) {
      n.status = status
      const key = n.first.parent_activity_id ?? ''
      if (status === '进行中') {
        n.started = time(e.created_at)
        n.ended = undefined
        // Siblings are parallel only when their active intervals actually overlap.
        const peers = running.get(key) ?? new Set<Activity>()
        for (const peer of peers) if (n !== peer) peer.parallel = n.parallel = true
        peers.add(n)
        running.set(key, peers)
      } else {
        n.ended = time(e.created_at)
        running.get(key)?.delete(n)
      }
    }
    if (e.kind === 'activity.dependencies') {
      const deps = metadata(e.detail).requires
      if (Array.isArray(deps)) for (const d of deps) if (typeof d === 'string' && d) n.requires.add(d)
      continue
    }
    if (e.kind === 'case.updated' || e.kind === 'script.updated') {
      const key = metadata(e.detail).id
      n.products.add(e.kind + '/' + (typeof key === 'string' && key || e.item_id || e.seq))
    } else if (['artifact.updated', 'issue.updated', 'report.created'].includes(e.kind)) n.notices++
    else if (e.kind === 'browser.frame') n.frames++
    if (e.kind === 'output.delta') n.action = '正在生成正文'
    else if (e.text && !(status === '已完成' && n.action && ['已完成', '本轮已完成', '已归档本轮报告'].includes(e.text))) {
      n.action = e.text
    }
  }
  // Keep the run's original numbering and predecessor states. Only arrange
  // the selected stage and its real controller on the reduced canvas.
  const nodes = [...byId.values()].filter(n => !members || members.has(n.id) || n.id === n.first.run_id)
  const included = new Set(nodes)
  const links: Link[] = []
  const successors = new Map<Activity, Activity[]>()
  const incoming = new Map<Activity, number>()
  for (const n of nodes) {
    const sources = new Set(n.requires)
    if (n.first.parent_activity_id) sources.add(n.first.parent_activity_id)
    for (const id of sources) {
      const from = byId.get(id)
      if (!from || from === n || !included.has(from)) continue
      links.push({ from, to: n, dependency: n.requires.has(id) })
      const next = successors.get(from) ?? []
      next.push(n)
      successors.set(from, next)
      incoming.set(n, (incoming.get(n) ?? 0) + 1)
    }
  }

  // A join belongs after its deepest predecessor, independent of event interleaving.
  const ready = nodes.filter(n => !incoming.has(n))
  for (const n of ready) {
    for (const child of successors.get(n) ?? []) {
      child.layer = Math.max(child.layer, n.layer + 1)
      const remaining = incoming.get(child)! - 1
      incoming.set(child, remaining)
      if (!remaining) ready.push(child)
    }
  }
  const layers: Activity[][] = []
  for (const n of nodes) {
    if (incoming.get(n)) {
      n.status = '已阻塞'
      n.action = '检测到循环依赖'
      n.layer = 0
    }
    const unmet = [...n.requires].filter(id => byId.get(id)?.status !== '已完成')
    // Failure triage and report generation can start after a failed test.
    // A real start or wait signal takes precedence over inferred readiness.
    if (unmet.length && n.status === '待开始') {
      n.status = '已阻塞'
      n.action = '等待 ' + unmet.map(id => byId.get(id)?.first.label ?? '前置记录').join('、')
    }
    ;(layers[n.layer] ??= []).push(n)
  }
  const rows = layers.reduce((max, items) => Math.max(max, items.length), 1)
  const pitch = cardHeight + 24
  layers.forEach((items, index) => items.forEach((n, row) => {
    n.x = margin + (cardWidth + gap) * index
    n.y = margin + 24 + (row + Math.min(1, (rows - items.length) / 2)) * pitch
  }))
  return { nodes, byId, links, width: layers.length * (cardWidth + gap) - gap + margin * 2,
    height: rows * pitch + margin * 2 }
}

function path({ from, to, dependency }: Link) {
  const x = from.x + cardWidth, y = from.y + cardHeight / 2
  const endX = to.x - 5, endY = to.y + cardHeight / 2
  if (to.layer === from.layer + 1) {
    return `M${x} ${y} C${x + 38} ${y},${endX - 38} ${endY},${endX} ${endY}`
  }
  // Route long connections above intervening columns, never through a card.
  return `M${x} ${y} h20 V${dependency ? 15 : 29} H${endX - 15} V${endY} H${endX}`
}

export function DependencyGraph({ events, replay, onSelect, members, selected }: Props) {
  const graph = useMemo(() => layout(events, members), [events, members])
  const marker = useId()
  const canvas = useRef<HTMLDivElement>(null)
  const [focus, setFocus] = useState('')
  const [now, setNow] = useState(Date.now)
  const { nodes, links, byId } = graph
  const active = nodes.filter(n => n.status === '进行中')
  const issues = nodes.filter(n => failed(n) || n.status === '已阻塞')
  const ticking = !replay && active.length > 0
  const selectedIndex = selected && byId.get(selected)?.number
  useEffect(() => {
    if (selectedIndex) canvas.current?.querySelector(`[data-index="${selectedIndex}"]`)
      ?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [selectedIndex])
  useEffect(() => {
    if (!ticking) return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [ticking])
  const last = events.at(-1)
  if (!last) return <div className="nmEmpty">当前暂无节点记录</div>
  const cursor = replay ? time(last.created_at) : Math.max(now, time(last.created_at))

  function locate(items: Activity[]) {
    const next = items[(items.findIndex(n => n.id === focus) + 1) % items.length]
    const el = canvas.current?.querySelector<HTMLButtonElement>(`[data-index="${next.number}"]`)
    el?.focus({ preventScroll: true })
    el?.scrollIntoView({ block: 'nearest', inline: 'center' })
  }

  return <section className="dgView" aria-label="工作流依赖图">
    <div className="dgBar">
      <strong>节点 {nodes.length}</strong>
      <span className="dgLegend">委派</span>
      <span className="dgLegend dgExplicit">前置依赖</span>
      <span className="dgHint">选择节点查看输出</span>
      {!!active.length && <button type="button" onClick={() => locate(active)}>定位进行中 · {active.length}</button>}
      {!!issues.length && <button type="button" className="dgIssue" onClick={() => locate(issues)}>
        定位异常 · {issues.length}</button>}
    </div>
    <div ref={canvas} className="dgViewport" tabIndex={0} aria-label="可滚动的节点图">
      <div className="dgCanvas" style={{ width: graph.width, height: graph.height }}>
        <svg width={graph.width} height={graph.height} aria-hidden="true">
          <defs>{['origin', 'required'].map(k => <marker key={k} id={marker + k}
            markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto" className={k}>
            <path d="M0 0L6 3L0 6Z" />
          </marker>)}</defs>
          {links.map(link => <path key={link.from.number + '/' + link.to.number} d={path(link)}
            className={link.dependency ? 'required' : 'origin'}
            opacity={focus && byId.has(focus) && focus !== link.from.id && focus !== link.to.id ? .2 : 1}
            markerEnd={'url(#' + marker + (link.dependency ? 'required' : 'origin') + ')'} />)}
        </svg>
        {nodes.map(n => {
          const upstream = [...n.requires].map(id => byId.get(id)?.number ?? '?')
          const parent = byId.get(n.first.parent_activity_id ?? '')
          const relation = upstream.length > 1 ? '汇合' : '依赖'
          const count = n.products.size || n.notices
          const external = members && [...n.requires].some(id => !members.has(id) && byId.has(id))
          const summary = [n.parallel && '并行', upstream.length && (external ? '跨阶段' : '') + relation + ' #' + upstream.join('、#')]
            .filter(Boolean).join(' · ')
          return <button type="button" key={n.id} data-index={n.number} className="dgCard"
            data-state={n.status} aria-pressed={selected != null ? selected === n.id : undefined}
            style={{ left: n.x, top: n.y, width: cardWidth, height: cardHeight }}
            onFocus={() => setFocus(n.id)} onMouseEnter={() => setFocus(n.id)} onClick={() => onSelect(n.id)}>
            <span className="dgMeta"><span>#{n.number} · {activityRole(n.first.role, parent?.first.role, names)}</span>
              <span className="nmBadge" data-state={n.status}>{n.status}</span></span>
            <strong title={n.first.label}>{n.first.label}</strong>
            <span className="dgAction" title={n.action}>{n.action || '等待进度更新'}</span>
            <span className="dgRelation" title={summary}>{summary || '　'}</span>
            <span className="dgMeta"><span>{duration((n.ended ?? cursor) - n.started)}</span>
              {!!count && <span>产物 {count}</span>}{!!n.frames && <span>画面 {n.frames}</span>}
              <i aria-hidden="true">arrow_forward</i></span>
          </button>
        })}
      </div>
    </div>
  </section>
}
