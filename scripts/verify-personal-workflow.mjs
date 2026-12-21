// P7 acceptance. Only the offline model and the local business site are fixtures.
// The application handles admission, browser actions, live output and release checks.
import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { once } from 'node:events'
import { mkdtempSync, rmSync } from 'node:fs'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { monitor, verifyExplorationNodes } from './verify-personal-explore.mjs'

const requirement = '点击“新增工单”，在标题输入框输入“设备检修”，点击“提交”，页面显示“待审批”；点击“审批通过”，页面显示“已通过”。'

function ticketPage(version) {
  // On v2 only the geometry of a nearby text label identifies the dialog field.
  // The background has a duplicate field and submit button in both versions.
  const title = version === 1 ? '<label>标题<input></label>' : '<div><span>标题</span> <input></div>'
  const tab = version === 1 ? '工单详情' : '工单处理'
  return `<!doctype html><meta charset="utf-8"><h1>工单管理</h1>
    <label>标题<input></label><button type="button" id="other">提交</button>
    <button type="button" id="create">新增工单</button>
    <dialog aria-label="工单表单">${title}<button type="button" id="submit">提交</button></dialog>
    <output></output>
    <div role="tablist" hidden>
      <button type="button" role="tab" id="tab" aria-selected="false" aria-controls="details">${tab}</button>
    </div>
    <section id="details" role="tabpanel" aria-labelledby="tab" hidden>
      <button type="button" id="approve">审批通过</button>
    </section>
    <script>
      const el = selector => document.querySelector(selector)
      const write = async (path, body) => (await fetch(path, {method:'POST', body})).text()
      el('#other').onclick = () => write('/wrong-form')
      el('#create').onclick = () => el('dialog').showModal()
      el('#submit').onclick = async () => {
        const status = await write('/tickets', el('dialog input').value)
        el('dialog').close()
        el('output').textContent = status
        el('[role=tablist]').hidden = false
      }
      el('#tab').onclick = () => {
        el('#tab').setAttribute('aria-selected', 'true')
        el('#details').hidden = false
      }
      el('#approve').onclick = async () => {
        el('output').textContent = await write('/approve')
      }
    </script>`
}

function site() {
  const fixture = { version: 1, visits: [], writes: [] }
  fixture.server = createServer(async (req, res) => {
    res.setHeader('Cache-Control', 'no-store')
    if (req.url === '/favicon.ico') return res.writeHead(204).end()
    if (req.method === 'POST') {
      let value = ''
      for await (const chunk of req.setEncoding('utf8')) value += chunk
      fixture.writes.push([req.url, value])
      res.setHeader('Content-Type', 'text/plain; charset=utf-8')
      if (req.url === '/tickets' && value === '设备检修' && fixture.writes.length === 1) return res.end('待审批')
      if (req.url === '/approve' && fixture.writes.length === 2) return res.end('已通过')
      return res.writeHead(409).end('操作顺序或数据不符')
    }
    fixture.visits.push(req.url)
    res.setHeader('Content-Type', 'text/html; charset=utf-8')
    if (req.url === '/') return res.end('<nav><a href="/work">工单管理</a></nav>')
    if (req.url === '/work') return res.end(ticketPage(fixture.version))
    res.writeHead(404).end()
  })
  return fixture
}

