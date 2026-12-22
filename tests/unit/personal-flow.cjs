const test = require('node:test')
const assert = require('node:assert/strict')
const { projectFlow } = require('../../apps/portal/src/personal/flowProjection.ts')

function fixture() {
  const events = []
  const cycle = { id: 'p', delegation: {}, status: 'running', runs: [{ id: 'r1', kind: 'initial', build: 'v1' }] }
  let run = 'r1'
  const emit = (id, role, kind, label, data, parent) => {
    events.push({ seq: 10 + events.length * 2, task_id: 'p', turn_id: run, run_id: run,
      activity_id: id, role, kind, parent_activity_id: parent ?? (id === run ? null : run), label,
      text: label, detail: data ? JSON.stringify(data) : '' })
    return events.at(-1).seq
  }
  const begin = (id, kind) => {
    run = id
    return emit(id, 'controller', 'activity.started', 'nasus', { run_kind: kind })
  }
  const stage = (id, seq = Infinity, live = false) =>
    projectFlow(events, cycle, seq, live).stages.find(s => s.id === id)
  return { events, cycle, begin, emit, stage }
}

test('a new cycle has a full map, without fabricated activities or release evidence', () => {
  const { cycle, events } = fixture()
  const { stages } = projectFlow(events, cycle, 0, true)
  assert.deepEqual(stages.map(s => s.label), ['需求分析', '测试设计', '用例生成', '质量复核', '执行准备',
    '测试执行', '缺陷跟踪', '回归验证', '测试报告', '人工准出'])
  assert.ok(stages.every(s => !s.part && !s.list.length))
  assert.equal(stages.at(-1).state, '待开始')
  delete cycle.delegation
  assert.ok(projectFlow(events, cycle, 0, true).stages.slice(0, 5).every(s => s.state === '沿用用例'))
})

test('parallel work, structured checkpoints, a rollback and the corrected draft stay in one run', () => {
  const { begin, emit, stage, cycle } = fixture()
  begin('r1', 'initial')
  emit('a', 'analyst', 'activity.started', '需求质量与风险评估')
  emit('b', 'analyst', 'activity.started', '历史覆盖与代码影响')
  emit('a', 'analyst', 'activity.completed', '需求质量与风险评估')
  assert.equal(stage('analysis').state, '进行中')
  emit('b', 'analyst', 'activity.completed', '历史覆盖与代码影响')
  emit('s', 'reviewer', 'activity.started', '核对证据', { stage: 'semantic' })
  emit('s', 'reviewer', 'activity.completed', '核对证据')
  assert.equal(stage('analysis').part.nodes.size, 3)
  emit('d', 'generator', 'activity.started', '测试点设计与历史复用')
  emit('d', 'generator', 'activity.completed', '测试点设计与历史复用')
  emit('g', 'generator', 'activity.started', '用例生成 · 第 1 批')
  emit('g', 'generator', 'activity.completed', '用例生成 · 第 1 批')
  emit('q', 'reviewer', 'activity.started', '检查', { stage: 'review' })
  emit('q', 'reviewer', 'activity.failed', '覆盖不足')
  emit('repair', 'reviewer', 'activity.started', '修复', { stage: 'review', target: 'planning' })
  const correction = emit('repair', 'reviewer', 'activity.completed', '返回设计')
  emit('d2', 'generator', 'activity.started', '测试点设计与历史复用')
  emit('d2', 'generator', 'activity.completed', '测试点设计与历史复用')
  assert.equal(stage('planning', correction).state, '待重核')
  assert.equal(stage('generation', correction).state, '待重核')
  assert.equal(stage('review', correction).state, '修正中')
  assert.equal(stage('planning').state, '已完成')
  assert.equal(stage('review').part.corrections, 1)
  emit('r1', 'controller', 'activity.unknown', '需核对')
  assert.equal(stage('planning').state, '结果未知')
  cycle.status = 'waiting_login'
  assert.equal(stage('planning', Infinity, true).state, '等待登录')
  assert.equal(stage('planning', correction, false).state, '待重核')
})

