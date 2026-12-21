const { test } = require('node:test')
const assert = require('node:assert/strict')
const { projectArtifacts, scriptDiff } = require('../../apps/portal/src/personal/artifactProjection.ts')

const payload = { id: 'abc', title: '保存标题', version: 1 }
const draft = { ...payload, point: '回读', number: '草稿-abc', state: 'draft', precondition: '',
  steps: [{ action: '保存', expected: '读回新标题' }] }
function event(seq, data, script = false) {
  return { seq, kind: script ? 'script.updated' : 'case.updated', activity_id: 'node' + seq, detail: JSON.stringify(data) }
}

test('case updates replace by ID and preserve script versions at each playback position', () => {
  const events = [
    event(1, draft),
    event(2, { ...payload, language: 'gherkin', before: '', after: 'When 保存' }, true),
    event(3, { ...draft, id: 'other', number: 'TC-02', state: 'reuse' }),
    event(4, { ...draft, version: 2, title: '修改标题' }),
    event(5, { ...payload, language: 'gherkin', version: 2, before: 'When 保存', after: 'When 修改' }, true),
    event(6, { ...draft, version: 2, title: '修改标题', state: 'confirmed', number: 'TC-01' }),
  ]
  const current = projectArtifacts([...events, ...events.slice(0, 3)])
  assert.equal(current.cases.size, 2)
  assert.equal(current.cases.get('abc').number, 'TC-01')
  assert.equal(current.cases.get('abc').activity, 'node6')
  assert.equal(current.cases.get('other').state, 'reuse')
  assert.equal(current.scripts.get('abc').size, 2)
  assert.equal(current.scripts.get('abc').get(2).activity, 'node5')
  const past = projectArtifacts(events.slice(0, 3))
  assert.equal(past.cases.get('abc').state, 'draft')
  assert.equal(past.scripts.get('abc').size, 1)
  assert.equal(projectArtifacts(events.slice(0, 1)).scripts.size, 0)
})

test('bad data cannot replace a known revision or add a script', () => {
  const current = projectArtifacts([event(1, draft), event(2, { ...draft, steps: [null] }),
    event(3, { ...draft, state: 'toString' }), event(4, payload, true),
    { kind: 'progress' }, { kind: 'case.updated', detail: '{' }])
  assert.equal(current.invalid, 4)
  assert.equal(current.cases.get('abc').seq, 1)
  assert.equal(current.scripts.size, 0)
})

test('script differences keep insertions, deletions, original assertions and both line numbers', () => {
  const before = 'Feature: 修改\r\n\r\n  When 保存\r\n  Then 原值不变\r\n  Then 旧文案\r\n'
  const after = 'Feature: 修改\n\n  Given 原文\n  When 保存\n  Then 原值不变\n  Then 新文案\n'
  const result = scriptDiff(before, after)
  assert.deepEqual(result.rows[2], { current: 3, text: '  Given 原文' })
  assert.deepEqual(result.rows[4], { old: 4, current: 5, text: '  Then 原值不变' })
  assert.deepEqual(result.rows.slice(-2), [{ old: 5, text: '  Then 旧文案' }, { current: 6, text: '  Then 新文案' }])
  assert.deepEqual(scriptDiff('', 'only\n').rows, [{ current: 1, text: 'only' }])
  assert.deepEqual(scriptDiff('only', '').rows, [{ old: 1, text: 'only' }])
  assert.deepEqual(scriptDiff('', '').rows, [])
})

test('large block fallback preserves both source texts and shared edges', () => {
  const old = 'start\n' + 'old\n'.repeat(2000) + 'end'
  const next = 'start\n' + 'new\n'.repeat(2000) + 'end'
  const { simplified, rows } = scriptDiff(old, next)
  assert.equal(simplified, true)
  assert.equal(rows.filter(line => line.old).map(line => line.text).join('\n'), old)
  assert.equal(rows.filter(line => line.current).map(line => line.text).join('\n'), next)
  assert.deepEqual(rows.at(-1), { old: 2002, current: 2002, text: 'end' })
})
