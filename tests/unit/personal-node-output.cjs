const { test } = require('node:test')
const assert = require('node:assert/strict')
const { followOutput } = require('../../apps/portal/src/personal/nodeOutput.ts')

const row = seq => ({ seq, task_id: 'abc', text: '用例已生成' })
const frame = event => 'id: ' + event.seq + '\r\ndata: ' + JSON.stringify(event) + '\r\n\r\n'
const end = 'event: end\ndata: {}\n\n'

function sse(body) {
  // Force splits inside Chinese characters and CRLF separators.
  return new Response(new ReadableStream({
    start(controller) {
      for (const byte of new TextEncoder().encode(body)) controller.enqueue(Uint8Array.of(byte))
      controller.close()
    },
  }), { headers: { 'Content-Type': 'text/event-stream; charset=utf-8' } })
}

function listen(active, read) {
  const events = [], paths = [], states = []
  const controller = new AbortController()
  const settled = followOutput({
    id: 'abc', after: 0, active, signal: controller.signal,
    read(path, signal) {
      paths.push(path)
      return read(paths.length, signal)
    },
    receive: rows => events.push(...rows),
    status: state => states.push(state),
  })
  return { controller, settled, events, paths, states }
}

test('live node output handles split UTF-8, heartbeats, repeated seq and gaps', { timeout: 3000 }, async () => {
  const { settled, events, paths, states } = listen(true, () =>
    sse(': heartbeat\n\n' + frame(row(2)) + frame(row(2)) + frame(row(5)) + end))
  await settled
  assert.deepEqual(events, [row(2), row(5)])
  assert.deepEqual(paths, ['tasks/abc/output/stream?after=0'])
  assert.equal(states.at(-1), '本轮已结束')
})

test('an interrupted stream catches up from the last complete event and reopens once', { timeout: 3000 }, async () => {
  const { settled, events, paths } = listen(true, n => {
    if (n === 1) return sse(frame(row(2)) + 'data: {"seq":')
    if (n === 2) return Response.json([row(2), row(8)])
    return sse(frame(row(8)) + frame(row(13)) + end)
  })
  await settled
  assert.deepEqual(events, [row(2), row(8), row(13)])
  assert.deepEqual(paths, [
    'tasks/abc/output/stream?after=0', 'tasks/abc/output?limit=200&after=2', 'tasks/abc/output/stream?after=8',
  ])
})

test('completed tasks drain history pages without opening a model or event stream', { timeout: 3000 }, async () => {
  const { settled, events, paths } = listen(false, n => Response.json(
    n === 1 ? Array.from({ length: 200 }, (_, i) => row(i + 1)) : [row(220)]))
  await settled
  assert.equal(events.length, 201)
  assert.deepEqual(paths, ['tasks/abc/output?limit=200&after=0', 'tasks/abc/output?limit=200&after=200'])
})

test('another task cannot advance the cursor, and switching tasks cancels further updates', { timeout: 3000 }, async () => {
  const { settled, controller, events, paths } = listen(true, n => {
    if (n === 1) return sse(frame({ ...row(9), task_id: 'other' }))
    controller.abort()
    return Response.json([row(10)])
  })
  await settled
  assert.deepEqual(paths, ['tasks/abc/output/stream?after=0', 'tasks/abc/output?limit=200&after=0'])
  assert.deepEqual(events, [])
})

test('watch mode keeps a completed run subscribed for review edits and browser frames', async () => {
  const received = []
  await followOutput({
    id: 'abc', after: 120, active: false, watch: true, signal: new AbortController().signal,
    read: async path => {
      assert.equal(path, 'tasks/abc/output/stream?after=120&watch=true')
      return sse(frame({ ...row(121), kind: 'browser.frame' }) + end)
    },
    status() {}, receive(batch) { received.push(...batch) },
  })
  assert.deepEqual(received.map(event => event.seq), [121])
})
