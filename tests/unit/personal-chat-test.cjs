const { test } = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')
const { createRequire } = require('node:module')
const { fromDefaults, requestFor, matchesChat } = require('../../apps/portal/src/personal/delegation.ts')
const { cycleReadDelay, latestProblem, historyStatus } = require('../../apps/portal/src/personal/cycles.ts')
const { testInputError } = require('../../apps/portal/src/personal/tasks.ts')

const proposal = { design_id: 'd1', design_revision: 3 }
const chat = { task_id: 'task-3', turn_id: 'turn-7', proposal }
const design = { project_id: 'p', id: 'd1', revision: 3, mode: 'auto', status: 'draft', title: '查询订单' }

test('chat authorization pins one original turn and revision without inheriting permission', () => {
  const settings = fromDefaults({ url: 'https://qa.example.org/', allow_writes: true, authorized: true })
  const standard = requestFor('p', design, settings)
  const body = requestFor('p', design, settings, chat)
  assert.deepEqual(body, { ...standard, chat: { task_id: 'task-3', turn_id: 'turn-7' } })
  assert.equal(body.allow_writes, false)
  for (const edited of [{ revision: 4 }, { id: 'other' }, { project_id: 'different' }]) {
    assert.throws(() => requestFor('p', { ...design, ...edited }, settings, chat))
  }
  for (const replacement of [{ task_id: '' }, { turn_id: '' }, { proposal: { ...proposal, cycle_id: 'started' } }]) {
    assert.throws(() => requestFor('p', design, settings, { ...chat, ...replacement }))
  }
})

test('the test shortcut accepts plain text, multiple distinct requirement references or a document', () => {
  const shortcut = { intent: 'delegate' }
  const requirement = { kind: 'requirement', id: 'first' }
  assert.equal(testInputError(shortcut, [], false), '')
  assert.equal(testInputError(shortcut, [], true), '')
  assert.equal(testInputError(shortcut, [requirement], false), '')
  assert.equal(testInputError(shortcut, [requirement, { ...requirement, id: 'second' }], false), '')
  assert(testInputError(shortcut, [requirement], true))
  assert(testInputError(shortcut, [requirement, requirement], false))
  assert(testInputError(shortcut, [{ kind: 'case' }], false))
  assert(testInputError({ ...shortcut, comparison: {} }, [], false))
  assert.equal(testInputError({ comparison: {} }, [{ kind: 'case' }], true), '')
})

test('a cycle must have both the same chat turn and the same requirement version', () => {
  const cycle = { chat: { task_id: chat.task_id, turn_id: chat.turn_id }, delegation: proposal }
  assert(matchesChat(cycle, chat))
  assert(!matchesChat({ ...cycle, chat: undefined }, chat))
  assert(!matchesChat({ ...cycle, delegation: undefined }, chat))
  assert(!matchesChat(cycle, { ...chat, task_id: 'other' }))
  assert(!matchesChat(cycle, { ...chat, turn_id: 'other' }))
  assert(!matchesChat(cycle, { ...chat, proposal: { ...proposal, design_revision: 4 } }))
})

test('the card surfaces a failure before unverified results and clears earlier reasons on regression', () => {
  const failed = { case_id: 'b', status: 'failed', summary: '状态码不符' }
  const unverified = { case_id: 'a', status: 'unverified', summary: '未找到控件' }
  const cycle = { cases: [{ case_id: 'b', number: 'TC-2', content: { title: '查询' } }],
    runs: [{ results: [unverified, failed] }] }
  assert.equal(latestProblem(cycle), '失败 · TC-2 · 查询 · 状态码不符')
  cycle.runs.push({ results: [unverified] })
  assert.equal(latestProblem(cycle), '未验证 · a · 未找到控件')
  cycle.runs.push({ results: [{ case_id: 'b', status: 'passed' }] })
  assert.equal(latestProblem(cycle), undefined)
})