test('a semantic repair and its source fallback remain inspectable after planning starts', () => {
  const { begin, emit, stage } = fixture()
  begin('r1', 'initial')
  emit('s', 'reviewer', 'activity.started', '验收语义一致性复核', { stage: 'semantic' })
  emit('s', 'reviewer', 'activity.completed', '验收语义一致性复核')
  emit('c', 'analyst', 'activity.started', '验收条件自主纠错', { stage: 'semantic', target: 'semantic' })
  const correction = emit('c', 'analyst', 'activity.completed', '验收条件自主纠错')
  emit('f', 'analyst', 'activity.started', '验收条件原文回退')
  const progress = emit('f', 'analyst', 'progress', 'AC-004 已恢复禁止重复提交的限制')
  emit('f', 'analyst', 'activity.completed', '验收条件原文回退')
  emit('p', 'generator', 'activity.started', '测试点设计与历史复用')
  assert.equal(stage('analysis', correction).state, '修正中')
  assert.equal(stage('analysis', progress, true).part.latest.last.text, 'AC-004 已恢复禁止重复提交的限制')
  assert.equal(stage('analysis').state, '已完成')
  assert.equal(stage('analysis').part.corrections, 1)
  assert.equal(stage('analysis').part.nodes.size, 3)
  assert.equal(stage('planning').state, '进行中')
})

test('a later regression reuses preparation but has its own browser, report and human gate', () => {
  const { begin, emit, stage, cycle, events } = fixture()
  begin('r1', 'initial')
  emit('r', 'reviewer', 'activity.started', '独立用例质量与覆盖复核')
  emit('r', 'reviewer', 'activity.completed', '独立用例质量与覆盖复核')
  emit('ui', 'browser', 'activity.started', '浏览器')
  emit('path', 'generator', 'browser.explore', '旧入口', {}, 'ui')
  emit('path', 'generator', 'activity.completed', '结束', {}, 'ui')
  emit('ui', 'browser', 'activity.failed', '未满足')
  emit('after', 'executor', 'activity.completed', '执行后检查')
  emit('triage', 'triage', 'activity.completed', '缺陷判定')
  emit('review', 'analyst', 'activity.completed', '回归覆盖复核')
  emit('report', 'report', 'report.created', '第一轮报告')
  const blocked = emit('gate', 'gate', 'activity.blocked', '仍有缺陷')
  const fresh = begin('r2', 'regression')
  emit('ui', 'browser', 'activity.started', '浏览器')
  emit('path', 'analyst', 'browser.explore', '新入口', {}, 'ui')
  const report = emit('report', 'report', 'activity.completed', '第二轮报告')
  assert.equal(stage('regression').part.runId, 'r2') // SSE arrived ahead of the cycle snapshot.
  cycle.runs.push({ id: 'r2', kind: 'regression', build: 'v2' })
  cycle.status = 'released'
  assert.equal(stage('release', fresh).state, '待开始')
  assert.equal(stage('report', fresh).part, undefined)
  assert.equal(stage('report', report).part.runId, 'r2')
  assert.equal(stage('execution').state, '有失败')
  assert.equal(stage('generation').state, '复用历史')
  assert.ok(stage('defects').part.nodes.has('review'))
  assert.equal(stage('regression', blocked).part, undefined)
  assert.equal(stage('release', blocked).state, '已阻塞')
  assert.ok(stage('regression').part.events.every(e => e.run_id === 'r2'))
  assert.ok(stage('execution').part.events.every(e => e.run_id === 'r1'))
  const wait = emit('gate', 'gate', 'activity.waiting', '等待签署')
  emit('gate', 'gate', 'activity.started', '人工准出', { action: 'sign' })
  assert.equal(stage('release', wait).state, '待签署')
  assert.equal(stage('release').state, '进行中')
  emit('gate', 'gate', 'release.signed', '签署')
  assert.equal(stage('release').state, '已签署')
  assert.equal(projectFlow(events, cycle, blocked, false).runs.size, 1)
})

test('manual return, pause and unrelated cycle events cannot masquerade as signoff', () => {
  const { begin, emit, stage, cycle, events } = fixture()
  begin('r1', 'initial')
  emit('gate', 'gate', 'activity.waiting', '待签署')
  emit('gate', 'gate', 'activity.started', '人工操作', { action: 'return' })
  emit('gate', 'gate', 'activity.completed', '退回')
  emit('x', 'gate', 'release.signed', '其他周期')
  events.at(-1).task_id = 'other'
  assert.equal(stage('release').state, '已退回')
  begin('r2', 'supplement')
  cycle.runs.push({ id: 'r2', kind: 'supplement', build: 'v1' })
  emit('ui', 'browser', 'activity.started', '执行补测')
  emit('r2', 'controller', 'activity.waiting', '暂停')
  assert.equal(stage('execution').state, '已暂停')
  assert.equal(stage('regression').state, '按需执行')
  assert.equal(stage('release').state, '待开始')
})
