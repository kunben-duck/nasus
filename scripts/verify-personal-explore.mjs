// A disposable local business site. The model is given a business goal only.
// Neither the model fixture nor the test runner supplies selectors or navigation paths.
import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { once } from 'node:events'
import { mkdtempSync, rmSync } from 'node:fs'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const requirement = '查询上海的配送范围，页面显示“可配送”。'
const project = '配送范围自主探索'

function site() {
  const fixture = { version: 1, visits: [], queries: [] }
  fixture.server = createServer((req, res) => {
    const url = new URL(req.url, fixture.origin)
    if (url.pathname === '/favicon.ico') return res.writeHead(204).end()
    fixture.visits.push(url.pathname)
    if (req.method !== 'GET') return res.writeHead(405).end()
    const first = fixture.version === 1
    res.setHeader('Cache-Control', 'no-store')
    if (url.pathname === '/result') {
      const city = url.searchParams.get('city')
      fixture.queries.push(city)
      res.writeHead(200, { 'Content-Type': 'text/plain; charset=utf-8' })
      // Return a real business mismatch on v1, then a correct value on v2.
      return res.end(!first && city === '上海' ? '可配送' : '不可配送')
    }
    const pages = first ? {
      '/': '<nav><a href="/old">配送查询</a><a href="/main">配送服务</a></nav>',
      '/old': '<h1>公告</h1><p>原入口已迁移</p>',
      '/main': '<nav><a href="/check">商品配送</a></nav>',
    } : {
      '/': '<nav><a href="/tools">物流配送</a></nav>',
      '/tools': '<nav><a href="/stock">配送查询</a></nav>',
    }
    const target = first ? '/check' : '/stock'
    const city = first ? '收货城市<input>' : '目的城市<select><option>北京</option><option>上海</option></select>'
    pages[target] = '<label>' + city + '</label><button>' + (first ? '搜索' : '查找') + '</button><output></output>' +
      `<script>
        document.querySelector('button').onclick = async () => {
          const city = document.querySelector('input,select').value
          const response = await fetch('/result?city=' + encodeURIComponent(city))
          document.querySelector('output').textContent = await response.text()
        }
      </script>`
    if (!Object.hasOwn(pages, url.pathname)) return res.writeHead(404).end()
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' })
    res.end('<!doctype html><meta charset="utf-8">' + pages[url.pathname])
  })
  return fixture
}

export async function monitor(api, path) {
  const cycle = await api(path)
  const runId = cycle.runs.at(-1).id
  const stream = await api('cycles/' + cycle.id + '/output/stream')
  const current = []
  let live = false, liveRepair = false, buffer = ''
  for await (const chunk of stream) {
    const lines = (buffer + chunk).split('\n')
    buffer = lines.pop()
    for (const line of lines) {
      if (!line.startsWith('data: ')) continue
      const event = JSON.parse(line.slice(6))
      if (event.run_id !== runId) continue
      current.push(event)
      if (!liveRepair && event.label.includes('自主纠错')) liveRepair = (await api(path)).status === 'running'
      if (!live && event.kind === 'browser.explore') live = (await api(path)).status === 'running'
    }
  }
  return { current, live, liveRepair }
}

