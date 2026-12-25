const { test } = require('node:test')
const assert = require('node:assert/strict')
const { logPath, logSources, nodeLogTarget, uiProbeLogTarget, totalTokens, asText } = require('../../apps/portal/src/personal/modelLogData.ts')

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

async function renderer(t) {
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
  return { server, render: (component, props) => portal('react-dom/server').renderToStaticMarkup(
    portal('react').createElement(component, props)) }
}

test('UI compatibility check is opt-in and displays independent text and image outcomes', async t => {
  const { server, render } = await renderer(t)
  const { UiCompatibility, UiSummary } = await server.ssrLoadModule('/src/personal/UiCompatibility.tsx')
  const { ModelSettings } = await server.ssrLoadModule('/src/personal/ModelSettings.tsx')
  const closed = render(ModelSettings, { models: [{ id: 'id', name: '已保存', model: 'model', url: 'https://test.invalid' }] })
  assert.match(closed, /aria-expanded="false".*UI 兼容性自检/s)
  assert.doesNotMatch(closed, /开始自检/)
  const panel = render(UiCompatibility, { modelId: 'id' })
  assert.match(panel, /不发送业务数据.*合成示意图.*开始自检.*最多 2 次调用，可能计费.*查看自检日志/s)
  assert.doesNotMatch(panel, /checked=/)
  const profile = { preferred: 'plain', json_mode: 'unstable', plain: 'accepted', image: 'rejected' }
  assert.match(render(UiSummary, { profile }), /优先普通文本.*JSON 不稳定.*普通文本可用.*图片不支持/s)
  const results = [{ feature: 'json_mode', status: 'unstable', message: '空对象' },
    { feature: 'plain', status: 'accepted', message: '复查' },
    { feature: 'image', status: 'rejected', message: '拒绝图片' }]
  const report = render(UiCompatibility, { modelId: 'id', report: { profile, results } })
  assert.match(report, /空对象.*普通文本.*复查.*拒绝图片.*关闭图片发送/s)
  assert.doesNotMatch(report, /本次未确认可用模式/)
})

test('UI probe logs filter by saved model ID and distinguish gateways serving the same model', async t => {
  const { server, render } = await renderer(t)
  const { ModelLogFilters } = await server.ssrLoadModule('/src/personal/ModelLogs.tsx')
  const models = ['01234567aaaa', '01234567bbbb'].map(id =>
    ({ id, name: '主控', model: 'shared', url: 'http://private-' + id + '/v1' }))
  const filters = uiProbeLogTarget(models[1].id)
  assert.deepEqual(filters, { source: 'probe', role: 'controller', model_id: '01234567bbbb' })
  assert.equal(logPath(filters, 12), 'model-logs?role=controller&source=probe&model_id=01234567bbbb&before=12')
  assert.equal(logPath({ ...filters, model_id: '' }), 'model-logs?role=controller&source=probe')
  const markup = render(ModelLogFilters, { filters, space: { models, tasks: [], designs: [], projects: [] } })
  assert.match(markup, /aria-expanded="true".*name="model_id".*全部模型配置.*主控 · 01234567aaaa · shared/s)
  assert.match(markup, /value="01234567bbbb" selected="">主控 · 01234567bbbb · shared/)
  assert.doesNotMatch(markup, /private-/)
})

test('summary mode never renders bodies, and detailed model replies render inert markup', async t => {
  const { server, render: markup } = await renderer(t)
  const { ModelLogBody } = await server.ssrLoadModule('/src/personal/ModelLogs.tsx')
  const render = detailed => markup(ModelLogBody, {
    detail: { detailed, response: '<img src=x onerror="alert(1)">', request: 'request-payload',
      truncated: true, frame_count: 2, frames: [{ ms: 10, data: 'frame-payload' }] },
  })
  const summary = render(false)
  assert.match(summary, /仅记录摘要/)
  assert.doesNotMatch(summary, /onerror|payload/)
  const full = render(true)
  assert.doesNotMatch(full, /<img|payload/)
  assert.match(full, /&lt;img/)
  assert.match(full, /流式输出 · 2/)
  assert.match(full, /超过限制/)
})
