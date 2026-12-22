const { test } = require('node:test')
const assert = require('node:assert/strict')
const { fromDefaults, changeAddress, requestFor } = require('../../apps/portal/src/personal/delegation.ts')
const { browserSelection, browserTracks, readExploration, explorationEvent, isAdjustment, exploreLabels } =
  require('../../apps/portal/src/personal/browserTracks.ts')

test('full tests default to exploration, and layout sharing is scoped to an explicit choice', () => {
  const design = { id: 'd1', revision: 1, project_id: 'p1' }
  const send = options => requestFor('p1', design, options)
  const defaults = { url: 'https://example.org/', visual_assist: true }
  const initial = fromDefaults(defaults)
  assert.equal(send(initial).explore, true)
  assert.equal(send(initial).visual_assist, false)
  assert.equal(send(fromDefaults({ ...defaults, explore: false })).explore, false)
  const authorized = { ...initial, visual_assist: true }
  assert.equal(send(authorized).visual_assist, true)
  assert.equal(send({ ...authorized, explore: false }).visual_assist, false)
  assert.equal(send(changeAddress(authorized, 'https://example.org/app')).visual_assist, false)
})

function row(seq, activity_id, kind, props = {}) {
  return {
    seq, task_id: 'cycle', activity_id, run_id: 'r1', kind, role: 'browser',
    item_id: 'case-' + activity_id, label: '同名用例', text: '观察页面', ...props,
  }
}

function decision(seq, id, phase, props = {}) {
  const detail = { id, case_id: 'case-' + id, step: 2, target: '查询', label: '配送', phase, count: 0 }
  return row(seq, id + '-child', 'browser.explore', {
    parent_activity_id: id, role: 'analyst', detail: JSON.stringify({ ...detail, ...props }),
  })
}

function frame(seq, id, index) {
  return row(seq, id, 'browser.frame', { detail: JSON.stringify({
    id, index, step: 2, source: 'playwright', phase: 'live', result: 'info', action: '查找配送入口',
  }) })
}

test('exploration attaches to a single browser, replay never seeks into a future frame', () => {
  const events = [
    row(1, 'a', 'activity.started'), row(2, 'b', 'activity.started'),
    row(3, 'a', 'case.updated'), row(4, 'a-child', 'activity.started', { parent_activity_id: 'a' }),
    decision(5, 'a', 'observe'), frame(6, 'a', 1), decision(7, 'a', 'plan'),
    decision(8, 'a', 'navigate'), frame(9, 'b', 1), decision(10, 'b', 'observe'), frame(11, 'a', 2),
    decision(12, 'a', 'recover'), frame(13, 'a', 3), decision(14, 'a', 'match'),
    { ...decision(15, 'a', 'verify'), activity_id: 'a', parent_activity_id: 'r1', role: 'browser' },
    { ...decision(16, 'a', 'stop'), run_id: 'r2' },
  ]
  const tracks = browserTracks(events, 'r1')
  assert.deepEqual(tracks.map(t => t.id), ['a', 'b'])
  assert.deepEqual(tracks[0].decisions.map(d => d.phase), ['observe', 'plan', 'navigate', 'recover', 'match', 'verify'])
  assert.equal(tracks[0].decisions[0].count, 0)
  assert.equal(tracks[0].decisions[0].node, 'a-child')
  assert.deepEqual(tracks[1].decisions.map(d => d.seq), [10])
  assert.equal(browserSelection(tracks, { decision: 5 }).current, undefined)
  assert.equal(browserSelection(tracks, { decision: 8 }).current.seq, 6)
  assert.equal(browserSelection(tracks, { decision: 10 }).current.seq, 9)
  assert.equal(browserSelection(tracks, { decision: 12 }).current.seq, 11)
  const prefix = browserTracks(events.slice(0, 8), 'r1')
  assert.equal(prefix[0].decisions.at(-1).phase, 'navigate')
  assert.equal(browserSelection(prefix, { decision: 12 }).track, undefined)
})

test('old layout counters disappear from stored and live paths without shifting replay targets', () => {
  const text = '已接收 320 个字符，完整接收后校验'
  const old = { ...decision(2, 'a', 'vision'), text }
  const next = decision(3, 'a', 'match')
  const [track] = browserTracks([row(1, 'a', 'activity.started'), old, next], 'r1')
  assert.equal(readExploration({ ...JSON.parse(old.detail), text }), undefined)
  assert.deepEqual(track.decisions.map(item => item.seq), [3])
})