test('P24 detail retry syncs sidebar on linked status changes without reacting to progress polling', () => {
  const cycle = { id: 'c1', project_id: 'p', chat, status: 'blocked' }
  const observed = value => historyStatus(value, 'p', 'c1')
  assert.equal(observed(undefined), undefined)
  assert.equal(observed({ ...cycle, chat: undefined }), undefined)
  assert.equal(observed({ ...cycle, project_id: 'different' }), undefined)
  assert.equal(observed({ ...cycle, id: 'old' }), undefined)
  assert.equal(observed({ ...cycle, chat: undefined, batch_id: 'group' }), 'blocked')
  const changes = ['blocked', 'blocked', 'queued', 'running', 'running', 'awaiting_signoff', 'awaiting_signoff']
    .map((status, revision) => observed({ ...cycle, status, revision }))
    .filter((status, i, rows) => !i || status !== rows[i - 1])
  assert.deepEqual(changes, ['blocked', 'queued', 'running', 'awaiting_signoff'])
})

test('inline cycle reads continue for active work and automatic regression only', () => {
  for (const status of ['running', 'queued']) assert.equal(cycleReadDelay({ status }, true), 1300)
  assert.equal(cycleReadDelay({ status: 'waiting_fix', auto_regress: true }, true), 5000)
  for (const status of ['paused', 'blocked', 'waiting_login', 'waiting_fix', 'awaiting_issue', 'awaiting_signoff',
    'returned', 'stale', 'released']) assert.equal(cycleReadDelay({ status }, true), undefined)
  assert.equal(cycleReadDelay({ status: 'paused' }, false), 5000)
  assert.equal(cycleReadDelay({ status: 'released' }, false), undefined)
})

