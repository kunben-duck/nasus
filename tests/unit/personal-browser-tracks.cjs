const { test } = require('node:test')
const assert = require('node:assert/strict')
const { browserTracks, browserSelection } = require('../../apps/portal/src/personal/browserTracks.ts')

function row(seq, activity_id, kind, detail, run_id = 'run1') {
  return { seq, activity_id, kind, detail: JSON.stringify(detail), run_id,
    task_id: 'cycle1', item_id: 'case-' + activity_id, role: 'browser', label: '同名用例' }
}

function frame(seq, node, index, step, result = 'info', overrides = {}) {
  return row(seq, node, 'browser.frame', {
    id: node, source: 'playwright', index, step, action: '核对标题', assertion: '',
    phase: result === 'info' ? 'live' : 'after', has_image: true, result, ...overrides,
  })
}

test('parallel browser activities keep independent images, evidence links and step counters', () => {
  const events = [
    row(1, 'a', 'activity.started'), row(2, 'a', 'case.updated'),
    row(3, 'b', 'activity.started'), row(4, 'b', 'case.updated'),
    frame(5, 'a', 1, 1), frame(6, 'b', 1, 1), frame(7, 'a', 2, 1, 'passed'),
    frame(8, 'b', 2, 1, 'failed'), row(9, 'b', 'activity.failed'),
    frame(10, 'a', 3, 2), frame(11, 'a', 4, 2, 'passed'), row(12, 'a', 'activity.completed'),
  ]
  const live = browserTracks(events.slice(0, 10), 'run1')
  assert.equal(browserSelection(live).track.id, 'a')
  assert.equal(browserSelection(live).current.result, 'info')
  const tracks = browserTracks(events, 'run1')
  assert.equal(tracks.length, 2)
  assert.equal(tracks[0].steps.size, 2)
  assert.equal(tracks[0].frames.length, 4)
  assert.equal(browserSelection(tracks).current.result, 'failed')
  const { current } = browserSelection(tracks, { runId: 'run1', caseId: 'case-a', step: 1 })
  assert.equal(current.image, 'cycles/cycle1/browser/a/frames/2')
  assert.equal(current.result, 'passed')
  assert.equal(browserSelection(tracks, { seq: 6 }).current.image, 'cycles/cycle1/browser/b/frames/1')
  assert.equal(browserSelection(tracks, { node: 'a' }).current.index, 4)
  assert.equal(browserSelection(live, { seq: 11 }).current, undefined)
})

test('replay filters other builds and ignores malformed or duplicate frames', () => {
  const events = [
    row(1, 'a', 'activity.started'),
    frame(2, 'a', 1, 1),
    { ...frame(3, 'a', 2, 1, 'failed'), run_id: 'run2' },
    frame(4, 'a', 1, 1, 'failed'),
    frame(5, 'a', 2, 1, 'failed', { id: 'b' }),
    frame(6, 'a', 2, 1, 'failed', { step: -1 }),
    frame(7, '../bad', 2, 1),
    { ...frame(8, 'a', 2, 1, 'failed'), detail: 'invalid JSON' },
    frame(9, 'a', 2, 1, 'unverified', { has_image: false, image_note: '画面不可用' }),
  ]
  const tracks = browserTracks(events, 'run1')
  assert.equal(tracks.length, 1)
  assert.deepEqual(tracks[0].frames.map(f => f.seq), [2, 9])
  const { current } = browserSelection(tracks)
  assert.equal(current.image, undefined)
  assert.equal(current.note, '画面不可用')
  assert.equal(current.result, 'unverified')
  assert.equal(browserSelection(browserTracks(events, 'run2')).current.result, 'failed')
  assert.equal(browserSelection(tracks, { caseId: 'missing', step: 1 }).current, undefined)
})