function verifyAcceptance(detail, events, liveRepair) {
  const { acceptance, repairs } = detail.delegation
  assert.equal(acceptance.length, 1)
  const [criterion] = acceptance
  assert.equal(criterion.id, 'AC-001')
  assert.equal(criterion.description, '上海配送范围查询后，页面不能缺少“可配送”提示')
  assert.equal(criterion.verification, 'semantic')
  assert.equal(criterion.verdict, 'supported')
  assert.equal(criterion.reason, '不能缺少提示与显示提示语义一致')
  assert.deepEqual(criterion.evidence.map(e => e.text), ['查询上海的配送范围，', '页面显示“可配送”。'])
  for (const { start, end, text } of criterion.evidence) assert.equal(requirement.slice(start, end), text)
  assert.deepEqual(repairs.map(r => [r.round, r.stage, r.target]), [
    [1, 'generation', 'generation'], [2, 'review', 'planning'],
  ])
  assert.deepEqual(detail.cases[0].criterion_ids, [criterion.id])
  assert.equal(detail.cases[0].content.title, '上海配送范围查询')
  assert.equal(detail.cases[0].content.steps[0].expected, '页面显示“可配送”')
  const started = events.filter(e => e.kind === 'activity.started')
  const fixes = started.filter(e => e.label.includes('自主纠错'))
  if (detail.runs.at(-1).kind === 'regression') {
    assert.equal(fixes.length, 0, 'Regression must use the verified cases without another preparation')
    return
  }
  assert.ok(liveRepair, 'Correction was not observable while the cycle was running')
  assert.equal(fixes.length, 2)
  assert.equal(started.filter(e => e.label === '验收语义一致性复核').length, 1)
  assert.equal(started.filter(e => e.label === '独立用例质量与覆盖复核').length, 2)
  for (const fix of fixes) {
    assert.ok(events.some(e => e.activity_id === fix.activity_id && e.kind === 'activity.completed'))
    assert.ok(events.some(e => e.kind === 'activity.dependencies' && JSON.parse(e.detail).requires.includes(fix.activity_id)))
  }
}

// Only consider the activity that produced the result. A paused login may
// leave an earlier browser attempt in the same run's event stream.
export function verifyExplorationNodes(run, events) {
  const result = run.results.find(r => r.exploration)
  assert.ok(result, 'Missing browser exploration evidence')
  const browser = run.activities[result.case_id]
  assert.ok(events.some(e => e.role === 'browser' && e.activity_id === browser && e.kind === 'activity.started'))
  const output = events.filter(e => e.kind === 'browser.explore' && e.parent_activity_id === browser)
  for (const role of ['analyst', 'generator', 'reviewer']) {
    assert.ok(output.some(e => e.role === role), 'Missing browser subtask output from ' + role)
  }
  const actions = output.map(e => JSON.parse(e.detail))
  assert.ok(actions.every(item => item.id === browser && item.case_id === result.case_id))
  assert.deepEqual(result.exploration.map(item => item.phase), actions.map(item => item.phase))
  assert.ok(actions.some(item => item.phase === 'match'))
}

async function checkRun(api, path, fixture, verifyFrame) {
  const first = fixture.version === 1
  const { current, live, liveRepair } = await monitor(api, path)
  const detail = await api(path)
  const run = detail.runs.at(-1)
  const actions = current.filter(e => e.kind === 'browser.explore').map(e => JSON.parse(e.detail))
  const trace = JSON.stringify([detail.status, detail.delegation?.issue, run.error, run.results.map(r => r.summary),
    fixture.visits, actions.map(item => item.phase)])
  assert.equal(detail.status, first ? 'waiting_fix' : 'awaiting_signoff', trace)
  assert.equal(detail.signature, null)
  assert.equal(detail.cases.length, 1)
  assert.equal(detail.cases[0].plan_source, 'goal')
  verifyAcceptance(detail, current, liveRepair)
  assert.equal(run.report.eligible, !first)
  assert.equal(run.report.failed, first ? 1 : 0)
  assert.equal(run.report.passed, first ? 0 : 1)
  assert.equal(run.report.unverified, 0)
  assert.equal(run.results[0].steps.at(-1).action, 'expect_text')
  if (!first) assert.equal(run.results[0].steps.find(s => s.action === 'fill').actual_action, 'select')
  assert.deepEqual(detail.issues.map(item => item.state), [first ? 'open' : 'closed'])
  assert.deepEqual(fixture.queries.splice(0), ['上海'], 'The business action must be issued exactly once')
  assert.deepEqual(fixture.visits.splice(0), first
    ? ['/', '/old', '/', '/main', '/check', '/result']
    : ['/', '/tools', '/stock', '/result'], trace)
  const route = first ? ['配送服务', '商品配送'] : ['物流配送', '配送查询']
  assert.deepEqual(run.results[0].route, route)
  assert.ok(run.report.markdown.includes(route.join(' → ')))
  const phases = actions.map(item => item.phase)
  for (const phase of ['observe', 'plan', 'navigate', 'match', 'verify', ...(first ? ['recover'] : [])]) {
    assert.ok(phases.includes(phase), phase + ' absent in ' + trace)
  }
  assert.ok(live, 'No browser exploration progress was visible before the run completed')
  verifyExplorationNodes(run, current)
  assert.ok(current.some(e => e.kind === 'report.created'))
  await verifyFrame(api, detail.id, current.filter(e => e.kind === 'browser.frame' &&
    JSON.parse(e.detail).phase === 'live' && e.text.includes(route[0])))
  return detail
}

