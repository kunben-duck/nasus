const { before, after, test } = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')
const root = path.resolve(__dirname, '../../apps/portal')
const portal = require('node:module').createRequire(path.join(root, 'package.json'))
const { createElement } = portal('react')
const { renderToStaticMarkup } = portal('react-dom/server')

let server, ExplorationPath
before(async () => {
  server = await portal('vite').createServer({
    root, configFile: false, server: { middlewareMode: true, hmr: false, ws: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  })
  ExplorationPath = (await server.ssrLoadModule('/src/personal/ExplorationPath.tsx')).ExplorationPath
})
after(() => server?.close())

function render(events, replay = false) {
  return renderToStaticMarkup(createElement(ExplorationPath, { events, replay, onSelect() {}, onFocus() {} }))
}
function row(seq, activity_id, kind, detail = {}) {
  return { seq, activity_id, task_id: 'cycle1', run_id: 'run1', label: '配送查询',
    role: 'browser', kind, text: '', detail: JSON.stringify(detail) }
}
function decision(seq, phase, text, step = 1, more = {}) {
  return { ...row(seq, 'planner', 'browser.explore', { id: 'ui', case_id: 'order', step, target: '查询',
    phase, ...more }), parent_activity_id: 'ui', role: 'generator', text }
}
function frame(seq, phase, extra = {}) {
  return row(seq, 'ui', 'browser.frame', { id: 'ui', source: 'playwright', index: seq, step: 1,
    result: 'info', has_image: true, action: '点击查询', phase, ...extra })
}

test('path connects validated decisions and frames in event order, including dead ends and corrections', () => {
  const events = [
    row(1, 'ui', 'activity.started'), decision(2, 'navigate', '打开原入口', 1, { label: '旧菜单' }),
    frame(3, 'live'), decision(4, 'recover', '菜单已调整'), decision(5, 'replan', '重新规划'),
    decision(6, 'navigate', '找到入口', 1, { label: '物流配送' }), frame(7, 'before'),
    decision(8, 'checkpoint', '核对查询结果'), frame(9, 'after', { result: 'passed', assertion: '可配送' }),
    decision(10, 'stop', '缺少可见控件', 2), frame(11, 'after', { step: 2, result: 'unverified', has_image: false }),
    row(12, 'ui', 'activity.unknown'),
  ]
  const early = render(events.slice(0, 5), true)
  assert.match(early, /跟随回放/)
  assert.match(early, /旧菜单.*菜单已调整.*重新规划/)
  assert.doesNotMatch(early, /物流配送|缺少可见控件|未验证|核对查询结果/)
  const complete = render(events)
  assert.deepEqual(Array.from(complete.matchAll(/data-seq="(\d+)"/g), m => Number(m[1])), [2,3,4,5,6,7,8,9,10,11])
  assert.match(complete, /操作前.*步骤核验.*操作后.*通过.*可配送/)
  assert.match(complete, /步骤 2.*停止探索.*未验证.*无截图.*查看记录/)
  assert.match(complete, /节点输出.*查看决策.*查看画面/)
})

test('path isolates builds and concurrent attempts, rejects malformed details and keeps empty history honest', () => {
  const events = [
    row(1, 'ui', 'activity.started'), row(2, 'parallel', 'activity.started'),
    decision(3, 'plan', '核对目标', 1, { field_value: 'secret-form-value' }),
    { ...decision(4, 'navigate', 'other-build'), run_id: 'run2' },
    decision(5, 'unknown', 'bad-decision'), decision(6, 'navigate', 'wrong-parent', 1, { id: 'parallel' }),
    { ...decision(7, 'plan', 'wrong-case'), detail: '{' }, frame(8, 'before', { action: 'bad-id', id: 'other' }),
    { ...decision(9, 'plan', 'different-case', 1, { id: 'parallel' }), parent_activity_id: 'parallel' },
  ]
  const html = render(events)
  assert.match(html, /核对目标/)
  assert.match(html, /1\. 配送查询.*2\. 配送查询/)
  assert.doesNotMatch(html, /secret-form-value|other-build|bad-decision|wrong-parent|wrong-case|bad-id|different-case/)
  assert.match(render([]), /暂无浏览器探索或操作记录/)
  assert.match(render(events.slice(0, 2)), /等待浏览器探索或操作记录/)
  assert.match(render(events.slice(0, 2), true), /回放至此尚无/)
})

test('path groups repeated live captures but preserves step boundaries, decisions and final results', () => {
  const events = [
    row(1, 'ui', 'activity.started'), frame(2, 'before'),
    ...Array.from({ length: 600 }, (_, i) => frame(i + 3, 'live')),
    decision(603, 'match', '找到控件'), frame(604, 'live'), frame(605, 'live', { action: '切换页面' }),
    frame(606, 'after', { result: 'failed', assertion: '与预期不符' }),
  ]
  const html = render(events)
  assert.equal(html.match(/class="epPoint"/g).length, 6)
  assert.match(html, /600 帧 · 第 602 帧.*找到控件.*第 604 帧.*切换页面.*失败.*与预期不符/)
})
