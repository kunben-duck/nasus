import type { OutputEvent } from './nodeOutput'

export type BrowserTarget = { runId: string; caseId: string; step: number }
export type BrowserFocus = BrowserTarget | { seq: number } | { node: string } | { decision: number }

export const exploreLabels = {
  observe: '观察', plan: '规划', navigate: '尝试入口', recover: '调整', match: '定位',
  verify: '验证', vision: '布局辅助', stop: '停止探索',
}
export type Exploration = {
  step: number; phase: keyof typeof exploreLabels; target: string; label: string; text: string; count?: number
}
type Decision = Exploration & { seq: number; time: string; node: string }

export type BrowserFrame = {
  seq: number; index: number; step: number; phase: 'before' | 'live' | 'after'
  result: 'info' | 'passed' | 'failed' | 'unverified'
  action: string; assertion: string; time: string; image?: string; note: string
}
export type BrowserTrack = {
  id: string; taskId: string; caseId: string; label: string; status: string; summary: string
  decisions: Decision[]
  frames: BrowserFrame[]; steps: Map<number, BrowserFrame>
}

export function readExploration(data: Exploration): Exploration | undefined {
  if (!Number.isSafeInteger(data?.step) || data.step < 1 ||
    typeof data.phase !== 'string' || !Object.hasOwn(exploreLabels, data.phase) ||
    typeof data.target !== 'string' || typeof data.text !== 'string') return
  const { step, phase, target, text, label, count } = data
  return {
    step, phase, target, text, label: typeof label === 'string' ? label : '',
    ...(typeof count === 'number' && Number.isSafeInteger(count) && count >= 0 && { count }),
  }
}

function attachDecision(event: OutputEvent, tracks: Map<string, BrowserTrack>) {
  let data
  try { data = JSON.parse(event.detail) } catch { return }
  const track = tracks.get(data?.id)
  if (!track || track.taskId !== event.task_id || (event.activity_id !== track.id && event.parent_activity_id !== track.id) ||
    typeof data.case_id !== 'string' || !data.case_id || (track.caseId && track.caseId !== data.case_id) ||
    event.seq <= (track.decisions.at(-1)?.seq ?? 0)) return
  const step = readExploration({ ...data, text: event.text })
  if (!step) return
  track.caseId = data.case_id
  track.decisions.push({ ...step, node: event.activity_id, seq: event.seq, time: event.created_at })
}

const statuses: Record<string, string> = {
  'activity.started': '进行中', 'activity.completed': '已完成', 'activity.failed': '失败',
  'activity.unknown': '未验证', 'activity.blocked': '已阻塞', 'activity.stopped': '已停止',
}

function frame(event: OutputEvent): BrowserFrame | undefined {
  let d
  try { d = JSON.parse(event.detail) } catch { return }
  if (d?.id !== event.activity_id || d.source !== 'playwright' || !Number.isSafeInteger(d.index) || d.index < 1 ||
      !Number.isSafeInteger(d.step) || d.step < 1 || !['before', 'live', 'after'].includes(d.phase) ||
      !['info', 'passed', 'failed', 'unverified'].includes(d.result) || typeof d.action !== 'string') return
  // Never follow a URL from page content or event metadata.
  const image = d.has_image === true
    ? 'cycles/' + event.task_id + '/browser/' + event.activity_id + '/frames/' + d.index
    : undefined
  return {
    seq: event.seq, index: d.index, step: d.step, phase: d.phase, result: d.result, action: d.action,
    assertion: typeof d.assertion === 'string' ? d.assertion : '', time: event.created_at, image,
    note: typeof d.image_note === 'string' ? d.image_note : '',
  }
}

// Reduce only the selected run and playback prefix. Parallel cases may have
// identical labels and overlapping step numbers, but never share an activity.
export function browserTracks(events: OutputEvent[], runId: string) {
  const tracks = new Map<string, BrowserTrack>()
  for (const e of events) {
    if (e.run_id !== runId || !/^[\w-]+$/.test(e.activity_id) || !/^[\w-]+$/.test(e.task_id)) continue
    if (e.kind === 'browser.explore') {
      attachDecision(e, tracks)
      continue
    }
    if (e.role !== 'browser' || tracks.has(e.parent_activity_id ?? '')) continue
    let track = tracks.get(e.activity_id)
    if (!track) {
      track = { id: e.activity_id, taskId: e.task_id, label: e.label, caseId: '', status: '进行中', summary: '',
        frames: [], steps: new Map(), decisions: [] }
      tracks.set(track.id, track)
    }
    if (track.taskId !== e.task_id) continue
    if (statuses[e.kind]) {
      track.status = statuses[e.kind]
      track.summary = e.text
    } else if (e.kind === 'case.updated') {
      track.caseId = e.item_id
    } else if (e.kind === 'browser.frame') {
      const item = frame(e)
      if (item && item.index > (track.frames.at(-1)?.index ?? 0)) {
        track.frames.push(item)
        track.steps.set(item.step, item)
      }
    }
  }
  return [...tracks.values()]
}

export function browserSelection(tracks: BrowserTrack[], focus?: BrowserFocus) {
  if (focus && 'decision' in focus) {
    const track = tracks.find(t => t.decisions.some(d => d.seq === focus.decision))
    return { track, current: track?.frames.findLast(f => f.seq <= focus.decision) }
  }
  if (focus && 'seq' in focus) {
    const track = tracks.find(t => t.frames.some(f => f.seq === focus.seq))
    return { track, current: track?.frames.find(f => f.seq === focus.seq) }
  }
  if (focus && 'caseId' in focus) {
    const track = tracks.findLast(t => t.caseId === focus.caseId)
    return { track, current: track?.steps.get(focus.step) }
  }
  const track = focus ? tracks.find(t => t.id === focus.node)
    : tracks.find(t => t.status === '进行中' && t.frames.length) ?? tracks.find(t => t.status === '进行中') ??
      tracks.find(t => t.status === '失败') ?? tracks.find(t => t.status === '未验证') ?? tracks.at(-1)
  return { track, current: track?.frames.at(-1) }
}