async function initial(api, fixture, importRequirement, verifyFrame) {
  const { id } = await api('projects', { name: project })
  const base = 'projects/' + id + '/cycles'
  const command = await importRequirement(api, base, project, fixture.origin + '/', requirement)
  await api('models', { name: '验收专用', url: 'https://model.invalid/v1', model: 'offline-delivery', api_key: randomUUID() })
  const { id: cycle } = await api(base + '/delegate', { ...command, explore: true })
  const path = base + '/' + cycle
  const detail = await checkRun(api, path, fixture, verifyFrame)
  assert.equal(detail.explore, true)
  assert.equal(detail.visual_assist, false)
  assert.equal(detail.delegation.requirement, requirement)
  assert.equal(detail.runs.length, 1)
  assert.equal((await api(base + '/delegate-defaults')).explore, true)
  await api(path + '/actions', { action: 'sign', revision: detail.revision, name: '测试签署人',
    note: '缺陷尚未关闭', report_id: detail.runs[0].report.id }, 409)
  console.log('Passed', process.platform, 'P6 source: goal-only input, dead-end recovery, live route, assertion and defect')
  console.log('Passed', process.platform, 'P7 source: equivalent negation, multi-part evidence, semantic review and two corrections over live SSE')
  return { path, detail }
}

async function regression(api, fixture, { path, detail }, verifyFrame, sign, handoff) {
  const current = await api(path)
  assert.equal(current.status, 'waiting_fix')
  assert.equal(current.runs[0].id, detail.runs[0].id)
  fixture.version = 2
  await api(path + '/actions', { action: 'regress', revision: current.revision, build: 'delivery-v2' })
  const fresh = await checkRun(api, path, fixture, verifyFrame)
  assert.equal(fresh.runs.length, 2)
  assert.equal(fresh.runs[1].kind, 'regression')
  assert.deepEqual(fresh.cases[0].steps, detail.cases[0].steps, 'Regression changed the approved business goal')
  assert.deepEqual(fresh.delegation.acceptance, detail.delegation.acceptance)
  assert.deepEqual(fresh.delegation.repairs, detail.delegation.repairs)
  assert.equal(fresh.issues[0].id, detail.issues[0].id)
  await sign(api, path, fresh, 'P6')
  console.log('Passed', process.platform, handoff ? 'executable' : 'source',
    'P6 changed navigation, input-to-select adaptation, frozen goal, issue closure and human gate')
  console.log('Passed', process.platform, handoff ? 'executable' : 'source',
    'P7 preserved source evidence, corrected test case and review history through regression and signoff')
}

export async function verifyExplore({ launch, handoff, importRequirement, verifyFrame, verifyPortal, sign }) {
  const fixture = site()
  const home = mkdtempSync(join(tmpdir(), 'nasus UI 验收-'))
  async function finish(api, port, record) {
    await regression(api, fixture, record, verifyFrame, sign, handoff)
    await verifyPortal(port, project, record.detail.id)
    assert.deepEqual(fixture.visits, [], 'Inspecting the workflow must not rerun the business actions')
    console.log('Passed', process.platform, handoff ? 'executable' : 'source',
      'cycle graph: stage dependencies, node output and separate initial and regression browser paths')
  }
  try {
    fixture.server.listen(0, '127.0.0.1')
    await once(fixture.server, 'listening')
    fixture.origin = 'http://127.0.0.1:' + fixture.server.address().port
    const task = await launch(home, true, async (api, port) => {
      const record = await initial(api, fixture, importRequirement, verifyFrame)
      if (!handoff) await finish(api, port, record)
      return record
    })
    if (handoff) await launch(home, false, (api, port) => finish(api, port, task))
  } finally {
    fixture.server.close()
    fixture.server.closeAllConnections()
    rmSync(home, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 })
  }
}
