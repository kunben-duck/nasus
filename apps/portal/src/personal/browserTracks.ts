import { isLegacyCounter, type OutputEvent } from './nodeOutput.ts'

export type BrowserTarget = {
  runId: string; caseId: string; step: number; activityId?: string
  record?: { index: number; phase: Exploration['phase'] }
}
export type BrowserFocus = BrowserTarget | { seq: number } | { node: string } | { decision: number }

export const exploreLabels = {
  observe: '观察', plan: '规划', navigate: '尝试入口', recover: '调整', match: '定位',
  verify: '验证', vision: '布局辅助', stop: '停止探索',
  memory: '应用记忆', replan: '动态规划', layout: '视觉定位', checkpoint: '步骤核验',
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
  id: string; taskId: string; runId: string; caseId: string; label: string; status: string; summary: string
  decisions: Decision[]
  frames: BrowserFrame[]; steps: Map<number, BrowserFrame>
}

export function isAdjustment(entry: Exploration) {
  return entry.phase === 'recover' || entry.phase === 'replan'
}

export function readExploration(data: Exploration): Exploration | undefined {
  if (!Number.isSafeInteger(data?.step) || data.step < 1 ||
    typeof data.phase !== 'string' || !Object.hasOwn(exploreLabels, data.phase) ||
    typeof data.target !== 'string' || typeof data.text !== 'string') return
  if (data.phase === 'vision' && isLegacyCounter(data.text)) return
  const { step, phase, target, text, label, count } = data
  return {
    step, phase, target, text, label: typeof label === 'string' ? label : '',
    ...(typeof count === 'number' && Number.isSafeInteger(count) && count >= 0 && { count }),
  }
}

// Use the same presentation fields in the node log and browser replay. Never
// display or forward raw page data attached to an unknown decision.
export function explorationEvent(event: OutputEvent) {
  if (event.kind !== 'browser.explore') return
  let data
  try { data = JSON.parse(event.detail) } catch { return }
  if (typeof data?.id !== 'string' || !data.id || (event.activity_id !== data.id && event.parent_activity_id !== data.id) ||
    typeof data.case_id !== 'string' || !data.case_id) return
  const step = readExploration({ ...data, text: event.text })
  if (step) return { id: data.id as string, caseId: data.case_id as string, step }
}

function attachDecision(event: OutputEvent, tracks: Map<string, BrowserTrack>) {
  const data = explorationEvent(event)
  if (!data) return
  const track = tracks.get(data.id)
  if (!track || track.taskId !== event.task_id || (track.caseId && track.caseId !== data.caseId) ||
      event.seq <= (track.decisions.at(-1)?.seq ?? 0)) return
  track.caseId = data.caseId
  track.decisions.push({ ...data.step, node: event.activity_id, seq: event.seq, time: event.created_at })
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
      track = { id: e.activity_id, taskId: e.task_id, runId, label: e.label, caseId: '', status: '进行中', summary: '',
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
    return { track, current: track?.frames.findLast(f => f.seq <= focus.decision), cursor: focus.decision }
  }
  if (focus && 'seq' in focus) {
    const track = tracks.find(t => t.frames.some(f => f.seq === focus.seq))
    return { track, current: track?.frames.find(f => f.seq === focus.seq) }
  }
  if (focus && 'caseId' in focus) {
    // A login interruption may yield several attempts for a single case.
    // Wait for the activity referenced by this result, even during catch-up.
    const track = tracks.findLast(t => t.runId === focus.runId && t.caseId === focus.caseId &&
      (!focus.activityId || t.id === focus.activityId))
    if (focus.record) {
      const decision = track?.decisions[focus.record.index]
      if (!decision || decision.step !== focus.step || decision.phase !== focus.record.phase) {
        return { track, current: undefined, cursor: 0 }
      }
      return { track, current: track?.frames.findLast(f => f.seq <= decision.seq), cursor: decision.seq }
    }
    return { track, current: track?.steps.get(focus.step) }
  }
  const track = focus ? tracks.find(t => t.id === focus.node)
    : tracks.find(t => t.status === '进行中' && t.frames.length) ?? tracks.find(t => t.status === '进行中') ??
      tracks.find(t => t.status === '失败') ?? tracks.find(t => t.status === '未验证') ?? tracks.at(-1)
  return { track, current: track?.frames.at(-1) }
}
