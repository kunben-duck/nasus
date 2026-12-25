const { test } = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')
const { createRequire } = require('node:module')
const { batchLimit, batchSetupRoute, initialBatch, planItem, planError, sameBatch, batchRequest } =
  require('../../apps/portal/src/personal/batchPlan.ts')
const { fromDefaults, requestFor } = require('../../apps/portal/src/personal/delegation.ts')

const pins = ['one', 'two', 'three'].map((design_id, i) => ({ design_id, design_revision: i + 1 }))
const designs = pins.map(pin => ({ id: pin.design_id, revision: pin.design_revision, project_id: 'p', mode: 'auto' }))
const rows = pins.map(planItem)
const settings = fromDefaults({ url: 'https://qa.example.org/login', allow_writes: true })

test('batch navigation preserves every selected revision and never sends authorization via the hash', () => {
  const refs = [...pins, { design_id: 'a/b,1:条件', design_revision: 8, allow_writes: true }]
  const route = batchSetupRoute(refs)
  assert.doesNotMatch(route, /allow_writes|authorized|example.org/)
  assert.deepEqual(initialBatch(route.split('/')[1]), [...pins, { design_id: 'a/b,1:条件', design_revision: 8 }])
  assert.deepEqual(initialBatch(), [])
  assert.equal(initialBatch('%:2,abc:,q:2:1').every(r => !r.design_id), true)
})

test('batch submission issues a single authorization for distinct current project requirements', () => {
  const plan = [rows[0], { ...rows[1], priority: 'high', depends_on: ['one'] }, rows[2]]
  const body = batchRequest('p', designs, plan, settings)
  const { design_id, design_revision, ...shared } = requestFor('p', designs[0], settings)
  assert.deepEqual(body, { ...shared, requirements: plan })
  assert.equal(body.allow_writes, false)
  assert.equal(body.authorized && body.browser_authorized, true)
  const scoped = batchRequest('p', designs, plan, { ...settings, browserServices: 'https://api.example.org' })
  assert.deepEqual(scoped, body)
  assert(!scoped.requirements.some(item => item.browser_origins))
  for (const change of [{ id: 'unknown' }, { revision: 9 }, { project_id: 'other' }, { mode: 'imported' }, { mode: 'delegated' }]) {
    assert.throws(() => batchRequest('p', [...designs.slice(0, 2), { ...designs[2], ...change }], rows, settings))
  }
  assert.throws(() => batchRequest('p', designs, rows, { ...settings, url: 'https://admin:secret@qa.example.org' }))
})

test('dependency validation rejects invalid references and cycles but accepts converging prerequisites', () => {
  const plan = deps => deps.map((depends_on, i) => ({ ...rows[i], depends_on }))
  assert.equal(planError(plan([[], ['one'], ['one', 'two']])), '')
  assert.equal(planError(plan([['three'], ['three'], []])), '')
  for (const invalid of [
    [[], ['missing']], [['one'], []], [[], ['one', 'one']], [['two'], ['three'], ['one']],
  ]) {
    assert.throws(() => batchRequest('p', designs, plan(invalid), settings))
  }
  assert.match(planError([rows[0], rows[0]]), /重复/)
  assert.match(planError([rows[0]]), /2 至 20/)
  const max = Array.from({ length: batchLimit }, (_, i) => planItem({ design_id: 'r' + i, design_revision: 1 }))
  assert.equal(planError(max), '')
  assert.match(planError([...max, rows[0]]), /2 至 20/)
})