test('discard malformed, duplicate or unrelated events and retain only presentation fields', () => {
  const trace = decision(3, 'a', 'plan', { value: 'hidden-input', url: 'hidden-url' })
  const events = [
    row(1, 'a', 'activity.started'), row(2, 'a', 'case.updated'), trace, trace,
    { ...trace, seq: 4, detail: 'invalid' }, { ...trace, seq: 5, parent_activity_id: 'b' },
    decision(6, 'a', 'stop', { case_id: 'other' }), decision(7, 'a', 'verify', { step: -1 }),
    decision(8, 'a', 'unknown'), decision(9, 'a', 'constructor'), decision(10, 'a', 'observe', { target: {} }),
    { ...trace, seq: 11, task_id: 'other' }, decision(12, 'a', 'match', { case_id: {} }),
  ]
  const [track] = browserTracks(events, 'r1')
  assert.equal(track.decisions.length, 1)
  assert(!JSON.stringify(track).includes('hidden'))
  assert.equal(readExploration(null), undefined)
  assert.deepEqual(readExploration({ ...JSON.parse(trace.detail), text: '规划入口', count: -1 }), {
    step: 2, target: '查询', label: '配送', phase: 'plan', text: '规划入口',
  })
})

test('browser analysts, planners and reviewers share a replay cursor, never raw page data', () => {
  const events = [
    row(1, 'a', 'activity.started'), row(2, 'a', 'case.updated'),
    decision(3, 'a', 'memory', { value: 'sensitive' }),
    frame(4, 'a', 1), decision(5, 'a', 'layout'),
    { ...decision(6, 'a', 'replan'), activity_id: 'planner', role: 'generator', text: '输入框已改成下拉框' },
    frame(7, 'a', 2), { ...decision(8, 'a', 'checkpoint'), activity_id: 'reviewer', role: 'reviewer' },
  ]
  const [track] = browserTracks(events, 'r1')
  assert.deepEqual(track.decisions.map(d => exploreLabels[d.phase]), ['应用记忆', '视觉定位', '动态规划', '步骤核验'])
  assert.deepEqual(track.decisions.filter(isAdjustment).map(d => d.text), ['输入框已改成下拉框'])
  assert.equal(track.decisions.at(-1).node, 'reviewer')
  assert.equal(explorationEvent(events[5]).step.text, '输入框已改成下拉框')
  assert(!JSON.stringify(explorationEvent(events[2])).includes('sensitive'))
  assert.equal(explorationEvent(events[0]), undefined)
  assert.equal(explorationEvent({ ...events[2], parent_activity_id: 'other' }), undefined)
  assert.equal(explorationEvent({ ...events[2], detail: 'invalid' }), undefined)
  assert.equal(browserSelection([track], { decision: 6 }).current.seq, 4)
})

test('recorded step decisions seek only the matching run and final activity after login renewal', () => {
  const events = [
    row(1, 'a', 'activity.started'), row(2, 'a', 'case.updated'),
    frame(3, 'a', 1), decision(4, 'a', 'layout'), row(5, 'a', 'activity.blocked'),
    row(6, 'b', 'activity.started'), row(7, 'b', 'case.updated', { item_id: 'case-a' }),
    frame(8, 'b', 1), decision(9, 'b', 'layout', { case_id: 'case-a' }),
    frame(10, 'b', 2), decision(11, 'b', 'replan', { case_id: 'case-a' }), frame(12, 'b', 3),
  ]
  const focus = { runId: 'r1', activityId: 'b', caseId: 'case-a', step: 2, record: { index: 0, phase: 'layout' } }
  for (const size of [5, 8]) {
    const pending = browserSelection(browserTracks(events.slice(0, size), 'r1'), focus)
    assert.equal(pending.current, undefined)
    assert.equal(pending.cursor, 0)
  }
  const tracks = browserTracks(events, 'r1')
  const found = browserSelection(tracks, focus)
  assert.equal(found.current.seq, 8)
  assert.equal(found.cursor, 9)
  assert.equal(browserSelection(tracks, { ...focus, runId: 'r2' }).track, undefined)
  assert.equal(browserSelection(tracks, { ...focus, step: 3 }).current, undefined)
  assert.equal(browserSelection(tracks, { ...focus, record: { index: 1, phase: 'layout' } }).current, undefined)
  assert.equal(browserSelection(tracks, { ...focus, record: { index: 1, phase: 'replan' } }).current.seq, 10)
  assert.equal(browserSelection(tracks, { ...focus, record: undefined }).current.seq, 12)
})
