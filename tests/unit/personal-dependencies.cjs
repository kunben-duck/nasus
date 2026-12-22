const { test } = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')
const root = path.resolve(__dirname, '../../apps/portal')
const portal = require('node:module').createRequire(path.join(root, 'package.json'))
const { createElement } = portal('react')
const { renderToStaticMarkup } = portal('react-dom/server')

async function renderer(t) {
  const server = await portal('vite').createServer({
    root, configFile: false, server: { middlewareMode: true, hmr: false, ws: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  })
  t.after(() => server.close())
  return server
}

test('delegated acceptance separates summaries and evidence and distinguishes billing uncertainty', async t => {
  const server = await renderer(t)
  const { DelegateProgress } = await server.ssrLoadModule('/src/personal/DelegateProgress.tsx')
  function render(fields) {
    const delegation = {
      stage: 'semantic', design_revision: 2, criteria: ['查询订单状态'], risks: [], points: [],
      questions: [], requirement: '订单 A01', answers: ['已发货'], ...fields,
    }
    const cycle = { delegation, status: 'blocked', cases: [
      { number: 'C-9', criterion_ids: ['AC-001'] }, { number: 'C-8', criterion_ids: ['AC-002'] },
    ] }
    return renderToStaticMarkup(createElement(DelegateProgress, { cycle }))
  }
  const legacy = render({})
  assert.match(legacy, /查询订单状态/)
  assert.doesNotMatch(legacy, /语义一致|重复计费/)
  assert.match(render({ unknown: true }), /重试可能重复计费/)
  assert.match(render({ questions: ['请确认订单号'] }), /提交并继续/)
  const verified = render({
    unknown: false,
    acceptance: [{ id: 'AC-001', description: '订单 A01 已发货', verification: 'semantic', evidence: [
      { text: '订单 A01', start: 0, end: 6 }, { text: '已发货', start: 7, end: 10 },
    ] }],
    repairs: [{ stage: 'review', target: 'generation', round: 1, reason: '补全预期' }],
  })
  assert.match(verified, /AC-001.*订单 A01 已发货.*语义一致 · 2 段原文/)
  assert.match(verified, /需求原文 · 第 1–6 字.*补充 1 · 第 1–3 字/)
  assert.match(verified, /关联用例 · C-9/)
  assert.match(verified, /第 1 轮 · 用例复核 → 返回用例生成.*补全预期/)
  assert.doesNotMatch(verified, /重复计费|C-8|查询订单状态/)
  const source = '同一订单不允许重复提交。'
  const conflict = '同一订单允许重复提交。'
  const question = '待付款订单可否再次提交？'
  const criterion = { id: 'AC-004', description: conflict, verification: 'pending',
    evidence: [{ text: source, start: 0, end: source.length }] }
  const blocked = render({ requirement: source + conflict, questions: ['AC-004 ' + question],
    acceptance: [{ ...criterion, verdict: 'clarify', issue_kind: 'conflict', reason: question,
      evidence: [...criterion.evidence, { text: conflict, start: source.length, end: source.length + conflict.length }] }],
  }).split('<fieldset').at(-1)
  assert.match(blocked, /AC-004 · 验收条件.*同一订单允许重复提交。.*原文证据.*同一订单不允许重复提交。.*同一订单允许重复提交。/)
  assert.match(blocked, /具体冲突.*待付款订单可否再次提交？.*补充说明.*提交并继续/)
  assert.equal(blocked.split(question).length, 2)
  const recovered = render({ requirement: source, acceptance: [{ ...criterion, description: source, verification: 'exact',
    original_description: conflict, correction_reason: '原文禁止重复提交', fallback: true }] })
  assert.match(recovered, /同一订单不允许重复提交。.*原文回退.*修正前.*同一订单允许重复提交。.*纠错原因.*原文禁止重复提交/)
  assert.doesNotMatch(recovered, /<textarea|提交并继续/)
})

test('dependency view shows actual concurrency, prerequisites and only the replay prefix', async t => {
  const server = await renderer(t)
  const { DependencyGraph } = await server.ssrLoadModule('/src/personal/DependencyGraph.tsx')
  const rows = []
  function add(id, kind, text = '', detail = {}) {
    rows.push({ seq: rows.length + 1, activity_id: id, parent_activity_id: id === 'root' ? null : 'root',
      created_at: new Date(1000 * rows.length).toISOString(), role: 'analyst', label: id,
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
})

test('browser replay presents each planner decision with its reason and without future evidence', async t => {
  const server = await renderer(t)
  // api.ts reads this meta tag on import. Server rendering must never fetch a frame.
  global.document = { querySelector() { return { content: 'offline' } } }
  t.after(() => { delete global.document })
  const { CycleBrowser } = await server.ssrLoadModule('/src/personal/CycleBrowser.tsx')
  const base = { task_id: 'c', run_id: 'r', activity_id: 'ui', label: '工单', role: 'browser',
    created_at: '2026-12-21T12:00:00Z' }
  const events = [{ ...base, seq: 1, kind: 'activity.started' }]
  function add(phase, text, role, step) {
    events.push({ ...base, seq: events.length + 1, role, parent_activity_id: 'ui', activity_id: role,
      kind: 'browser.explore', text, detail: JSON.stringify({ id: 'ui', step, case_id: 'case',
        phase, target: '标题', count: 2, field_value: 'private-value' }) })
  }
  add('memory', '仅用作历史参考', 'analyst', 1)
  add('layout', '弹窗内唯一可用控件', 'analyst', 2)
  add('replan', '输入框已改成下拉框', 'generator', 2)
  add('checkpoint', '工单已提交', 'reviewer', 3)
  function render(end, props) {
    return renderToStaticMarkup(createElement(CycleBrowser, { events: events.slice(0, end), runId: 'r', ...props }))
  }
  const replay = render(4, { replay: true })
  assert.match(replay, /应用记忆/)
  assert.match(replay, /2 项历史提示/)
  assert.match(replay, /视觉定位/)
  assert.match(replay, /定位调整 · 1/)
  assert.match(replay, /动态规划/)
  assert.match(replay, /输入框已改成下拉框/)
  assert.doesNotMatch(replay, /工单已提交|private-value/)
  assert.match(render(5, { compact: true }), /步骤核验/)
  assert.match(render(5, { compact: true, focus: { decision: 3 } }), /弹窗内唯一可用控件/)
})

test('cycle list scopes memory management to the active project, and exploration explains consent', async t => {
  const server = await renderer(t)
  global.document = { querySelector() { return { content: 'offline' } } }
  t.after(() => { delete global.document })
  const { Cycles } = await server.ssrLoadModule('/src/personal/TestCycles.tsx')
  const { ExploreOptions } = await server.ssrLoadModule('/src/personal/ExploreOptions.tsx')
  function list(projectId) {
    return renderToStaticMarkup(createElement(Cycles, { projectId, project: '工单', enabled: true, route: '' }))
  }
  assert.doesNotMatch(list(), /应用记忆/)
  const project = list('p1')
  assert.match(project, /应用记忆 · 管理本项目/)
  assert.match(project, /disabled=""[^>]*>清除应用记忆/)
  assert.doesNotMatch(project, /确认清除/)
  function settings(explore) {
    return renderToStaticMarkup(createElement(ExploreOptions, { options: { explore, visual_assist: false } }))
  }
  assert.match(settings(true), /写入需单独授权/)
  assert.match(settings(true), /允许分析模型辅助选路/)
  assert.doesNotMatch(settings(false), /允许分析模型辅助选路/)
})
