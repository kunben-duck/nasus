const { test } = require('node:test')
const assert = require('node:assert/strict')
const {
  initialScope, selectedCases, startAddress, buildOptions, blankTarget,
} = require('../../apps/portal/src/personal/cycleConfig.ts')
const { supportsBrowser, uiStepText, uiLabels } = require('../../apps/portal/src/personal/cycles.ts')

const candidates = Array.from({ length: 51 }, (_, index) => ({
  case_id: 'id' + index, revision: 4, design_revision: 3,
  content: { title: '城市配送', steps: [{ action: '点击查询', expected: '显示可配送' }] },
}))

test('autonomous cycles select approved revisions only and do not silently truncate a large project', () => {
  const cases = candidates.slice(0, 50)
  const selected = initialScope(cases, false)
  assert.equal(selected.size, 50)
  assert.equal(initialScope(candidates, false).size, 0)
  assert.deepEqual(selectedCases(cases, new Set(['id0'])), [{ case_id: 'id0', revision: 4, design_revision: 3 }])
  assert.throws(() => selectedCases(cases, new Set()), /至少/)
  assert.throws(() => selectedCases(cases, new Set(['missing'])), /发生变化/)
})

test('supplements rerun existing cases by default and count them toward the cycle limit', () => {
  const cases = candidates.slice(0, 3)
  const selected = initialScope(cases, true)
  assert.deepEqual(selectedCases(cases, selected, 49), [])
  selected.add('id2')
  assert.equal(selectedCases(cases, selected, 49).length, 1)
  assert.throws(() => selectedCases(cases, selected, 50), /50/)
})

test('entry addresses retain application path, query, local port and hash routing', () => {
  for (const url of [
    'https://qa.example.com', 'https://qa.example.com:444/app?lang=zh#/city?name=上海',
    'http://localhost:8081', 'http://127.0.0.1:80/#/orders', 'https://测试.example/app',
  ]) assert.equal(startAddress(' ' + url + ' '), url)
  for (const url of [
    'localhost', 'http://localhost', 'http://127.0.0.1:0', 'https://name:pass@qa.example.com',
    'https://qa.example.com/?token=value', 'https://qa.example.com/#/main?%74oken=value',
    'https://qa.example.com/#fragment', 'https://qa.example.com/' + 'a'.repeat(2048),
  ]) assert.throws(() => startAddress(url))
})

test('build detection is optional, but watching for new builds requires a path', () => {
  assert.equal(buildOptions(blankTarget).build_path, '')
  assert.throws(() => buildOptions({ ...blankTarget, auto_regress: true }), /路径/)
  assert.deepEqual(buildOptions({ ...blankTarget, build_path: ' /version ', auto_regress: true }),
    { build_path: '/version', build_field: 'build' })
  assert.throws(() => buildOptions({ ...blankTarget, build_path: '/version', build_field: '' }), /字段/)
})

test('browser output is available while planning, and generated checks stay out of manual choices', () => {
  assert(supportsBrowser({ auto_ui: true, cases: [{ steps: [] }] }))
  assert(supportsBrowser({ cases: [{ auto_ui: true, steps: [] }] }))
  assert(supportsBrowser({ cases: [{ steps: [{ method: 'UI' }] }] }))
  assert(!supportsBrowser({ cases: [{ steps: [{ method: 'GET' }] }] }))
  assert.equal(uiStepText({ action: 'expect_text', value: '可配送' }), '检查包含文本 页面 · "可配送"')
  assert.equal(uiStepText({ action: 'expect_disabled', selector: '查询' }), '检查控件不可用 查询')
  assert.equal(uiLabels.expect_disabled, undefined)
})