test('chat offers JSON-only models a separate proposal, restores attached cycles and keeps sign-off in details', async t => {
  const root = path.resolve(__dirname, '../../apps/portal')
  const portal = createRequire(path.join(root, 'package.json'))
  const { createElement: element } = portal('react')
  const { renderToStaticMarkup: render } = portal('react-dom/server')
  const server = await portal('vite').createServer({
    root, configFile: false, server: { middlewareMode: true, hmr: false, ws: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  })
  t.after(() => server.close())
  global.document = { querySelector: () => ({ content: '' }) }
  t.after(() => { delete global.document })
  const { TaskPanel } = await server.ssrLoadModule('/src/personal/TaskPanel.tsx')
  const { FileImport } = await server.ssrLoadModule('/src/personal/FileImport.tsx')
  const { ResourcePicker } = await server.ssrLoadModule('/src/personal/ResourcePicker.tsx')
  const { I18nProvider } = await server.ssrLoadModule('/src/shared/i18n/I18nProvider.tsx')
  const { ChatTest } = await server.ssrLoadModule('/src/personal/ChatTest.tsx')
  const { ReportView, RunControls } = await server.ssrLoadModule('/src/personal/TestCycles.tsx')
  const props = { project: '项目 A', projectId: 'p', designs: [design], busy: false,
    models: [{ id: 'json', name: 'JSON', active: true }], config: { capabilities: {} } }
  for (const options of [{ mode: 'auto' }, { mode: 'auto', intent: 'delegate' }]) {
    const form = render(element(I18nProvider, null, element(TaskPanel, {
      ...props, options, prompt: '请帮我全程测试，点击查询后，页面显示订单',
    })))
    assert.match(form, options.intent ? /class="primary">准备全程测试/ : /class="primary">开始任务/)
    assert.doesNotMatch(form, /授权并开始全程测试/)
  }
  const pending = render(element(ChatTest, { ...props, chat, latest: true }))
  assert.match(pending, /设置环境并核对授权/)
  assert.match(pending, /尚未执行/)
  assert.doesNotMatch(pending, /打开周期详情/)
  const invalid = render(element(ChatTest, { ...props, designs: [{ ...design, revision: 4 }], chat, latest: true }))
  assert.match(invalid, /本轮需求版本已失效/)
  assert.doesNotMatch(invalid, /设置环境并核对授权/)
  const bound = { ...chat, proposal: { ...proposal, cycle_id: 'cycle-8', summary: '通过 3/4，失败 1' } }
  const collapsed = render(element(ChatTest, { ...props, chat: bound, latest: false }))
  assert.match(collapsed, /通过 3\/4，失败 1/)
  assert.match(collapsed, /#workspace\/%E9%A1%B9%E7%9B%AE%20A\/cycles\/cycle-8/)
  assert.doesNotMatch(collapsed, /正在读取测试进度|设置环境并核对授权/)
  const designs = [design, { ...design, id: 'd2', title: '检查配送' }]
  const requirements = designs.map(d => ({ design_id: d.id, design_revision: d.revision }))
  const multiple = { ...chat, proposal: { ...proposal, requirements } }
  const group = render(element(ChatTest, { ...props, designs, chat: multiple, latest: true }))
  assert.match(group, /批量测试提案 · 2 条需求/)
  assert.match(group, /查询订单.*检查配送.*设置环境并核对授权/s)
  const staleGroup = render(element(ChatTest, { ...props, chat: multiple, latest: true }))
  assert.match(staleGroup, /需求版本已失效/)
  assert.doesNotMatch(staleGroup, /设置环境并核对授权/)
  const batch = { ...chat, proposal: { ...multiple.proposal, batch_id: 'batch-1', summary: '已出报告 1/2' } }
  const restored = render(element(ChatTest, { ...props, chat: batch, latest: false }))
  assert.match(restored, /已出报告 1\/2/)
  assert.match(restored, /#workspace\/%E9%A1%B9%E7%9B%AE%20A\/cycles\/batch\/batch-1/)
  assert.doesNotMatch(restored, /设置环境并核对授权/)
  const resources = designs.map(d => ({ kind: 'requirement', title: d.title, id: d.id, revision: d.revision }))
  const multiInput = render(element(I18nProvider, null, element(TaskPanel, {
    ...props, designs, options: { mode: 'auto', intent: 'delegate', resources }, prompt: '',
  })))
  assert.match(multiInput, /class="primary">准备批量测试/)
  assert.doesNotMatch(multiInput, /role="alert"/)
  const picker = render(element(ResourcePicker, { ...props, initial: resources, requirementsOnly: true }))
  assert.match(picker, /已选 2 \/ 20/)
  assert.doesNotMatch(picker, /<button[^>]*>用例</)
  for (const mode of ['attachment', 'requirement']) {
    assert.match(render(element(FileImport, { ...props, mode })), /<input[^>]*type="file"[^>]*multiple=/)
  }
  assert.doesNotMatch(render(element(FileImport, { ...props, mode: 'cases' })), /multiple=/)
  const report = { id: 'r', markdown: '本轮结果', eligible: true, blockers: [] }
  const run = { id: 'run', build: '1', report }
  const view = { cycle: { status: 'awaiting_signoff', build: '1', history: [] }, run, latest: true }
  assert.match(render(element(ReportView, view)), /签署准出/)
  const incomplete = render(element(ReportView, { ...view,
    cycle: { ...view.cycle, delegation: { deferred_questions: ['未确定计数规则'] } } }))
  assert.match(incomplete, /存在覆盖缺口，不能准出/)
  assert.doesNotMatch(incomplete, /签署准出/)
  assert.doesNotMatch(render(element(ReportView, { ...view, readOnly: true })), /签署准出|退回补测/)
  const coverage = [{ criterion: '搜索订单', status: 'passed', checks: [] }]
  const cycle = { ...view.cycle, cases: [], delegation: {
    criteria: ['搜索订单'], acceptance: [{ id: 'AC-001', statement: '按编号查询订单' }],
  } }
  const summary = render(element(ReportView, { ...view, cycle, run: { ...run, report: { ...report, coverage } } }))
  assert.match(summary, /AC-001.*按编号查询订单/s)
  const old = { ...cycle, delegation: { ...cycle.delegation, criteria: ['旧条件'] } }
  const historical = render(element(ReportView, { ...view, cycle: old, run: { ...run, report: { ...report, coverage } } }))
  assert.match(historical, /搜索订单/)
  assert.doesNotMatch(historical, /AC-001|按编号查询订单/)
  const watching = unverified => render(element(RunControls, { cycle: {
    status: 'waiting_fix', auto_regress: true, cases: [], runs: [{ report: { unverified } }],
  } }))
  assert.match(watching(1), /暂停.*重试当前构建.*新构建回归/)
  assert.doesNotMatch(watching(0), /重试当前构建/)
})
