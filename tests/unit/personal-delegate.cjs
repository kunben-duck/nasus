const { test } = require('node:test')
const assert = require('node:assert/strict')
const {
  fromDefaults, changeAddress, requestFor, position, latestActivities, stages, designChecks,
  clarificationHistory, designContinuation,
} = require('../../apps/portal/src/personal/delegation.ts')
const { supportsBrowser, reportCoverage } = require('../../apps/portal/src/personal/cycles.ts')

const design = { id: 'd1', project_id: 'p1', revision: 2, mode: 'auto', status: 'draft' }
const url = 'https://qa.example.org/app#/orders'

test('delegation sends one saved requirement revision with explicit authorization and no preselected cases', () => {
  const settings = fromDefaults({ url: ' ' + url + ' ' })
  assert.deepEqual(requestFor('p1', design, settings), {
    design_id: 'd1', design_revision: 2, url, authorized: true, browser_authorized: true,
    auto_bug: true, auto_regress: false, parallel_review: false, allow_writes: false,
    remember: true, model_planning: false, include_code: false,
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
    ['analysis', 'blocked', '需求评估'], ['planning', 'paused', '测试设计'],
    ['generation', 'running', '测试设计'], ['review', 'blocked', '用例复核'],
    ['admission', 'running', '用例复核'], ['execution', 'running', '测试执行'],
    ['execution', 'waiting_fix', '缺陷与报告'], ['execution', 'returned', '缺陷与报告'],
    ['execution', 'awaiting_signoff', '人工准出'],
  ]) assert.equal(stages[position(stage, status)], label)
  assert.equal(position('execution', 'released'), stages.length)
  assert(position('execution', 'stale') < stages.length)
})

test('clarifications pair only matching recent questions with the ordered answers, including repeated answers', () => {
  const answers = ['保留原值', '返回 200', '保留原值']
  const legacy = answers.map(answer => ({ answer }))
  assert.deepEqual(clarificationHistory({ answers }), legacy)
  const record = { stage: 'review', questions: ['字段如何处理？'], answer: '保留原值' }
  assert.deepEqual(clarificationHistory({ answers, clarifications: [record] }), [
    ...legacy.slice(0, 2), { ...record, stage: '用例复核' },
  ])
  assert.deepEqual(clarificationHistory({ answers, clarifications: [{ ...record, answer: '不匹配' }] }), legacy)
})

test('only an explicit server decision permits continuing a blocked design without a new answer', () => {
  const delegation = { stage: 'review', questions: ['请确认返回字段。'], can_continue: true }
  const cycle = { status: 'blocked', delegation }
  assert.deepEqual(designContinuation(cycle), { action: 'continue_design' })
  for (const status of ['queued', 'running', 'paused', 'stale', 'waiting_login', 'awaiting_signoff', 'released']) {
    assert.equal(designContinuation({ ...cycle, status }), undefined)
  }
  assert.equal(designContinuation({ ...cycle, delegation: { ...delegation, stage: 'execution' } }), undefined)
  for (const can_continue of [false, undefined, 'true']) {
    assert.equal(designContinuation({ ...cycle, delegation: { ...delegation, can_continue } }), undefined)
  }
  assert.deepEqual(designContinuation({ ...cycle, delegation: { stage: 'review', questions: [] } }), { action: 'retry' })
})

