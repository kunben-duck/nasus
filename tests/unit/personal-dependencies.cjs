const { test } = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')
const root = path.resolve(__dirname, '../../apps/portal')
const portal = require('node:module').createRequire(path.join(root, 'package.json'))
const { createElement } = portal('react')
const { renderToStaticMarkup } = portal('react-dom/server')

test('dependency view shows actual concurrency, prerequisites and only the replay prefix', async t => {
  const server = await portal('vite').createServer({
    root, configFile: false, server: { middlewareMode: true, hmr: false, ws: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  })
  t.after(() => server.close())
  const { DependencyGraph } = await server.ssrLoadModule('/src/personal/DependencyGraph.tsx')
  const rows = []
  function add(id, kind, text = '', detail = {}, role = 'analyst') {
    rows.push({ seq: rows.length + 1, activity_id: id, parent_activity_id: id === 'root' ? null : 'root',
      created_at: new Date(1000 * rows.length).toISOString(), role, label: id,
      kind, text, detail: JSON.stringify(detail) })
  }
  function render(end = rows.length) {
    return renderToStaticMarkup(createElement(DependencyGraph, {
      events: rows.slice(0, end), replay: true, onSelect() {},
    }))
  }
  add('root', 'activity.started')
  add('A', 'activity.started')
  add('B', 'activity.started')
  add('A', 'case.updated', '已保存', { id: '101' })
  add('A', 'case.updated', '已修订', { id: '101' })
  add('A', 'activity.completed')
  add('join', 'activity.pending')
  add('join', 'activity.dependencies', '', { requires: ['A', 'B', 'A'] })
  const waiting = render()
  assert.match(waiting, /已阻塞/)
  assert.match(waiting, /等待 B/)
  assert.match(waiting, /汇合 #2、#3/)
  assert.equal(waiting.match(/marker-end="[^"]*origin\)"/g).length, 3)
  assert.equal(waiting.match(/marker-end="[^"]*required\)"/g).length, 2)
  assert.match(waiting, /产物 1/)
  assert.match(waiting, /5 秒/) // B has been active for five seconds at this cursor.
  add('B', 'activity.completed')
  add('join', 'activity.started')
  add('join', 'activity.failed', '合并失败')
  const completed = render()
  assert.match(completed, /合并失败/)
  assert.doesNotMatch(completed, /已阻塞/)
  assert.equal(completed.match(/>并行</g).length, 2)
  assert.doesNotMatch(render(2), /并行|合并失败|汇合|已保存/)
  const review = '验收条件语义复核'
  add(review, 'activity.started', '', {}, 'reviewer')
  add(review, 'activity.dependencies', '', { requires: ['A', 'B'] }, 'reviewer')
  add(review, 'progress', '已关联 2 段原文', {}, 'reviewer')
  assert.match(render(), /#5 · 复核.*进行中.*验收条件语义复核.*已关联 2 段原文.*汇合 #2、#3/s)
  assert.doesNotMatch(render(rows.length - 1), /已关联 2 段原文/)
  add(review, 'activity.completed', '已核对验收条件')
  add('独立澄清复核', 'activity.started', '', {}, 'reviewer')
  add('独立澄清复核', 'activity.dependencies', '', { requires: [review] }, 'reviewer')
  add('独立澄清复核', 'progress', '复用历史澄清 2 项', {}, 'reviewer')
  assert.match(render(), /复核.*进行中.*独立澄清复核.*复用历史澄清 2 项/s)
  add('独立澄清复核', 'activity.completed', '已核对')
  add('增量需求分析', 'activity.started', '', {}, 'analyst')
  add('增量需求分析', 'activity.dependencies', '', { requires: ['独立澄清复核'] }, 'analyst')
  add('增量需求分析', 'progress', '仅分析受影响的验收条件', {}, 'analyst')
  assert.match(render(), /分析员.*进行中.*增量需求分析.*仅分析受影响的验收条件/s)
  assert.doesNotMatch(render(rows.length - 4), /增量需求分析/)
  add('增量需求分析', 'activity.completed')
  const beforeDesign = rows.length
  for (const [name, role, prior, summary] of [
    ['前置浏览器探索', 'analyst', '增量需求分析', '只读匹配需求内控件'],
    ['自主测试设计与策略推导', 'generator', '前置浏览器探索', '推导 AC-015 操作和断言'],
    ['独立场景分流', 'controller', '自主测试设计与策略推导', '保留未覆盖场景'],
  ]) {
    add(name, 'activity.started', name, {}, role)
    add(name, 'activity.dependencies', '', { requires: [prior] }, role)
    add(name, 'progress', summary, {}, role)
    assert.match(render(), new RegExp(name + '.*' + summary + '.*依赖 #', 's'))
    add(name, 'activity.completed')
  }
  assert.doesNotMatch(render(beforeDesign), /前置浏览器探索|策略推导|场景分流/)
})