async function verifyRun(api, path, fixture, verifyFrame) {
  const { current, live } = await monitor(api, path)
  const detail = await api(path)
  const run = detail.runs.at(-1)
  const trace = JSON.stringify([detail.delegation?.issue, run.error, run.results.map(r => r.summary),
    fixture.visits, fixture.writes, run.results[0]?.exploration])
  assert.equal(detail.status, 'awaiting_signoff', trace)
  assert.equal(detail.signature, null)
  assert.equal(detail.cases.length, 1)
  assert.equal(detail.cases[0].plan_source, 'workflow')
  assert.equal(run.report.eligible, true)
  assert.equal(run.report.passed, 1)
  assert.deepEqual(fixture.visits.splice(0), ['/', '/work'], 'The form must not be restarted')
  assert.deepEqual(fixture.writes.splice(0), [['/tickets', '设备检修'], ['/approve', '']], 'Exactly one POST per action')
  assert.ok(live, 'Expected decisions while the workflow was in progress')
  verifyExplorationNodes(run, current)
  const result = run.results[0]
  assert.deepEqual(result.steps.map(s => s.action), ['open', 'click', 'fill', 'click', 'expect_text', 'click', 'expect_text'])
  for (const phase of ['verify', 'checkpoint']) {
    assert.deepEqual(result.exploration.filter(e => e.phase === phase).map(e => e.step), [5, 7], trace)
  }
  assert.ok(result.exploration.some(e => e.phase === 'layout' && e.step === 3), trace)
  const tab = fixture.version === 1 ? '工单详情' : '工单处理'
  assert.ok(result.exploration.some(e => e.phase === 'navigate' && e.step === 6 && e.label === tab), trace)
  assert.ok(result.exploration.some(e => e.phase === 'replan' && e.step === 6), trace)
  assert.equal(result.exploration.some(e => e.phase === 'memory'), fixture.version === 2, trace)
  await verifyFrame(api, detail.id, current)
  return detail
}

export async function verifyWorkflow({ launch, handoff, importRequirement, verifyFrame, sign }) {
  const home = mkdtempSync(join(tmpdir(), 'nasus UI 验收-'))
  const fixture = site()
  async function regression(api, { base, path, original }) {
    const current = await api(path)
    fixture.version = 2
    await api(path + '/actions', { action: 'regress', revision: current.revision, build: 'tickets-v2' })
    const detail = await verifyRun(api, path, fixture, verifyFrame)
    assert.equal(detail.runs.length, 2)
    assert.equal(detail.runs[1].kind, 'regression')
    assert.deepEqual(detail.cases[0].steps, original, 'Regression must preserve the original plan and assertions')
    assert.deepEqual(await api(base + '/memory'), { count: 1 })
    assert.deepEqual(await api(base + '/memory/clear', {}), { count: 0 })
    // Clearing decision hints must not erase the evidence required to sign this report.
    await sign(api, path, detail, 'P7')
    console.log('Passed', process.platform, handoff ? 'executable' : 'source',
      'P7 memory, changed tab and visual label, no repeated writes, frozen workflow and signoff')
  }
  try {
    fixture.server.listen(0, '127.0.0.1')
    await once(fixture.server, 'listening')
    const url = 'http://127.0.0.1:' + fixture.server.address().port + '/'
    const task = await launch(home, true, async api => {
      const project = '工单全程测试'
      const { id } = await api('projects', { name: project })
      const base = 'projects/' + id + '/cycles'
      const command = await importRequirement(api, base, project, url, requirement)
      await api('models', { name: '验收专用', url: 'https://model.invalid/v1', model: 'offline-delivery', api_key: randomUUID() })
      const readOnly = await api(base + '/delegate', { ...command, explore: true })
      await monitor(api, base + '/' + readOnly.id)
      const denied = await api(base + '/' + readOnly.id)
      assert.equal(denied.status, 'blocked')
      assert.match(denied.delegation.issue, /写入/)
      assert.equal(denied.cases.length, 0)
      assert.equal(fixture.visits.length + fixture.writes.length, 0, 'Read-only admission must stop before browser I/O')
      const cycle = await api(base + '/delegate', { ...command, explore: true, allow_writes: true })
      const path = base + '/' + cycle.id
      const detail = await verifyRun(api, path, fixture, verifyFrame)
      assert.equal(detail.delegation.review, '覆盖完整')
      const record = { base, path, original: detail.cases[0].steps }
      console.log('Passed', process.platform, 'P7 source: dialog, intermediate assertion, dynamic tab and approval')
      if (!handoff) await regression(api, record)
      return record
    })
    if (handoff) await launch(home, false, api => regression(api, task))
  } finally {
    fixture.server.close()
    fixture.server.closeAllConnections()
    rmSync(home, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 })
  }
}
