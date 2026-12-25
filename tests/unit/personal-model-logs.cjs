const { test } = require('node:test')
const assert = require('node:assert/strict')
const { logPath, logSources, nodeLogTarget, totalTokens, asText } = require('../../apps/portal/src/personal/modelLogData.ts')

test('model logs isolate parallel nodes and retries without including event content in URLs', () => {
  const first = { task_id: 'task', run_id: 'run', activity_id: 'first', label: '项目内资料', text: '个人信息', detail: 'other' }
  const scope = nodeLogTarget(first)
  assert.equal(logPath(scope), 'model-logs?task_id=task&run_id=run&activity_id=first')
  assert.notEqual(logPath(scope), logPath(nodeLogTarget({ ...first, activity_id: 'second' })))
  assert.notEqual(logPath(scope), logPath(nodeLogTarget({ ...first, run_id: 'retry' })))
  assert.equal(logPath({ task_id: 'cycle', run_id: 'ui', activity_id: 'run/case?2' }),
    'model-logs?task_id=cycle&run_id=ui&activity_id=run%2Fcase%3F2')
})

test('filters preserve the selected source, role, model, error and trace while paging', () => {
  assert.equal(logPath({ model: '   ' }), 'model-logs')
  for (const source of ['connect', 'probe', 'chat', 'design', 'code', 'ui', 'cycle']) {
    assert.ok(logSources[source])
    const request = logPath({ source, project_id: 'p1', status: 'error', role: 'analyst', trace_id: 'trace',
      model: ' 本地&链路 ', error_code: 'read_timeout', response: 'private' }, 45)
    assert.deepEqual(Object.fromEntries(new URLSearchParams(request.split('?')[1])), {
      source, role: 'analyst', project_id: 'p1', status: 'error', trace_id: 'trace', model: '本地&链路',
      error_code: 'read_timeout', before: '45',
    })
  }
})

test('reported token totals take precedence, missing usage is not zero, stream frames preserve text and order', () => {
  assert.equal(totalTokens({ total_tokens: 8, prompt_tokens: 1, completion_tokens: 2 }), 8)
  assert.equal(totalTokens({ prompt_tokens: 0, completion_tokens: 0 }), 0)
  assert.equal(totalTokens({ prompt_tokens: 5 }), undefined)
  assert.equal(totalTokens({}), undefined)
  assert.equal(asText('{"error"'), '{"error"')
  assert.deepEqual([{ delta: 'a' }, { delta: 'b' }, '[DONE]'].map(row => asText(row, false)),
    ['{"delta":"a"}', '{"delta":"b"}', '[DONE]'])
})

test('summary mode never renders bodies, and detailed model replies render inert markup', async t => {
  const path = require('node:path')
  const root = path.resolve(__dirname, '../../apps/portal')
  const portal = require('node:module').createRequire(path.join(root, 'package.json'))
  global.document = { querySelector: () => ({ content: '' }) }
  t.after(() => { delete global.document })
  const server = await portal('vite').createServer({
    root, configFile: false, server: { middlewareMode: true, hmr: false, ws: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  })
  t.after(() => server.close())
  const { ModelLogBody } = await server.ssrLoadModule('/src/personal/ModelLogs.tsx')
  const render = detailed => portal('react-dom/server').renderToStaticMarkup(portal('react').createElement(ModelLogBody, {
    detail: { detailed, response: '<img src=x onerror="alert(1)">', request: 'request-payload',
      truncated: true, frame_count: 2, frames: [{ ms: 10, data: 'frame-payload' }] },
  }))
  const summary = render(false)
  assert.match(summary, /仅记录摘要/)
  assert.doesNotMatch(summary, /onerror|payload/)
  const full = render(true)
  assert.doesNotMatch(full, /<img|payload/)
  assert.match(full, /&lt;img/)
  assert.match(full, /流式输出 · 2/)
  assert.match(full, /超过限制/)
})
