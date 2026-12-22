export type OutputEvent = {
  seq: number
  task_id: string
  turn_id: string
  run_id: string
  activity_id: string
  parent_activity_id: string | null
  role: string
  label: string
  kind: string
  text: string
  created_at: string
  item_id: string
  detail: string
}

// Older workspaces stored transport counters as progress and visual decisions.
// Filter after consuming the original sequence numbers so replay cursors stay valid.
export function isLegacyCounter(text: string) {
  return /^已接收 \d+ 个字符，完整接收后校验$/.test(text)
}

export function visibleOutput(batch: OutputEvent[]) {
  const visible: OutputEvent[] = []
  for (const row of batch) {
    if (isLegacyCounter(row.text)) {
      if (row.kind === 'progress' || row.kind === 'browser.explore') continue
      // A visual node can copy its last event into its closing status.
      if (row.kind.startsWith('activity.')) {
        visible.push({ ...row, text: '' })
        continue
      }
    }
    if (row.kind === 'artifact.updated' && /^正文共 \d+ 个字符$/.test(row.detail)) {
      visible.push({ ...row, detail: '' })
    } else {
      visible.push(row)
    }
  }
  return visible
}

export const cycleRoles = {
  cycle: '测试周期', executor: '用例执行', triage: '失败归因', defects: '缺陷跟踪',
  report: '测试报告', gate: '准出评估', release: '人工准出',
}

export function activityRole(role: string, parent: string | undefined, names: Record<string, string>) {
  if (parent === 'browser') {
    if (role === 'analyst') return '页面分析'
    if (role === 'generator') return '路径规划'
    if (role === 'reviewer') return '结果验证'
  }
  return names[role] ?? '任务节点'
}

type Subscription = {
  source?: 'tasks' | 'cycles'
  id: string; active: boolean; watch?: boolean; after: number; signal: AbortSignal
  read: (path: string, signal: AbortSignal) => Promise<Response>
  receive: (rows: OutputEvent[]) => void
  status: (message: string) => void
}

// A network chunk can end inside a UTF-8 character, CRLF pair, or event.
// A clean finish requires the server's end event, never a bare EOF.
async function stream(response: Response, accept: (rows: OutputEvent[]) => void, heartbeat: () => void) {
  if (!response.body || !response.headers.get('Content-Type')?.includes('text/event-stream')) {
    await response.body?.cancel()
    throw new Error('当前连接不支持实时输出')
  }
  const reader = response.body.getReader()
  const decoder = new TextDecoder('utf-8', { fatal: true })
  let buffer = ''
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) throw new Error('连接中断')
      heartbeat()
      buffer += decoder.decode(value, { stream: true })
      const blocks = buffer.split(/\r?\n\r?\n/)
      buffer = blocks.pop()!
      const rows: OutputEvent[] = []
      for (const block of blocks) {
        const lines = block.split(/\r?\n/)
        if (lines.some(line => /^event:\s*end\s*$/.test(line))) {
          accept(rows)
          return
        }
        const data = lines.filter(line => line.startsWith('data:')).map(line => line.slice(5)).join('\n')
        if (data) rows.push(JSON.parse(data))
      }
      accept(rows)
    }
  } finally {
    await reader.cancel().catch(() => {})
  }
}

function delay(ms: number, signal: AbortSignal) {
  return new Promise<void>(resolve => {
    function finish() {
      clearTimeout(timer)
      signal.removeEventListener('abort', finish)
      resolve()
    }
    const timer = setTimeout(finish, ms)
    signal.addEventListener('abort', finish, { once: true })
  })
}

// A single reader owns the cursor. Gaps are normal because seq is shared
// across tasks. Reconnects and pagination never issue a task command.
export async function followOutput({ id, source = 'tasks', active, watch = false, after, signal, read, receive, status }: Subscription) {
  const path = source + '/' + encodeURIComponent(id) + '/output'
  let polling = !active && !watch
  let retry = 500
  function accept(rows: OutputEvent[]) {
    if (!Array.isArray(rows)) throw new Error('无法读取节点记录')
    if (signal.aborted || !rows.length) return
    const fresh: OutputEvent[] = []
    for (const row of rows) {
      if (row.task_id !== id || !Number.isSafeInteger(row.seq)) throw new Error('节点记录不匹配')
      if (row.seq > (fresh.at(-1)?.seq ?? after)) fresh.push(row)
    }
    if (fresh.length) {
      receive(fresh)
      after = fresh.at(-1)!.seq
      retry = 500
    }
  }

  while (!signal.aborted) {
    const timeout = new AbortController()
    const request = AbortSignal.any([signal, timeout.signal])
    let timer: ReturnType<typeof setTimeout> | undefined
    function heartbeat() {
      clearTimeout(timer)
      timer = setTimeout(() => timeout.abort(), 25000)
    }
    heartbeat()
    try {
      if (!polling) {
        const response = await read(path + '/stream?after=' + after + (watch ? '&watch=true' : ''), request)
        if (signal.aborted) return
        status('实时连接')
        await stream(response, accept, heartbeat)
        if (!signal.aborted) status('本轮已结束')
        return
      }
      const response = await read(path + '?limit=200&after=' + after, request)
      const rows: OutputEvent[] = await response.json()
      if (signal.aborted) return
      const before = after
      accept(rows)
      if (rows.length === 200) {
        if (before === after) throw new Error('分页游标未更新')
        continue
      }
      if (!active && !watch) {
        status('已同步')
        return
      }
      status('已补齐记录，正在恢复实时连接')
      polling = false
    } catch {
      if (signal.aborted) return
      status('连接中断，正在重连')
      if (!polling) {
        polling = true
        continue
      }
    } finally {
      clearTimeout(timer)
    }
    await delay(retry, signal)
    retry = Math.min(retry * 2, 5000)
  }
}