test('a batch proposal can authorize only its complete set of pinned versions and only once', () => {
  const proposal = { ...pins[0], requirements: pins }
  const link = { task_id: 't-1', turn_id: 'turn-2' }
  const chat = { ...link, proposal }
  const reordered = rows.slice().reverse()
  const body = batchRequest('p', designs, reordered, settings, chat)
  assert.deepEqual(body.chat, link)
  assert.equal(body.ui_agent, undefined)
  assert.equal(body.ui_vision, undefined)
  assert.equal(body.ui_screenshot, undefined)
  const screenshot = { ui_agent: true, ui_controller_id: 'approved', ui_screenshot: true }
  assert.deepEqual(batchRequest('p', designs, reordered, { ...settings, ...screenshot }, chat), { ...body, ...screenshot })
  for (const ui_visual_id of ['', 'visual']) {
    const approval = { ...screenshot, ui_visual_id }
    const selected = batchRequest('p', designs, reordered, { ...settings, ...approval }, chat)
    assert.deepEqual(selected, { ...body, ...approval })
    assert(!selected.requirements.some(item => 'ui_visual_id' in item))
    assert.throws(() => batchRequest('p', designs, rows, { ...settings, ...approval, ui_screenshot: false }), /视觉模型/)
  }
  assert.throws(() => batchRequest('p', designs, reordered, { ...settings, ...screenshot, ui_vision: true }, chat),
    /只能选择一种/)
  assert.deepEqual(batchRequest('p', designs, reordered, { ...settings, ui_agent: true, ui_controller_id: 'approved', ui_vision: true }, chat),
    { ...body, ui_agent: true, ui_controller_id: 'approved', ui_vision: true })
  assert.deepEqual(batchRequest('p', designs, reordered, { ...settings, ui_agent: true, ui_controller_id: 'approved' }, chat),
    { ...body, ui_agent: true, ui_controller_id: 'approved' })
  assert.throws(() => requestFor('p', designs[0], settings, chat))
  assert.throws(() => batchRequest('p', designs, rows.slice(0, 2), settings, chat))
  assert.ok(!sameBatch([pins[0], pins[1], pins[1]], pins))
  for (const changed of [{ batch_id: 'issued' }, { cycle_id: 'issued' }, { requirements: undefined },
    { requirements: [pins[0], pins[1], { ...pins[2], design_revision: 4 }] }]) {
    assert.throws(() => batchRequest('p', designs, rows, settings, { ...link, proposal: { ...proposal, ...changed } }))
  }
})

test('the batch view separates blocked work from reports, verified coverage, re-executed cases and release', async t => {
  const root = path.resolve(__dirname, '../../apps/portal')
  const portal = createRequire(path.join(root, 'package.json'))
  const { createElement } = portal('react')
  const { renderToStaticMarkup } = portal('react-dom/server')
  const server = await portal('vite').createServer({
    root, configFile: false, server: { middlewareMode: true, hmr: false, ws: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  })
  t.after(() => server.close())
  global.document = { querySelector: () => ({ content: '' }) }
  t.after(() => { delete global.document })
  const { BatchReport } = await server.ssrLoadModule('/src/personal/CycleBatches.tsx')
  const ready = { status: 'awaiting_signoff', stage: 'execution', report_id: 'r', case_total: 1, passed: 1 }
  const batch = {
    id: 'group', title: '登录页回归', status: 'attention', total: 3, reported: 2, blocked: 1, passed_requirements: 2,
    browser_origins: ['https://api.example.org'],
    mixed_builds: true, criteria_checked: 2, criteria_total: 3, criteria_passed: 2, reused: 1,
    items: rows.map((row, i) => ({
      ...row, title: row.design_id, cycle_id: 'c' + i, reason: '', waiting_on: [], run_count: 1,
      ...(i ? ready : { status: 'blocked', stage: 'analysis', reason: '请确认入口地址' }),
      ...(i === 2 && { reused: 1, reuse_sources: ['c1'] }),
    })),
  }
  const html = renderToStaticMarkup(createElement(BatchReport, { project: 'P A', batch, path: 'batches/group' }))
  assert.match(html, /请确认入口地址/)
  assert.match(html, /Agent 只读.*旧版额外服务授权记录 · https:\/\/api.example.org（仅供查阅）/)
  assert.match(html, /已出报告 2 \/ 3 份/)
  assert.match(html, /暂无本轮有效报告/)
  assert.match(html, /已验证 2 项（66.7%）/)
  assert.match(html, /复用 1 条（来自第 2 项）/)
  assert.match(html, /构建标识不同/)
  assert.match(html, /#workspace\/P%20A\/cycles\/c2\/report/)
  assert.match(html, /下载汇总报告/)
  assert.doesNotMatch(html, /cycles\/c0\/report|签署准出/)
})
