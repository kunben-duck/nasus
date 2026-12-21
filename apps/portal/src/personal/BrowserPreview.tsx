import { useEffect, useMemo, useRef, useState } from 'react'
import { api, errorText, readOutput } from './api'
import type { OutputEvent } from './nodeOutput'
import './browser-preview.css'

type Source = 'tab' | 'playwright'
type Result = 'info' | 'passed' | 'failed'
type Frame = {
  id: string; index: number; source: Source; action: string; assertion: string
  result: Result; has_image: boolean; seq: number; time: string
}
type Session = { id: string; source: Source }
type Connection = Session & { token?: string; stream?: MediaStream }
type Props = { events: OutputEvent[]; replay: boolean; canStart: boolean; onSelect: (id: string) => void }
const verdict = { info: '操作', passed: '断言通过', failed: '断言失败' }
const time = new Intl.DateTimeFormat('zh-CN', { hour12: false, timeStyle: 'medium' })

function timeline(events: OutputEvent[]) {
  const frames: Frame[] = []
  const closed = new Set<string>()
  let active: Session | undefined
  for (const event of events) {
    if (event.role !== 'browser') continue
    const id = event.activity_id
    if (!/^[\w-]+$/.test(id)) continue
    if (['activity.stopped', 'activity.completed', 'activity.unknown', 'activity.failed'].includes(event.kind)) {
      closed.add(id)
      if (active?.id === id) active = undefined
      continue
    }
    if (event.kind !== 'activity.started' && event.kind !== 'browser.frame') continue
    let data
    try { data = JSON.parse(event.detail) } catch { continue }
    if (data?.id !== id || !['tab', 'playwright'].includes(data.source)) continue
    if (event.kind === 'activity.started') {
      active = { id, source: data.source }
      continue
    }
    if (!Number.isSafeInteger(data.index) || data.index < 1 || typeof data.action !== 'string'
        || !['info', 'passed', 'failed'].includes(data.result)) continue
    const at = Date.parse(event.created_at)
    frames.push({
      id, index: data.index, source: data.source, action: data.action, seq: event.seq,
      assertion: typeof data.assertion === 'string' ? data.assertion : '', result: data.result,
      time: Number.isFinite(at) ? time.format(at) : '', has_image: data.has_image === true,
    })
  }
  return { frames, active, closed }
}

// The same authenticated GET is used for both the current screenshot and replay.
// A new selection unmounts the previous image immediately, even on slow reads.
function Still({ path, action }: { path: string; action: string }) {
  const [src, setSrc] = useState('')
  const [failed, fail] = useState(false)
  const [retry, refresh] = useState(0)
  useEffect(() => {
    const ctrl = new AbortController()
    let url = ''
    void readOutput(path, ctrl.signal).then(response => response.blob()).then(blob => {
      if (ctrl.signal.aborted) return
      if (!['image/jpeg', 'image/png'].includes(blob.type)) throw new Error()
      url = URL.createObjectURL(blob)
      setSrc(url)
    }).catch(() => { if (!ctrl.signal.aborted) fail(true) })
    return () => { ctrl.abort(); if (url) URL.revokeObjectURL(url) }
  }, [path, retry])
  if (failed) return <button type="button" onClick={() => { setSrc(''); fail(false); refresh(n => n + 1) }}>
    截图读取失败，重试</button>
  return src ? <img alt={action + ' 的截图'} src={src} onError={() => fail(true)} /> : <small>正在读取截图…</small>
}

function screenshot(video: HTMLVideoElement | null) {
  if (!video?.videoWidth || !video.videoHeight || video.readyState < 2) throw new Error('正在等待共享画面，请稍后记录。')
  const scale = Math.min(1, 1440 / Math.max(video.videoWidth, video.videoHeight))
  const canvas = document.createElement('canvas')
  canvas.width = Math.max(1, Math.round(video.videoWidth * scale))
  canvas.height = Math.max(1, Math.round(video.videoHeight * scale))
  const context = canvas.getContext('2d')
  if (!context) throw new Error('浏览器无法截取画面。')
  context.drawImage(video, 0, 0, canvas.width, canvas.height)
  const image = canvas.toDataURL('image/jpeg', 0.8).split(',')[1]
  if (!image || image.length > 1398100) throw new Error('截图超过 1 MiB，请缩小共享窗口后重试。')
  return image
}

function stopSharing(stream?: MediaStream) {
  stream?.getTracks().forEach(track => track.stop())
}

export function BrowserPreview(props: Props) {
  const first = props.events[0]
  if (!first) return <div className="nmEmpty">本次运行尚无浏览器记录。</div>
  const enabled = props.canStart && !props.replay
  return <Preview key={[first.task_id, first.run_id, enabled].join('/')} {...props} canStart={enabled} />
}

