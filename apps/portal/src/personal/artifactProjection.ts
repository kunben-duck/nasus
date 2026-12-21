import type { OutputEvent } from './nodeOutput'

export const caseStates = { draft: '待确认', confirmed: '已确认', rejected: '已拒绝', reuse: '复用' }
type Source = { id: string; title: string; version: number; activity: string; seq: number }
export type CaseRecord = Source & {
  number: string; state: keyof typeof caseStates; point: string; precondition: string
  steps: { action: string; expected: string }[]
}
export type ScriptRecord = Source & { before: string; after: string }

// The same immutable events reappear in many successive live and replay frames.
const parsed = new WeakMap<OutputEvent, CaseRecord | ScriptRecord | null>()
function readArtifact(event: OutputEvent) {
  if (parsed.has(event)) return parsed.get(event)
  let record: CaseRecord | ScriptRecord | null = null
  try {
    const data = JSON.parse(event.detail)
    if (typeof data?.id === 'string' && data.id && typeof data.title === 'string' &&
        Number.isSafeInteger(data.version) && data.version > 0) {
      const source = { id: data.id, title: data.title, version: data.version,
        activity: event.activity_id, seq: event.seq }
      if (event.kind === 'case.updated' && typeof data.state === 'string' && Object.hasOwn(caseStates, data.state) &&
          typeof data.number === 'string' && typeof data.point === 'string' &&
          typeof data.precondition === 'string' && Array.isArray(data.steps) &&
          data.steps.every((step: { action?: unknown; expected?: unknown }) =>
            typeof step?.action === 'string' && typeof step.expected === 'string')) {
        record = { ...source, number: data.number, point: data.point, state: data.state,
          precondition: data.precondition, steps: data.steps }
      }
      if (event.kind === 'script.updated' && data.language === 'gherkin' &&
          typeof data.before === 'string' && typeof data.after === 'string') {
        record = { ...source, before: data.before, after: data.after }
      }
    }
  } catch {
    // A malformed legacy detail must not displace the last usable revision.
  }
  parsed.set(event, record)
  return record
}

export function projectArtifacts(events: OutputEvent[]) {
  const cases = new Map<string, CaseRecord>()
  const scripts = new Map<string, Map<number, ScriptRecord>>()
  let invalid = 0
  for (const event of events) {
    if (event.kind !== 'case.updated' && event.kind !== 'script.updated') continue
    const item = readArtifact(event)
    if (!item) {
      invalid++
    } else if ('steps' in item) {
      const last = cases.get(item.id)
      if (!last || item.seq > last.seq) cases.set(item.id, item)
    } else {
      const revisions = scripts.get(item.id) ?? new Map<number, ScriptRecord>()
      const last = revisions.get(item.version)
      if (!last || item.seq > last.seq) revisions.set(item.version, item)
      scripts.set(item.id, revisions)
    }
  }
  return { cases, scripts, invalid }
}

type Line = { old?: number; current?: number; text: string }

function lines(text: string) {
  return text ? text.replace(/\r\n?/g, '\n').replace(/\n$/, '').split('\n') : []
}

// Preserve line numbers on both sides, including repeated Gherkin keywords.
// For oversized inputs bound memory and time by replacing only the middle block.
export function scriptDiff(before: string, after: string) {
  const left = lines(before), right = lines(after)
  const rows: Line[] = []
  let i = 0, j = 0
  let endLeft = left.length, endRight = right.length
  function same() { rows.push({ old: ++i, current: ++j, text: left[i - 1] }) }
  while (i < endLeft && j < endRight && left[i] === right[j]) same()
  while (endLeft > i && endRight > j && left[endLeft - 1] === right[endRight - 1]) {
    endLeft--
    endRight--
  }
  const height = endLeft - i, width = endRight - j
  const simplified = height * width > 250000
  const stride = width + 1
  const table = !simplified && height && width ? new Uint32Array((height + 1) * stride) : null
  if (table) {
    for (let a = height - 1; a >= 0; a--) {
      for (let b = width - 1; b >= 0; b--) {
        const index = a * stride + b
        table[index] = left[i + a] === right[j + b] ? 1 + table[index + stride + 1]
          : Math.max(table[index + stride], table[index + 1])
      }
    }
  }
  const start = i
  while (i < endLeft || j < endRight) {
    const index = (i - start) * stride + j - start
    if (i < endLeft && j < endRight && table && left[i] === right[j]) same()
    else if (i < endLeft && (j === endRight || !table || table[index + stride] >= table[index + 1])) {
      rows.push({ old: ++i, text: left[i - 1] })
    } else {
      rows.push({ current: ++j, text: right[j - 1] })
    }
  }
  while (i < left.length) same()
  return { rows, simplified }
}
