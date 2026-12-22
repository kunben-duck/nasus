import { useMemo, useRef, useState } from 'react'
import {
  browserSelection, browserTracks, exploreLabels, isAdjustment,
  type BrowserFocus, type BrowserFrame, type BrowserTrack,
} from './browserTracks'
import type { OutputEvent } from './nodeOutput'
import './exploration-path.css'

type Actions = { onFocus: (focus: BrowserFocus) => void; onSelect: (id: string) => void }
type Decision = BrowserTrack['decisions'][number]
type Point = { key: number; event: Decision | BrowserFrame; count: number }
const phases = { before: '操作前', live: '操作中', after: '操作后' }
const results = { info: '', passed: '通过', failed: '失败', unverified: '未验证' }

// Frame numbers are local to an activity. Only the event cursor gives the
// actual order of observations, intermediate captures and user-facing actions.
function pathOf(track: BrowserTrack) {
  const points: Point[] = []
  let index = 0
  function through(seq: number) {
    while (index < track.decisions.length && track.decisions[index].seq < seq) {
      const decision = track.decisions[index++]
      points.push({ key: decision.seq, event: decision, count: 1 })
    }
  }
  for (const frame of track.frames) {
    through(frame.seq)
    const last = points.at(-1)
    // A long wait may emit hundreds of captures. Group only adjacent,
    // interchangeable progress frames; the browser still has every frame.
    if (frame.phase === 'live' && frame.result === 'info' && last && 'index' in last.event &&
        last.event.phase === 'live' && last.event.result === 'info' && last.event.step === frame.step &&
        last.event.action === frame.action && last.event.assertion === frame.assertion &&
        !!last.event.image === !!frame.image && last.event.note === frame.note) {
      last.event = frame
      last.count++
    } else points.push({ key: frame.seq, event: frame, count: 1 })
  }
  through(Infinity)
  return points
}

function PathPoint({ point, first, id, onFocus, onSelect }: Actions & { point: Point; first: boolean; id: string }) {
  const { event } = point
  const decision = 'node' in event ? event : undefined
  const frame = 'index' in event ? event : undefined
  const title = 'node' in event ? exploreLabels[event.phase] : phases[event.phase]
  const target = decision ? decision.label || decision.target : frame?.action
  const status = decision && isAdjustment(decision) ? 'adjust' : event.phase === 'stop' ? 'stop' : frame?.result
  return <li className="epPoint" data-seq={event.seq} data-phase={event.phase} data-result={status}
    tabIndex={-1}>
    {first && <span className="epStep">步骤 {event.step}</span>}
    <div className="epCard">
      <div className="epCaption">
        <strong>{title}</strong>
        <span>{target}</span>
        {frame && frame.result !== 'info' && <b>{results[frame.result]}</b>}
      </div>
      {decision?.text && <div className="epNote">{decision.text}</div>}
      {frame?.assertion && <div className="epNote">{frame.assertion}</div>}
      <div className="epLinks">
        {frame && <small>{point.count > 1 && point.count + ' 帧 · '}
          第 {frame.index} 帧{!frame.image && ' · 无截图'}</small>}
        <button type="button" onClick={() => onSelect(decision?.node ?? id)}>节点输出</button>
        <button type="button" onClick={() => onFocus(decision ? { decision: event.seq } : { seq: event.seq })}>
          {decision ? '查看决策' : frame?.image ? '查看画面' : '查看记录'}
        </button>
      </div>
    </div>
  </li>
}

export function ExplorationPath({ events, replay, onFocus, onSelect, onFollow }: Actions & {
  events: OutputEvent[]; replay: boolean; onFollow?: () => void
}) {
  const tracks = useMemo(() => browserTracks(events, events[0]?.run_id), [events])
  const [pinned, pin] = useState('')
  const list = useRef<HTMLOListElement>(null)
  const selected = tracks.find(t => t.id === pinned)
  const track = selected ?? browserSelection(tracks).track
  const points = track ? pathOf(track) : []
  const latest = points.at(-1)?.event
  const route = track?.decisions.filter(d => d.phase === 'navigate' || isAdjustment(d) || d.phase === 'stop') ?? []
  function locate(seq: number) {
    const node = list.current?.querySelector<HTMLElement>(`[data-seq="${seq}"]`)
    node?.focus({ preventScroll: true })
    node?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }
  return <section className="epPath" aria-label="浏览器探索路径图">
    {!!tracks.length && <div className="epControls">
      <select aria-label="选择探索用例" value={selected?.id ?? ''} onChange={e => {
        const id = e.target.value
        pin(id)
        if (id) onSelect(id)
        else onFollow?.()
      }}>
        <option value="">{replay ? '跟随回放' : '自动跟随'}{!selected && track && ' · ' + track.label}</option>
        {tracks.map((item, i) => <option key={item.id} value={item.id}>
          {i + 1}. {item.label} · {item.status}
        </option>)}
      </select>
      {track && <>
        <small>{track.status} · {track.decisions.length} 次决策 · {track.frames.length} 帧</small>
        {latest && <button type="button" onClick={() => locate(latest.seq)}>
          {replay ? '定位回放位置' : '定位最新'}
        </button>}
      </>}
    </div>}
    {track && points.length ? <>
      {!!route.length && <div className="epRoute" role="group" aria-label="入口与路径调整">
        {route.map(item => <button key={item.seq} type="button" data-phase={item.phase}
          title={item.text} onClick={() => locate(item.seq)}>
          {item.phase === 'navigate' ? item.label || item.text : exploreLabels[item.phase]}
        </button>)}
      </div>}
      <ol className="epFlow" ref={list} aria-label="探索决策与操作顺序">
        {points.map((point, index) => {
          const first = points[index - 1]?.event.step !== point.event.step
          return <PathPoint key={point.key} point={point} first={first} id={track.id}
            onFocus={onFocus} onSelect={onSelect} />
        })}
      </ol>
    </> : <div className="nmEmpty">{replay ? '回放至此尚无浏览器探索或操作记录'
        : track?.status === '进行中' ? '等待浏览器探索或操作记录' : '当前阶段暂无浏览器探索或操作记录'}</div>}
  </section>
}