function Preview({ events, replay, canStart, onSelect }: Props) {
  const { task_id: task, run_id } = events[0]
  const path = 'tasks/' + encodeURIComponent(task) + '/browser'
  const { active, closed, frames } = useMemo(() => timeline(events), [events])
  const [local, setLocal] = useState<Connection>()
  const [selected, select] = useState<number>()
  const [action, setAction] = useState('')
  const [assertion, setAssertion] = useState('')
  const [result, setResult] = useState<Result>('info')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [copied, setCopied] = useState(false)
  const mounted = useRef(false)
  const capture = useRef<MediaStream | undefined>(undefined)
  const recording = useRef('')
  const lastSent = useRef(0)
  const video = useRef<HTMLVideoElement>(null)
  const steps = useRef<HTMLDivElement>(null)
  const owned = local && !closed.has(local.id) ? local : undefined
  const connected = owned ?? active
  const shared = owned?.stream
  const latest = frames.at(-1)
  const chosen = frames.find(f => f.seq === selected)
  const frame = chosen ?? (connected && latest?.id !== connected.id ? undefined : latest)
  const showingLive = !!shared && !chosen
  const failed = frames.filter(f => f.result === 'failed')

  useEffect(() => {
    mounted.current = true
    function closeTab() {
      stopSharing(capture.current)
      capture.current = undefined
      const id = recording.current
      recording.current = ''
      if (id) void api(path + '/' + id + '/stop', {}).catch(() => {})
    }
    window.addEventListener('pagehide', closeTab)
    return () => {
      mounted.current = false
      window.removeEventListener('pagehide', closeTab)
      closeTab()
    }
  }, [path])

  useEffect(() => {
    const el = video.current
    if (!shared || !el) return
    el.srcObject = shared
    return () => {
      el.srcObject = null
      stopSharing(shared)
      if (shared === capture.current) {
        capture.current = undefined
        recording.current = ''
      }
    }
  }, [shared])

  useEffect(() => {
    if (!chosen && steps.current) steps.current.scrollTop = steps.current.scrollHeight
    else steps.current?.querySelector('[aria-pressed=true]')?.scrollIntoView({ block: 'nearest' })
  }, [latest?.seq, chosen])

  async function disconnect(id: string) {
    if (recording.current === id) {
      recording.current = ''
      stopSharing(capture.current)
      capture.current = undefined
    }
    setLocal(undefined)
    setBusy(true)
    setError('')
    try { await api(path + '/' + id + '/stop', {}) }
    catch (e) { setError(errorText(e)) }
    finally { setBusy(false) }
  }

  async function start(source: Source) {
    if (!canStart || connected || busy) return
    setBusy(true)
    setError('')
    setCopied(false)
    let stream
    try {
      if (source === 'tab') {
        if (!navigator.mediaDevices?.getDisplayMedia) throw new Error('请在支持标签页共享的桌面浏览器打开。')
        // The picker is user initiated. Never fall back to recording a window,
        // the entire desktop, audio or a source whose type cannot be verified.
        stream = await navigator.mediaDevices.getDisplayMedia({
          video: { displaySurface: 'browser' }, audio: false,
          selfBrowserSurface: 'exclude', surfaceSwitching: 'exclude',
        } as DisplayMediaStreamOptions)
        const track = stream.getVideoTracks()[0]
        if (!mounted.current) { stopSharing(stream); return }
        if (track?.getSettings().displaySurface !== 'browser') throw new Error('仅支持浏览器标签页，请重新选择。')
        capture.current = stream
      }
      const response = await api<{ id: string; token: string }>(path, { run_id, source })
      const { id, token } = response
      if (!mounted.current || (stream && (!stream.active || stream !== capture.current))) {
        stopSharing(stream)
        await api(path + '/' + id + '/stop', {})
        return
      }
      if (stream) {
        recording.current = id
        stream.getVideoTracks()[0].addEventListener('ended', () => {
          if (recording.current === id) void disconnect(id)
        }, { once: true })
      }
      lastSent.current = 0
      select(undefined)
      setAction('')
      setAssertion('')
      setResult('info')
      setLocal({ id, source, stream, token: source === 'playwright' ? token : undefined })
    } catch (e) {
      stopSharing(stream)
      if (capture.current === stream) capture.current = undefined
      setError(e instanceof DOMException ? '未开始分享，请允许共享并选择目标标签页。' : errorText(e))
    } finally { setBusy(false) }
  }

  async function record(end: boolean) {
    if (!owned || !shared || !canStart || busy || owned.id !== recording.current) return
    if (!end && (!shared.active || shared.getVideoTracks()[0]?.getSettings().displaySurface !== 'browser')) {
      await disconnect(owned.id)
      setError('共享来源已变化，请重新选择浏览器标签页。')
      return
    }
    if (!end && (!showingLive || !action.trim() || (result !== 'info' && !assertion.trim()))) {
      setError('请填写操作描述。标记通过或失败时还需填写断言。')
      return
    }
    setBusy(true)
    setError('')
    try {
      const index = Math.max(lastSent.current, latest?.id === owned.id ? latest.index : 0) + 1
      const body = end ? { action: '结束标签页核查', index, end } : {
        index, action: action.trim(), assertion: assertion.trim(), result, image: screenshot(video.current),
      }
      await api(path + '/' + owned.id, body)
      lastSent.current = index
      if (end) {
        recording.current = ''
        stopSharing(shared)
        setLocal(undefined)
      }
      setAction('')
      setAssertion('')
      setResult('info')
    } catch (e) { setError(errorText(e)) }
    finally { setBusy(false) }
  }

  async function copyPair() {
    if (!owned?.token || !canStart) return
    try {
      await navigator.clipboard.writeText(JSON.stringify({ origin: location.origin, task, id: owned.id, token: owned.token }))
      setCopied(true)
      setError('')
    } catch { setError('复制失败，请允许当前页面写入剪贴板后重试。') }
  }

  return <div className="bpWrap">
    <div className="bpToolbar">
      <strong>{replay ? '浏览器回放' : connected
        ? connected.source === 'tab' ? '标签页共享' : latest?.id === connected.id ? '正在接收 Playwright 步骤' : '等待 Playwright 连接'
        : '浏览器预览'}</strong>
      {canStart && !connected && <>
        <button type="button" disabled={busy} onClick={() => void start('tab')}>
          <i aria-hidden="true">screen_share</i>共享浏览器标签页</button>
        <button type="button" disabled={busy} onClick={() => void start('playwright')}>连接 Playwright</button>
      </>}
      {canStart && connected && <>
        {owned?.token && <button type="button" onClick={() => void copyPair()}>复制配对信息</button>}
        {shared && <button type="button" disabled={busy} onClick={() => void record(true)}>完成核查</button>}
        <button type="button" disabled={busy} onClick={() => void disconnect(connected.id)}>
          {shared ? '停止共享' : '断开连接'}</button>
      </>}
      <small>{canStart && owned?.token
        ? (copied ? '已复制，请粘贴到本机 Preview.prompt() 的提示中。运行 scripts/nasus_preview.py 示例只验证连接。'
          : '配对信息仅供本机脚本使用，有效期 15 分钟，请勿外传。')
        : shared ? '只在记录步骤时保存截图。离开此视图将终止共享。'
          : canStart ? '截图和步骤会保存在本机，请先隐藏敏感内容。' : '本次运行仅供回看。'}</small>
    </div>
    {error && <div className="bpError" role="alert">{error}</div>}
    <div className="bpLayout">
      <div className="bpScreen">
        <div className="bpStage">
          {shared && <video hidden={!showingLive} autoPlay playsInline muted ref={video} aria-label="正在共享的浏览器标签页" />}
          {!showingLive && (frame?.has_image
            ? <Still key={frame.seq} action={frame.action} path={path + '/' + frame.id + '/frames/' + frame.index} />
            : <div className="bpEmpty">
                <i aria-hidden="true">web</i>
                <strong>{frame ? '此步骤没有截图' : connected ? '等待接收浏览器步骤' : '本次运行暂无浏览器画面'}</strong>
                {!frame && canStart && !connected && <small>共享目标标签页后可手动记录操作和断言，也可连接本机 Playwright 接收自动化步骤。</small>}
              </div>)}
        </div>
        {showingLive && <div className="bpRecord">
          <input type="text" value={action} maxLength={240} onChange={e => setAction(e.target.value)}
            aria-label="操作描述" placeholder="操作描述，如保存文章标题" />
          <input type="text" value={assertion} maxLength={500} onChange={e => setAssertion(e.target.value)}
            aria-label="断言" placeholder="断言内容，如回读标题与提交值一致" />
          <select value={result} aria-label="断言结果" onChange={e => setResult(e.target.value as Result)}>
            <option value="info">仅记录操作</option><option value="passed">断言通过</option><option value="failed">断言失败</option>
          </select>
          <button type="button" className="primary" disabled={busy} onClick={() => void record(false)}>记录步骤与截图</button>
        </div>}
        {!showingLive && frame && <div className="bpNotes">
          <div><span data-result={frame.result}>{verdict[frame.result]}</span>
            <small>{frame.source === 'tab' ? '人工记录' : 'Playwright'} · {frame.time}</small>
            <button type="button" onClick={() => onSelect(frame.id)}>查看来源节点</button></div>
          <strong>{frame.action}</strong>
          {frame.assertion && <p>{frame.assertion}</p>}
        </div>}
      </div>
      <div className="bpHistory">
        <div className="bpBar">
          <strong>步骤 · {frames.length}</strong>
          <button type="button" disabled={!failed.length} onClick={() => {
            const next = chosen && failed.find(f => f.seq > chosen.seq)
            select((next || failed[0]).seq)
          }}>定位失败</button>
          <button type="button" aria-pressed={!chosen} onClick={() => select(undefined)}>
            {shared ? '共享画面' : '跟随最新'}</button>
        </div>
        <div className="bpSteps" aria-label="浏览器步骤" ref={steps}>
          {!frames.length && <small>收到操作、断言或截图后将在这里显示。</small>}
          {frames.map((step, i) => <button type="button" key={step.seq} onClick={() => select(step.seq)}
            aria-pressed={!showingLive && step === frame} data-result={step.result}>
            <span>{i + 1}. {step.action}</span>
            <small>{step.time} · {verdict[step.result]}{step.has_image ? ' · 截图' : ''}</small>
          </button>)}
        </div>
      </div>
    </div>
  </div>
}