test('the shared progress panel presents current questions, prior replies and optional continuation separately', async t => {
  const path = require('node:path')
  const root = path.resolve(__dirname, '../../apps/portal')
  const portal = require('node:module').createRequire(path.join(root, 'package.json'))
  const { createElement } = portal('react')
  const { renderToStaticMarkup } = portal('react-dom/server')
  const server = await portal('vite').createServer({
    root, configFile: false, server: { middlewareMode: true, hmr: false, ws: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  })
  t.after(() => server.close())
  const { DelegateProgress } = await server.ssrLoadModule('/src/personal/DelegateProgress.tsx')
  const data = {
    stage: 'planning', design_revision: 1, requirement: '查询配送范围', criteria: [], risks: [], points: [],
    questions: ['检查哪个字段？', '预期取值是什么？'], issue: '本轮仍缺少判定依据',
    answers: ['上海', '仅检查配送'], clarifications: [
      { stage: 'analysis', questions: ['检查哪些业务？'], answer: '仅检查配送' },
    ],
  }
  function render(options, status = 'blocked') {
    const cycle = { status, cases: [], revision: 3, delegation: { ...data, ...options } }
    return renderToStaticMarkup(createElement(DelegateProgress, { cycle, disabled: false }))
  }
  const offered = render({ can_continue: true })
  assert.match(offered, /已补充 2 次/)
  assert.match(offered, /上海.*第 2 轮.*需求评估.*检查哪些业务？.*仅检查配送/s)
  assert.equal(offered.match(/仅检查配送/g).length, 1)
  assert.match(offered, /可以按已有信息继续.*上次评估的问题（无需重复回答）.*检查哪个字段？.*预期取值是什么？/s)
  assert.doesNotMatch(offered, /第 3 轮澄清/)
  assert.match(offered, /可以不补充.*原授权.*全部校验/s)
  assert.doesNotMatch(offered, /已识别出可执行的只读请求/)
  assert.match(offered, /<button type="button" class="primary">按已有信息继续<\/button>/)
  assert.match(offered, /disabled="">提交并继续/)
  assert.doesNotMatch(offered, /授权重试测试准备/)
  const legacy = render({ clarifications: undefined })
  assert.match(legacy, /第 3 轮澄清 · 2 项待核对.*本轮仍缺少判定依据.*检查哪个字段？.*预期取值是什么？/s)
  assert.match(legacy, /上海.*仅检查配送/s)
  assert.doesNotMatch(legacy, /按已有信息继续|授权重试测试准备|检查哪些业务？/)
  const retry = render({ questions: [], issue: '模型响应未知' })
  assert.match(retry, /模型响应未知.*授权重试测试准备/s)
  assert.doesNotMatch(retry, /按已有信息继续|提交并继续|textarea/)
  const permission = render({ requires_new_cycle: true, issue: '没有写入权限' })
  assert.match(permission, /没有写入权限.*打开原需求/s)
  assert.doesNotMatch(permission, /提交并继续|授权重试测试准备|textarea/)
  const resumed = render({ can_continue: true }, 'running')
  assert.match(resumed, /查看澄清记录/)
  assert.doesNotMatch(resumed, /按已有信息继续|提交并继续|textarea/)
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

test('report coverage counts frozen criteria separately from case totals and individual assertions', () => {
  const cases = [{ case_id: 'a', number: 'TC-1' }, { case_id: 'b', number: 'TC-2' }]
  const check = { case_id: 'a', step: 1, assertions: [3, 4], status: 'passed' }
  const report = { total: 2, passed: 1, failed: 1, unverified: 0, coverage: [
    { criterion: '查询', status: 'passed', checks: [check] },
    { criterion: '保存', status: 'failed', checks: [check, { case_id: 'b', step: 2, assertions: [5], status: 'failed' }] },
    { criterion: '回读', status: 'unverified', checks: [] },
  ] }
  const first = reportCoverage(report, cases)
  assert.deepEqual(first.counts, { passed: 1, failed: 1, unverified: 1 })
  assert.deepEqual(first.rows[1].checks[0], { ...check, number: 'TC-1' })
  assert.equal(first.rows[1].checks[1].number, 'TC-2')
  assert.deepEqual(first.rows[2].checks, [])
  const next = reportCoverage({ coverage: report.coverage.slice(0, 1) }, cases)
  assert.deepEqual(next.counts, { passed: 1, failed: 0, unverified: 0 })
  assert.equal(reportCoverage({ coverage: [] }, cases), undefined)
  assert.equal(reportCoverage({}, cases), undefined)
})

test('design checks use the admitted case snapshot and original step numbers, independent of execution', () => {
  const cases = [
    { case_id: 'a', number: 'TC-1', content: { steps: [{ expected: '初始值' }, { expected: '已保存' }] },
      steps: [{ action: 'open' }, { action: 'click' }, { action: 'expect_text' }] },
    { case_id: 'b', number: 'TC-2', content: { steps: [{ expected: 'HTTP 200' }] } },
  ]
  const data = { p6: true, stage: 'execution', coverage: [
    { criterion: '保存', checks: [{ case_id: 'b', step: 1 }, { case_id: 'a', step: 2 }] },
    { criterion: '加载', checks: [{ case_id: 'a', step: 1 }] },
    { criterion: '缺失', checks: [{ case_id: 'a', step: 0 }, { case_id: 'a', step: 3 }, { case_id: 'other', step: 1 }] },
  ] }
  const links = designChecks(data, cases)
  assert.deepEqual(links.get('保存'), [
    { number: 'TC-2', step: 1, expected: 'HTTP 200' },
    { number: 'TC-1', step: 2, expected: '已保存' },
  ])
  assert.deepEqual(links.get('加载'), [{ number: 'TC-1', step: 1, expected: '初始值' }])
  assert.deepEqual(links.get('缺失'), [])
  assert.equal(designChecks({ ...data, stage: 'admission' }, cases), undefined)
  assert.equal(designChecks({ stage: 'execution' }, cases), undefined)
  assert.equal(designChecks({ ...data, coverage: [] }, cases), undefined)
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
