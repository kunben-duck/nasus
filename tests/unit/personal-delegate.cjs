const { test } = require('node:test')
const assert = require('node:assert/strict')
const {
  fromDefaults, changeAddress, requestFor, position, latestActivities, stages, evidenceLocator,
  acceptanceLabel, clarificationDetails,
} = require('../../apps/portal/src/personal/delegation.ts')
const { supportsBrowser } = require('../../apps/portal/src/personal/cycles.ts')

const design = { id: 'd1', project_id: 'p1', revision: 2, mode: 'auto', status: 'draft' }
const url = 'https://qa.example.org/app#/orders'

test('delegation sends one saved requirement revision with explicit authorization and no preselected cases', () => {
  const settings = fromDefaults({ url: ' ' + url + ' ' })
  assert.deepEqual(requestFor('p1', design, settings), {
    design_id: 'd1', design_revision: 2, url, authorized: true, browser_authorized: true,
    auto_bug: true, auto_regress: false, parallel_review: false, allow_writes: false,
    remember: true, model_planning: false, include_code: false, explore: true, visual_assist: false,
  })
  for (const invalid of [{ id: '' }, { revision: 0 }, { project_id: 'p2' }, { mode: 'imported' }, { mode: 'delegated' }]) {
    assert.throws(() => requestFor('p1', { ...design, ...invalid }, settings), /项目/)
  }
  for (const address of ['', 'ftp://qa.example.org', 'https://x:y@qa.example.org', url + '?token=secret']) {
    assert.throws(() => requestFor('p1', design, { ...settings, url: address }))
  }
})

test('the project template never reauthorizes writes and cannot provide an old build or title', () => {
  const settings = fromDefaults({
    url, environment: ' QA ', build_path: '/version', build_field: 'release', auto_regress: true,
    auto_bug: false, include_code: true, parallel_review: true, model_planning: true,
    allow_writes: true, title: 'old', build: 'old', authorized: true, browser_authorized: true,
  })
  assert.equal(settings.allow_writes, false)
  assert.equal(settings.target.title, '')
  assert.equal(settings.target.build, '')
  assert(!('authorized' in settings) && !('browser_authorized' in settings))
  const result = requestFor('p1', design, { ...settings, remember: false })
  assert(!result.remember && !result.auto_bug && !result.allow_writes)
  assert(result.include_code && result.model_planning && result.parallel_review && result.auto_regress)
  assert.equal(result.environment, 'QA')
  assert.equal(result.build_field, 'release')
  assert.equal(result.build_path, '/version')
  assert.equal(result.build, undefined)
})

test('changing the target drops write permission and requires a new build probe', () => {
  const settings = fromDefaults({ url, environment: 'QA', build_path: '/version', build_field: 'release', auto_regress: true })
  settings.allow_writes = true
  settings.target.build = 'qa-12'
  const updated = changeAddress(settings, 'http://localhost:3333')
  const body = requestFor('p1', design, updated)
  assert.equal(body.url, 'http://localhost:3333')
  assert(!body.allow_writes && !body.auto_regress)
  assert(!body.build && !body.build_path && !body.build_field && !body.environment)
  updated.target.auto_regress = true
  assert.throws(() => requestFor('p1', design, updated), /构建检查路径/)
})

test('workflow retains the blocked stage and reserves completion for an actual release', () => {
  for (const [stage, status, label] of [
    ['analysis', 'blocked', '需求评估'], ['semantic', 'running', '需求评估'], ['planning', 'paused', '测试设计'],
    ['generation', 'running', '测试设计'], ['review', 'blocked', '用例复核'],
    ['admission', 'running', '用例复核'], ['execution', 'running', '测试执行'],
    ['execution', 'waiting_fix', '缺陷与报告'], ['execution', 'returned', '缺陷与报告'],
    ['execution', 'awaiting_signoff', '人工准出'],
  ]) assert.equal(stages[position(stage, status)], label)
  assert.equal(position('execution', 'released'), stages.length)
  assert(position('execution', 'stale') < stages.length)
})

