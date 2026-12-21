import { useEffect, useMemo, useRef, useState } from 'react'
import { readOutput } from './api'
import { browserSelection, browserTracks, exploreLabels, isAdjustment, type BrowserFocus, type BrowserFrame } from './browserTracks'
import type { OutputEvent } from './nodeOutput'
import './cycle-browser.css'

const labels = { info: '操作', passed: '通过', failed: '失败', unverified: '未验证' }
const phases = { before: '操作前', live: '操作中', after: '操作后' }
const clock = new Intl.DateTimeFormat('zh-CN', { hour12: false, timeStyle: 'medium' })
function time(stamp: string) {
  const at = Date.parse(stamp)
  return Number.isFinite(at) ? clock.format(at) : ''
}

// Fetch just the displayed frame with the local session header. A new case
// remounts the image. A manual seek never shows the previous frame while loading.
function Screenshot({ path, action, held }: { path: string; action: string; held: boolean }) {
  const [loaded, load] = useState<{ path: string; url: string }>()
  const [failed, fail] = useState('')
  const [attempt, retry] = useState(0)
  useEffect(() => {
    const abort = new AbortController()
    void readOutput(path, abort.signal).then(async res => {
      const blob = await res.blob()
      if (abort.signal.aborted) return
      if (blob.type !== 'image/jpeg' && blob.type !== 'image/png') throw new Error()
      const url = URL.createObjectURL(blob)
      const image = new Image()
      image.src = url
      try {
        await image.decode()
      } catch {
        URL.revokeObjectURL(url)
        throw new Error()
      }
      if (abort.signal.aborted) URL.revokeObjectURL(url)
      else load({ path, url })
    }).catch(() => { if (!abort.signal.aborted) fail(path) })
    return () => abort.abort()
  }, [path, attempt])
  useEffect(() => () => { if (loaded) URL.revokeObjectURL(loaded.url) }, [loaded])
  if (failed === path) return <button type="button" onClick={() => { fail(''); retry(n => n + 1) }}>画面读取失败，重试</button>
  if (!loaded || (held && path !== loaded.path)) return <small>正在读取画面…</small>
  return <>
    <img src={loaded.url} alt={action + '的浏览器画面'} />
    {path !== loaded.path && <span className="cbLoading">更新中</span>}
  </>
}

type Props = {
  events: OutputEvent[]; runId: string; focus?: BrowserFocus; replay?: boolean
  onSelect?: (id: string) => void; compact?: boolean; connection?: string
}

