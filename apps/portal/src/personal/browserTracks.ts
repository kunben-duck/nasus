import type { OutputEvent } from './nodeOutput'

export type BrowserTarget = { runId: string; caseId: string; step: number }
export type BrowserFocus = BrowserTarget | { seq: number } | { node: string }

export type BrowserFrame = {
  seq: number; index: number; step: number; phase: 'before' | 'live' | 'after'
  result: 'info' | 'passed' | 'failed' | 'unverified'
  action: string; assertion: string; time: string; image?: string; note: string
}
export type BrowserTrack = {
  id: string; caseId: string; label: string; status: string; summary: string
  frames: BrowserFrame[]; steps: Map<number, BrowserFrame>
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
    if (e.run_id !== runId || e.role !== 'browser' || !/^[\w-]+$/.test(e.activity_id) || !/^[\w-]+$/.test(e.task_id)) continue
    let track = tracks.get(e.activity_id)
    if (!track) {
      track = { id: e.activity_id, label: e.label, caseId: '', status: '进行中', summary: '', frames: [], steps: new Map() }
      tracks.set(track.id, track)
    }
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
  if (focus && 'seq' in focus) {
    const track = tracks.find(t => t.frames.some(f => f.seq === focus.seq))
    return { track, current: track?.frames.find(f => f.seq === focus.seq) }
  }
  if (focus && 'caseId' in focus) {
    const track = tracks.find(t => t.caseId === focus.caseId)
    return { track, current: track?.steps.get(focus.step) }
  }
  const track = focus ? tracks.find(t => t.id === focus.node)
    : tracks.find(t => t.status === '进行中' && t.frames.length) ?? tracks.find(t => t.status === '进行中') ??
      tracks.find(t => t.status === '失败') ?? tracks.find(t => t.status === '未验证') ?? tracks.at(-1)
  return { track, current: track?.frames.at(-1) }
}