test('acceptance citations refer to the exact code points of the frozen source and each clarification', () => {
  const locate = evidenceLocator({ requirement: '📦订单', answers: ['已提交', '不得删除'] })
  assert.equal(locate({ start: 1, end: 3, text: '订单' }), '需求原文 · 第 2–3 字')
  assert.equal(locate({ start: 4, end: 5, text: '已' }), '补充 1 · 第 1 字')
  assert.equal(locate({ start: 8, end: 12, text: '不得删除' }), '补充 2 · 第 1–4 字')
  assert.match(locate({ start: 1, end: 7, text: '订单\n已提交' }), /需求原文.*补充 1/)
  for (const [start, end] of [[-1, 2], [1, 2], [1, 15], [2, 2], [1.2, 3]]) {
    assert.equal(locate({ start, end, text: '订单' }), '原文位置待核对')
  }
})

test('a delegated cycle keeps the node view until there is an actual browser case', () => {
  const cycle = { auto_ui: true, delegation: { stage: 'analysis' }, cases: [] }
  assert(!supportsBrowser(cycle))
  cycle.delegation.stage = 'execution'
  cycle.cases.push({ steps: [{ method: 'GET' }] })
  assert(!supportsBrowser(cycle))
  cycle.cases.push({ auto_ui: true, steps: [] })
  assert(supportsBrowser(cycle))
})

test('semantic gaps and conflicts show once beside their evidence without discarding other questions', () => {
  const conflict = { id: 'AC-004', verdict: 'clarify', issue_kind: 'conflict', reason: '重复提交应允许还是拒绝？' }
  const missing = { id: 'AC-005', verdict: 'clarify', issue_kind: 'missing', reason: '拒绝时提示什么？' }
  const unsupported = { id: 'AC-003', verdict: 'unsupported', reason: '提交限制被写反' }
  const questions = ['AC-004 重复提交应允许还是拒绝？', 'AC-005 拒绝时提示什么？', 'AC-004 是否适用于草稿？']
  assert.deepEqual(clarificationDetails({ acceptance: [unsupported, conflict, missing], questions }),
    { issues: [conflict, missing], questions: [questions[2]] })
  assert.deepEqual(clarificationDetails({ questions }), { issues: [], questions })
  assert.equal(acceptanceLabel(conflict), '具体冲突')
  assert.equal(acceptanceLabel(missing), '缺少信息')
  assert.equal(acceptanceLabel({ verdict: 'clarify' }), '需要核对')
})

test('technical failures, pending corrections and exact fallbacks are distinct from verified rewrites', () => {
  const correction = { original_description: '同一订单可以重复提交' }
  assert.deepEqual(clarificationDetails({ acceptance: [correction], questions: [] }), { issues: [], questions: [] })
  assert.equal(acceptanceLabel({ ...correction, verdict: 'unsupported' }), '与原文不符')
  assert.equal(acceptanceLabel({ ...correction, verification: 'pending' }), '待语义复核')
  assert.equal(acceptanceLabel({ ...correction, verification: 'semantic' }), '已自主纠错 · 语义一致')
  assert.equal(acceptanceLabel({ ...correction, verification: 'exact', fallback: true }), '原文回退 · 原文一致')
  assert.equal(acceptanceLabel({ verification: 'exact' }), '原文一致')
})

test('inline activities track the selected run, retain node state, and exclude frame and dependency payloads', () => {
  const node = { activity_id: 'a', run_id: 'new', label: '需求评估', kind: 'activity.started', text: '读取需求' }
  assert.deepEqual(latestActivities([
    node, { ...node, activity_id: 'b', label: '历史检索' },
    { ...node, kind: 'progress', text: '分析中' },
    { ...node, kind: 'activity.dependencies', text: '关系图' },
    { ...node, kind: 'browser.frame', text: '画面' },
    { ...node, run_id: 'old', kind: 'activity.completed', text: '上轮结果' },
  ], 'new'), [
    ['a', { label: '需求评估', detail: '分析中', state: 'activity.started' }],
    ['b', { label: '历史检索', detail: '读取需求', state: 'activity.started' }],
  ])
})

test('concurrent output fragments stay with their own node and message', () => {
  const a = { activity_id: 'a', label: '分析', run_id: 'r', kind: 'output.delta', item_id: 'answer' }
  const b = { ...a, activity_id: 'b', label: '用例' }
  const updates = [{ ...a, text: '配送' }, { ...b, text: '校验' }, { ...a, text: '范围' }, { ...b, text: '地址' }]
  assert.deepEqual(latestActivities(updates, 'r').map(([, node]) => node.detail), ['校验地址', '配送范围'])
  assert.equal(latestActivities([...updates, { ...a, item_id: 'next', text: '已复核' }], 'r')[0][1].detail, '已复核')
})