export function CycleBrowser({ events, runId, focus, replay, onSelect, compact, connection }: Props) {
  const tracks = useMemo(() => browserTracks(events, runId), [events, runId])
  const [pin, setPin] = useState<BrowserFocus | undefined>(focus)
  const [showSteps, setSteps] = useState(false)
  const { track, current, cursor: decisionCursor } = browserSelection(tracks, pin)
  const held = !!pin && !('node' in pin)
  const frames = track?.frames ?? []
  const offset = current ? frames.indexOf(current) : -1
  const steps = track ? [...track.steps.values()] : []
  const decisions = track?.decisions ?? []
  const showPath = !!decisions.length && !showSteps
  const cursor = decisionCursor ?? (held ? current?.seq ?? 0 : Infinity)
  const prefix = decisions.filter(d => d.seq <= cursor)
  const latest = prefix.at(-1)
  const trail = prefix.filter(d => d.phase === 'navigate' && d.label).map(d => d.label)
  const adjustments = decisions.filter(isAdjustment)
  const all = tracks.flatMap(t => [...t.steps.values()])
  const active = tracks.filter(t => t.status === '进行中')
  const rail = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const panel = rail.current
    const row = panel?.querySelector<HTMLElement>('button[aria-pressed=true]')
    if (!panel || !row) return
    const reveal = () => {
      if (row.offsetTop < panel.scrollTop || row.offsetTop + row.offsetHeight > panel.scrollTop + panel.clientHeight) {
        panel.scrollTop = row.offsetTop - panel.clientHeight / 2 + row.offsetHeight / 2
      }
    }
    reveal()
    const observer = new ResizeObserver(reveal)
    observer.observe(panel)
    observer.observe(row)
    return () => observer.disconnect()
  }, [track?.id, current?.step, showPath, latest?.seq])

  function seek(frame: BrowserFrame) { setPin({ seq: frame.seq }) }
  function locateAdjustment() {
    const next = adjustments.find(d => d.seq > cursor) ?? adjustments[0]
    if (!next) return
    setSteps(false)
    setPin({ decision: next.seq })
  }
  function locate(result: 'failed' | 'unverified') {
    const problems = all.filter(f => f.result === result)
    const index = current ? problems.indexOf(current) : -1
    if (problems.length) seek(problems[(index + 1) % problems.length])
  }
  // The first planning node may still be streaming before a browser is started.
  const planning = !track && !pin && events.findLast(e => e.run_id === runId && e.role === 'analyst')
  const stage = <div className="cbStage">
    {current?.image
      ? <Screenshot key={track?.id} held={held} path={current.image} action={current.action} />
      : <div className="cbNoImage">
          <i aria-hidden="true">web</i>
          <strong>{current ? current.note || '该帧未保存截图' : held ? '该步骤暂无浏览器画面'
            : planning ? planning.label
            : track?.status === '进行中' || (compact && !track) ? '等待浏览器画面' : '本次运行暂无浏览器画面'}</strong>
          {planning && <small>{planning.text}</small>}
          {!held && !current && track?.summary && <small>{track.summary}</small>}
        </div>}
  </div>
  const picker = <div className="cbPick">
    <select value={pin ? track?.id ?? '' : ''} aria-label="选择浏览器用例"
      onChange={e => setPin(e.target.value ? { node: e.target.value } : undefined)}>
      <option value="">自动跟随{!pin && track ? ' · ' + track.label : ''}</option>
      {tracks.map(t => <option key={t.id} value={t.id}>{t.label} · {t.status}</option>)}
    </select>
    <small>{active.length} 项进行中 · 共 {tracks.length} 项</small>
  </div>
  const caption = current && <div className="cbCaption">
    <div>
      <span className="cbResult" data-result={current.result}>{labels[current.result]}</span>
      <strong>步骤 {current.step} · {current.action}</strong>
    </div>
    {current.assertion && <p>{current.assertion}</p>}
    <small>{phases[current.phase]} · {time(current.time)} · 第 {current.index} 帧</small>
  </div>
  const progress = latest && <div className="cbProgress" aria-label="探索进度" data-phase={latest.phase}>
    <strong>{exploreLabels[latest.phase]}</strong>
    <span>步骤 {latest.step}{latest.target && ' · ' + latest.target}</span>
    <small>{latest.text}</small>
    {!!trail.length && <small>尝试过的入口 · {trail.join(' / ')}</small>}
  </div>

  if (compact) return <section className="cbInline" aria-label="浏览器实时画面">
    {stage}
    <div className="cbSummary">
      <strong>浏览器实时画面</strong><small>{connection}</small>
      {picker}
      {progress}
      {caption}
    </div>
  </section>
  return <section className="cbViewer" aria-label="浏览器操作过程">
    <div className="cbToolbar">
      {picker}
      {!!adjustments.length && <button type="button" onClick={locateAdjustment}
        title="逐项查看调整原因及当时画面">定位调整 · {adjustments.length}</button>}
      <button type="button" disabled={!all.some(f => f.result === 'failed')} onClick={() => locate('failed')}>定位失败</button>
      {all.some(f => f.result === 'unverified') && <button type="button" onClick={() => locate('unverified')}>定位未验证</button>}
      <button type="button" aria-pressed={!held} onClick={() => setPin(track ? { node: track.id } : undefined)}>
        {replay ? '跟随回放' : '跟随最新'}
      </button>
    </div>
    <div className="cbFocus">
      {progress}
      {stage}
      <div className="cbSeek">
        <button type="button" aria-label="上一帧" disabled={offset <= 0} onClick={() => seek(frames[offset - 1])}>
          <i aria-hidden="true">chevron_left</i>
        </button>
        <input aria-label="选择浏览器画面" type="range" min={1} max={Math.max(1, frames.length)}
          value={Math.max(1, offset + 1)} disabled={frames.length < 2} onChange={e => seek(frames[Number(e.target.value) - 1])} />
        <button type="button" aria-label="下一帧" disabled={offset + 1 >= frames.length}
          onClick={() => seek(frames[offset + 1])}><i aria-hidden="true">chevron_right</i></button>
        <small>{offset + 1} / {frames.length} 帧</small>
      </div>
      {caption}
    </div>
    <div className="cbHistory">
      <div className="cbHead">
        {decisions.length ? <>
          <button type="button" aria-pressed={showPath} onClick={() => setSteps(false)}>探索路径 · {decisions.length}</button>
          <button type="button" aria-pressed={!showPath} onClick={() => setSteps(true)}>操作步骤 · {steps.length}</button>
        </> : <strong>操作步骤 · {steps.length}</strong>}
        {track && <button type="button" aria-label="查看来源节点" title="查看来源节点"
          onClick={() => onSelect?.(showPath && latest ? latest.node : track.id)}>
          {decisions.length ? <i aria-hidden="true">account_tree</i> : '查看来源节点'}
        </button>}
      </div>
      {showPath ? <div className="cbSteps cbPath" ref={rail} aria-label="浏览器探索路径">
        {decisions.map(d => <button key={d.seq} type="button" aria-pressed={d.seq === latest?.seq}
          data-phase={d.phase} onClick={() => setPin({ decision: d.seq })}>
          <span>{exploreLabels[d.phase]}{d.label && !d.text.includes(d.label) && ' · ' + d.label}</span>
          <small>{d.text}</small>
          <small>步骤 {d.step} · {time(d.time)}{d.count !== undefined && ' · ' + d.count +
            (d.phase === 'memory' ? ' 项历史提示' : ' 项候选')}</small>
        </button>)}
      </div> : <div className="cbSteps" ref={rail} aria-label="浏览器操作步骤">
        {steps.map(frame => <button key={frame.step} type="button" aria-pressed={frame.step === current?.step}
          onClick={() => seek(frame)}>
          <span>{frame.step}. {frame.action}</span>
          <small><span data-result={frame.result}>{labels[frame.result]}</span> · {phases[frame.phase]} · {time(frame.time)}</small>
        </button>)}
        {!steps.length && <small>操作与断言将按执行顺序显示。</small>}
      </div>}
    </div>
  </section>
}
