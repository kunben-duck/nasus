// Run the real launcher, browser driver and HTTP API against disposable local data.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { once } from 'node:events'
import { existsSync, mkdtempSync, readdirSync, readFileSync, rmSync } from 'node:fs'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { setTimeout as pause } from 'node:timers/promises'
import { verifyLogin } from './verify-personal-login.mjs'

const mode = process.argv[2]
assert.ok(['--source', '--packaged'].includes(mode), 'Specify --source or --packaged')
const packaged = mode === '--packaged'
const win = process.platform === 'win32'
if (!packaged) {
  // Extensionless imports resolve .ts before .tsx, even when only the
  // differently cased name matches on a Windows checkout.
  const modules = new Map()
  for (const file of readdirSync('apps/portal/src/personal', { recursive: true })) {
    if (!/\.tsx?$/i.test(file)) continue
    const stem = file.toLowerCase().replace(/\.tsx?$/, '')
    assert.ok(!modules.has(stem), `Ambiguous Windows import: ${modules.get(stem)} and ${file}`)
    modules.set(stem, file)
  }
}
const desktop = process.platform === 'darwin' ? 'Nasus Personal.app/Contents/MacOS/Nasus Personal'
  : 'Nasus Personal/Nasus Personal' + (win ? '.exe' : '')
const python = resolve(process.env.NASUS_PERSONAL_PYTHON || join('.nasus', 'personal-venv',
  win ? 'Scripts/python.exe' : 'bin/python'))
const executable = resolve(process.env.NASUS_PERSONAL_DISTPATH || 'output/personal/app', desktop)
const handoff = process.argv.includes('--with-handoff')
const withLogin = process.argv.includes('--with-login')
assert.ok(!handoff || packaged, '--with-handoff requires --packaged and a source Python environment')
assert.ok(!withLogin || !packaged || handoff, 'Use --with-handoff to check login recovery in the packaged app')

// No HTML id or selector matching the case. The expected text appears only after
// the correct form interaction makes a real, same-origin request.
const page = `<!doctype html><meta charset="utf-8">
  <label>城市<input></label><button>查询</button><output></output>
  <script>
    document.querySelector('button').onclick = async () => {
      const city = document.querySelector('input').value
      const result = await fetch('/check?city=' + encodeURIComponent(city))
      document.querySelector('output').textContent = await result.text()
    }
  </script>`
const requests = []
const operations = []
const instances = new Map()
const dialogue = `<!doctype html><meta charset="UTF-8">
  <main data-conversation-id="private-original">
  <button id="new-chat">新建会话</button>
  <h1 aria-label="会话标题">原会话</h1>
  <input type="file" aria-label="附件" accept=".xlsx">
  <textarea aria-label="问题"></textarea><button id="send">发送</button>
  <a href="/result.csv" download="result.csv">导出</a>
  </main>
  <script>
    const main = document.querySelector('main')
    document.querySelector('#new-chat').onclick = async () => {
      const response = await fetch('/new-chat', {method: 'POST'})
      main.dataset.conversationId = await response.text()
      document.querySelector('h1').textContent = '新对话'
    }
    document.querySelector('input').onchange = async e => {
      const data = new FormData()
      data.append('budget', e.target.files[0])
      await fetch('/upload?id=' + main.dataset.conversationId, { method: 'POST', body: data })
    }
    document.querySelector('#send').onclick = async () => {
      const input = document.querySelector('textarea')
      const result = await fetch('/message?id=' + main.dataset.conversationId, { method: 'POST', body: input.value })
      const reply = document.createElement('div')
      reply.dataset.role = 'assistant'
      reply.textContent = await result.text()
      document.body.append(reply)
      document.querySelector('h1').textContent = '四季度回款计划'
      input.value = ''
    }
  </script>`
const target = createServer((request, response) => {
  const url = new URL(request.url, 'http://127.0.0.1')
  if (request.method === 'GET' && url.pathname === '/dialogue') {
    response.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' })
    response.end(dialogue)
  } else if (request.method === 'POST' && url.pathname === '/new-chat') {
    const key = 'private-test-chat-' + randomUUID()
    instances.set(key, [])
    response.writeHead(200, { 'Content-Type': 'text/plain' })
    response.end(key)
  } else if (request.method === 'GET' && url.pathname === '/result.csv') {
    operations.push('export')
    response.writeHead(200, { 'Content-Type': 'text/csv', 'Content-Disposition': 'attachment; filename=result.csv' })
    response.end('id,value\n1,42\n')
  } else if (request.method === 'POST' && ['/upload', '/message'].includes(url.pathname)) {
    const chunks = []
    request.on('data', chunk => chunks.push(chunk))
    request.on('end', () => {
      const data = Buffer.concat(chunks)
      const action = url.pathname === '/message' ? data.toString() :
        data.includes('[Content_Types].xml') && data.includes('预算.v2.xlsx') ? 'xlsx' : 'invalid'
      operations.push(action)
      instances.get(url.searchParams.get('id'))?.push(action)
      response.writeHead(200, { 'Content-Type': 'text/plain; charset=utf-8' })
      response.end('已收到' + action)
    })
  } else if (request.method === 'GET' && url.pathname === '/delivery') {
    response.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' })
    response.end(page)
  } else if (request.method === 'GET' && url.pathname === '/check') {
    const city = url.searchParams.get('city')
    requests.push(city)
    response.writeHead(200, { 'Content-Type': 'text/plain; charset=utf-8' })
    response.end(city === '上海' ? '可配送' : '地址错误')
  } else if (request.method === 'GET' && url.pathname === '/availability') {
    requests.push(url.pathname)
    response.writeHead(200, { 'Content-Type': 'application/json' })
    response.end(JSON.stringify({ available: true }))
  } else {
    response.writeHead(404).end()
  }
})

async function connect(url) {
  const html = await (await fetch(url)).text()
  const session = html.match(/name="personal-session" content="([^"]+)"/)?.[1]
  assert.ok(session, 'Personal page did not load')
  const bundle = html.match(/<script[^>]+src="(\/assets\/[^"]+\.js)"/)?.[1]
  assert.ok(bundle && (await fetch(url + bundle)).ok, 'Missing personal UI bundle')
  assert.equal((await (await fetch(url + '/readyz')).json()).status, 'ready')
  return async function api(path, body, expectedError) {
    const post = body !== undefined
    const file = typeof body === 'string'
    const response = await fetch(url + '/local/v1/' + path, {
      method: post ? 'POST' : 'GET',
      headers: { 'X-Personal-Session': session, 'Idempotency-Key': randomUUID(),
        'Content-Type': file ? 'application/octet-stream' : 'application/json' },
      body: file ? body : JSON.stringify(body),
      signal: AbortSignal.timeout(path === 'browser/check' ? 90000 : path.endsWith('/login') ? 60000 : 15000),
    })
    if (expectedError) {
      assert.equal(response.status, expectedError, path)
      return response.json()
    }
    if (!response.ok) throw new Error(path + ' failed: ' + response.status + ' ' + await response.text())
    if (response.headers.get('content-type') === 'image/jpeg') return Buffer.from(await response.arrayBuffer())
    if (response.headers.get('content-type')?.startsWith('text/markdown')) return response.text()
    return response.json()
  }
}

async function importRequirement(api, base, project, targetUrl, setup = '') {
  const source = await api('files?name=delivery.md', setup + '在城市输入框输入“上海”，点击“查询”按钮，页面显示“可配送”。\n' +
    'GET /availability 返回 HTTP 200，available = true。')
  const { id } = await api('designs', { project, source_id: source.id, requirement: source.text })
  const design = await api('designs/' + id)
  assert.equal(design.requirement, source.text)
  const command = { design_id: id, design_revision: design.revision, url: targetUrl,
    authorized: true, browser_authorized: true }
  const unauthorized = await api(base + '/delegate', { ...command, authorized: false }, 409)
  assert.match(unauthorized.message, /授权/)
  const error = await api(base + '/delegate', command, 409)
  assert.match(error.message, /模型/)
  assert.deepEqual(await api(base), [])
  return command
}

async function verifyOriginal(api, targetUrl) {
  const project = '配送测试'
  const { id: pid } = await api('projects', { name: project })
  const root = 'projects/' + pid
  const base = root + '/cycles'
  await importRequirement(api, base, project, targetUrl)
  console.log('Passed', process.platform, mode, 'requirement import and P5 model readiness guard')
  const csv = await api('files?name=ui.csv',
    '编号,标题,步骤,预期\nUI-001,配送查询,在城市输入框输入“上海”，点击“查询”按钮,页面显示“可配送”')
  const { id } = await api('files/' + csv.id + '/import', { project, columns: csv.columns, sheet: csv.sheet })
  const [draft] = await api(root + '/case-search?q=UI-001')
  assert.equal(draft.design_id, id)
  await api('designs/' + id + '/cases/' + draft.case_id + '/revisions',
    { revision: draft.revision, content: draft.content, confirm: true })
  const [{ case_id, revision, design_revision }] = await api(base + '/cases')
  const cycle = await api(base + '/auto', { url: targetUrl, authorized: true, browser_authorized: true,
    cases: [{ case_id, revision, design_revision }] })
  await verifyGate(api, base + '/' + cycle.id)
  console.log('Passed', process.platform, mode, 'startup, approved case, automatic browser operation, assertion, replay and gate')
}

async function verifyGate(api, path, observed = requests) {
  let detail
  for (let n = 0; n < 240; n++) {
    detail = await api(path)
    if (!['queued', 'running'].includes(detail.status)) break
    await pause(250)
  }
  const run = detail.runs.at(-1)
  assert.equal(detail.status, 'awaiting_signoff', 'Automatic UI cycle stopped: ' +
    JSON.stringify([detail.status, detail.delegation?.issue, run.error, run.results.map(r => r.summary)]))
  assert.equal(run.report.passed, detail.delegation ? 2 : 1)
  assert.equal(detail.signature, null)
  assert.deepEqual(observed.splice(0).sort(), detail.delegation ? ['/availability', '上海'] : ['上海'])
  const history = await api('cycles/' + detail.id + '/output?limit=500')
  const log = history.filter(e => e.run_id === run.id)
  if (detail.delegation) {
    assert.equal(detail.delegation.acceptance.length, 2)
    assert.ok(run.report.markdown.includes('验收条件与需求原文'))
    if (detail.login_required) {
      const [ui, http] = detail.delegation.acceptance
      assert.equal(ui.evidence.length, 2)
      assert.equal(ui.status, 'verified')
      assert.equal(http.status, 'fallback')
      assert.ok(http.statement.includes('HTTP 200'))
      // Login verification reaches the gate only after automatic regression.
      // Design events and both replies belong to the original run, even after restart.
      const initial = history.filter(e => e.run_id === detail.runs[0].id)
      assert.ok(initial.some(e => e.label === '验收条件语义复核' && e.kind === 'activity.completed'))
      assert.ok(initial.some(e => e.kind === 'progress' && e.text.includes('冗余字段')))
      assert.ok(initial.some(e => e.kind === 'progress' && e.text.includes('AC-001 · 已将条件引用还原')))
      assert.equal(initial.filter(e => e.label === '测试点设计与历史复用' && e.kind === 'activity.started').length, 1)
      console.log('Passed', process.platform, mode, 'P7 independent review, multi-quote evidence, source fallback and report')
      const { decisions, clarifications, questions } = detail.delegation
      assert.equal(clarifications.length, 1, 'Repeated planner questions must not start another round')
      assert.deepEqual(questions, [])
      assert.equal(clarifications[0].replies.length, 2)
      const confirmed = decisions.filter(row => row.source === 'user' && row.status === 'resolved')
      assert.equal(confirmed.length, 2)
      assert.equal(confirmed.find(row => row.question.includes('客户'))?.answer, '企业客户')
      assert.equal(confirmed.find(row => row.question.includes('配送方式'))?.answer, '标准配送')
      assert.ok(initial.some(e => e.label === '独立澄清复核' && e.kind === 'activity.completed'))
      console.log('Passed', process.platform, mode, 'P13 per-question replies, independent review, decision reuse and persistence')
    }
  }
  assert.ok(log.some(e => e.kind === 'activity.dependencies'))
  assert.ok(log.some(e => e.kind === 'report.created'))
  if (detail.delegation && run.kind === 'initial') {
    const roles = new Set(log.filter(e => e.kind === 'activity.completed').map(e => e.role))
    for (const role of ['analyst', 'generator', 'reviewer', 'executor', 'browser']) {
      assert.ok(roles.has(role), 'Missing completed P5 node: ' + role)
    }
    assert.ok(log.some(e => e.role === 'generator' && e.kind === 'progress'))
    assert.ok(log.some(e => e.role === 'gate' && e.kind === 'activity.waiting'))
  }
  const frame = log.findLast(e => e.kind === 'browser.frame' && JSON.parse(e.detail).has_image)
  assert.ok(frame, 'No browser screenshot was recorded')
  const image = await api('cycles/' + detail.id + '/browser/' + frame.activity_id + '/frames/' + JSON.parse(frame.detail).index)
  assert.ok(image.length > 128 && image[0] === 0xff && image[1] === 0xd8)
  return detail
}

async function delegate(api, targetUrl) {
  const project = '全流程委托测试'
  const { id } = await api('projects', { name: project })
  const base = 'projects/' + id + '/cycles'
  const command = await importRequirement(api, base, project, targetUrl)
  await api('models', { name: '验收专用', url: 'https://model.invalid/v1', model: 'offline-delivery', api_key: randomUUID() })
  const cycle = await api(base + '/delegate', command)
  const path = base + '/' + cycle.id
  const detail = await verifyGate(api, path)
  assert.equal(detail.delegation.design_id, command.design_id)
  assert.equal(detail.delegation.generated, 2)
  assert.equal(detail.delegation.review, '覆盖完整')
  assert.equal(detail.cases.length, 2)
  const ids = cases => cases.map(c => c.case_id).sort()
  assert.deepEqual(ids(detail.cases), ids(await api(base + '/cases')))
  assert.equal(detail.runs[0].report.eligible, true)
  console.log('Passed', process.platform, 'P5 source with offline model fixture: import, review, design, admission, HTTP, browser and gate')
  return { path, detail }
}

async function strategyGate(api, path, reopened) {
  let detail
  for (let n = 0; n < 180; n++) {
    detail = await api(path)
    if (!['queued', 'running'].includes(detail.status)) break
    await pause(250)
  }
  assert.equal(detail.status, 'awaiting_signoff', JSON.stringify(detail.delegation))
  assert.deepEqual(detail.delegation.questions, [])
  const [strategy] = detail.delegation.strategies
  assert.equal(strategy.id, 'AC-002')
  assert.equal(strategy.status, 'designed')
  assert.match(strategy.action, /查询/)
  assert.match(strategy.expected, /地址错误/)
  const report = detail.runs.at(-1).report
  assert.equal(report.passed, 2)
  assert.ok(report.eligible && !detail.signature)
  assert.match(report.markdown, /自主测试设计/)
  const events = await api('cycles/' + detail.id + '/output?limit=500')
  for (const label of ['前置浏览器探索', '自主测试设计与策略推导']) {
    assert.ok(events.some(e => e.label === label && e.kind === 'activity.completed'))
  }
  assert.ok(events.some(e => e.label === '前置浏览器探索' && e.text.includes('已匹配 1 个')))
  assert.deepEqual(requests.splice(0).sort(), reopened ? [] : ['', '/availability'])
  console.log('Passed', process.platform, reopened ? 'packaged reopen' : 'source',
    'P14 read-only preflight, missing design recovery, inferred action and assertion, live events and release gate')
  return detail
}

async function verifyStrategy(api, url) {
  const project = '自主设计验证'
  const { id } = await api('projects', { name: project })
  const base = 'projects/' + id + '/cycles'
  const source = await api('files?name=read-only.md',
    'GET /availability 返回 HTTP 200，available = true。\n查询后页面显示“地址错误”。')
  const { id: designId } = await api('designs', { project, source_id: source.id, requirement: source.text })
  const design = await api('designs/' + designId)
  const cycle = await api(base + '/delegate', { design_id: designId, design_revision: design.revision, url,
    authorized: true, browser_authorized: true })
  const path = base + '/' + cycle.id
  await strategyGate(api, path, false)
  return path
}

async function verifyIsolation(api, url, savedPath) {
  let path = savedPath
  if (!path) {
    const project = '执行策略纠错与隔离'
    const { id } = await api('projects', { name: project })
    const base = 'projects/' + id + '/cycles'
    const requirement = ['GET /availability 返回 HTTP 200，available = true。',
      '用户点击“查询”按钮，页面显示“地址错误”。', '已有会话仅上传“预算.v2.xlsx”后，原会话标题保持不变。'].join('\n')
    const source = await api('files?name=scenarios.md', requirement)
    const { id: designId } = await api('designs', { project, source_id: source.id, requirement })
    const design = await api('designs/' + designId)
    const cycle = await api(base + '/delegate', { design_id: designId, design_revision: design.revision, url,
      authorized: true, browser_authorized: true })
    path = base + '/' + cycle.id
  }
  let detail
  for (let n = 0; n < 180; n++) {
    detail = await api(path)
    if (!['queued', 'running'].includes(detail.status)) break
    await pause(250)
  }
  const d = detail.delegation
  assert.equal(detail.status, 'blocked', JSON.stringify(d))
  assert.equal(d.stage, 'execution', JSON.stringify(d))
  assert.equal(detail.allow_writes, false)
  assert.ok(d.field_diagnostics.some(r => r.action === 'filtered' && r.path === '$.allow_writes'))
  assert.deepEqual(d.questions, [])
  assert.deepEqual(d.scenarios.map(s => s.execution_status ?? s.status), ['passed', 'passed', 'blocked'])
  const strategy = d.strategies.find(s => s.id === 'AC-002')
  assert.equal(strategy.attempts, 2)
  assert.equal(strategy.history[0].code, 'target_mismatch')
  const events = await api('cycles/' + detail.id + '/output?limit=500')
  for (const id of [strategy.history[0].activity_id, strategy.activity_id, d.scenarios[1].activity_id]) {
    assert.ok(id && events.some(e => e.activity_id === id && e.kind === 'activity.completed'))
  }
  const report = detail.runs.at(-1).report
  assert.equal(report.eligible, false)
  assert.deepEqual(report.coverage.map(c => c.status), ['passed', 'passed', 'unverified'])
  assert.match(report.markdown, /场景依赖与隔离/)
  assert.deepEqual(requests.splice(0).sort(), savedPath ? [] : ['', '/availability'])
  console.log('Passed', process.platform, savedPath ? 'packaged reopen' : 'source',
    'P15 strategy repair, partial HTTP and browser execution, node replay and release hold')
  return path
}

async function verifyDynamic(api, url, savedPath) {
  let path = savedPath
  let previous
  if (!path) {
    const project = '会话标题与文件'
    const { id } = await api('projects', { name: project })
    const base = 'projects/' + id + '/cycles'
    const requirement = ['已有会话仅上传“预算.v2.xlsx”后，原会话标题保持不变。',
      '在“问题”输入框依次发送“你好”、“查一下四季度回款计划”、“按月列出”，回复包含“按月列出”，会话标题发生变化，会话标题长度不超过50个字符。',
      '点击“导出”按钮，下载文件“result.csv”。'].join('\n')
    const source = await api('files?name=dynamic.md', requirement)
    const { id: designId } = await api('designs', { project, source_id: source.id, requirement })
    const design = await api('designs/' + designId)
    const cycle = await api(base + '/delegate', { design_id: designId, design_revision: design.revision,
      url: new URL('/dialogue', url).href, authorized: true, browser_authorized: true,
      allow_writes: true, prepare_sessions: true })
    path = base + '/' + cycle.id
  } else {
    const reopened = await api(path)
    assert.equal(reopened.status, 'awaiting_signoff')
    assert.equal(reopened.runs.length, 1)
    assert.deepEqual(operations, [], 'Reopening a reviewed task must not replay writes')
    previous = reopened.runs[0]
    assert.ok(previous.report.eligible && !reopened.signature)
    await api(path + '/actions', { revision: reopened.revision, action: 'return',
      note: '验证已确认的动态用例', report_id: previous.report.id })
    const returned = await api(path)
    assert.equal(returned.status, 'returned')
    await api(path + '/actions', { revision: returned.revision, action: 'supplement',
      note: '仅在本机测试页重新验证同一批写入与导出', browser_authorized: true })
  }
  let detail
  for (let n = 0; n < 260; n++) {
    detail = await api(path)
    if (!['queued', 'running'].includes(detail.status)) break
    await pause(250)
  }
  const run = detail.runs.at(-1)
  assert.equal(detail.status, 'awaiting_signoff', JSON.stringify([detail.delegation, run.results]))
  assert.deepEqual(detail.delegation.questions, [])
  assert.ok(run.report.eligible && !detail.signature)
  assert.deepEqual(run.report.coverage.map(c => c.status), ['passed', 'passed', 'passed'])
  assert.deepEqual(operations.splice(0).sort(), ['nasus 测试会话', 'xlsx', '你好', '查一下四季度回款计划', '按月列出', 'export'].sort())
  assert.equal(detail.prepare_sessions, true)
  assert.deepEqual([...instances.values()].sort((a, b) => a.length - b.length),
    [['nasus 测试会话', 'xlsx'], ['你好', '查一下四季度回款计划', '按月列出']])
  instances.clear()
  if (previous) {
    assert.equal(detail.runs.length, 2)
    assert.notEqual(run.report.id, previous.report.id)
    assert.deepEqual(run.case_ids, previous.case_ids)
  }
  const events = []
  for (;;) {
    const batch = await api('cycles/' + detail.id + '/output?limit=500&after=' + (events.at(-1)?.seq ?? 0))
    events.push(...batch)
    if (batch.length < 500) break
    assert.ok(batch.at(-1).seq > batch[0].seq)
  }
  if (!previous) assert.ok(events.some(e => e.kind === 'progress' && e.text.includes('合成测试文件')))
  assert.equal(detail.allow_writes, true)
  const notices = detail.delegation.field_diagnostics
  for (const [action, path] of [['filtered', '$.analysis'], ['retry', '$.execute_now'], ['recovered', '$.execute_now']]) {
    const notice = notices.find(n => n.action === action && n.path === path)
    assert.ok(notice && events.some(e => e.activity_id === notice.activity_id && e.item_id === 'model.field'))
  }
  assert.ok(!JSON.stringify([detail, events]).includes('p17-private-description'))
  assert.ok(!JSON.stringify([detail, events]).includes('private-test-chat-'))
  for (const scene of detail.delegation.scenarios.slice(0, 2)) {
    assert.equal(scene.environment.instance, scene.id)
    assert.ok(events.some(e => e.activity_id === scene.activity_id && e.text.includes('环境准备')))
  }
  console.log('Passed', process.platform, savedPath ? mode + ' authorized retest' : 'source',
    'P18 two independent conversations, synthetic prerequisite, live preparation and scoped replay')
  console.log('Passed', process.platform, savedPath ? mode + ' authorized retest' : 'source',
    'P17 field filtering, autonomous correction, unchanged grants, private values omitted and node replay')
  for (const scene of detail.delegation.scenarios) {
    assert.equal(scene.execution_status, 'passed')
    assert.ok(events.some(e => e.kind === 'execution.step' && e.activity_id === scene.activity_id))
  }
  console.log('Passed', process.platform, savedPath ? mode + ' authorized retest' : 'source',
    'P16 generated XLSX upload, unchanged baseline, three replies, title and download evidence')
  return path
}

async function sign(api, path, detail) {
  const run = detail.runs.at(-1)
  await api(path + '/actions', { revision: detail.revision, action: 'sign', name: '测试签署人',
    note: '验收脚本模拟人工确认', report_id: run.report.id })
  const signed = await api(path)
  assert.equal(signed.status, 'released')
  assert.equal(signed.signature.report_id, run.report.id)
  assert.match(await api(path + '/report?run_id=' + run.id), /测试签署人/)
  console.log('Passed', process.platform, mode, 'P5 explicit signoff and signed report export')
}

async function verifyHandoff(api, { path, detail }) {
  // Reopen an existing reviewed task in the unmodified packaged executable.
  // No model calls or credentials are needed for re-executing its frozen plan.
  const reopened = await api(path)
  assert.equal(reopened.status, 'awaiting_signoff')
  assert.equal(reopened.runs[0].report.id, detail.runs[0].report.id)
  await api(path + '/actions', { revision: reopened.revision, action: 'return',
    note: '验证新一轮测试', report_id: reopened.runs[0].report.id })
  const returned = await api(path)
  assert.equal(returned.status, 'returned')
  await api(path + '/actions', { revision: returned.revision, action: 'supplement',
    note: '复测原范围', browser_authorized: true })
  const retested = await verifyGate(api, path)
  assert.equal(retested.runs.length, 2)
  assert.notEqual(retested.runs[1].report.id, reopened.runs[0].report.id)
  assert.deepEqual(retested.cases.map(c => c.case_id), reopened.cases.map(c => c.case_id))
  await api(path + '/actions', { revision: retested.revision, action: 'sign', name: '测试签署人',
    note: '旧报告不能准出', report_id: reopened.runs[0].report.id }, 409)
  assert.equal((await api(path)).signature, null)
  console.log('Passed', process.platform, mode, 'P5 reopen, return, HTTP and browser retest and new report')
  await sign(api, path, retested)
}

async function launch(home, fixture, verify, env = process.env) {
  const useDesktop = packaged && !fixture
  const exe = useDesktop ? executable : python
  assert.ok(existsSync(exe), 'Missing executable: ' + exe)
  const marker = join(home, 'running.port')
  // A Windows process terminated by the harness can leave a stale marker.
  // Its predecessor has exited and its workspace lock has been released.
  rmSync(marker, { force: true, maxRetries: 5, retryDelay: 200 })
  const args = fixture ? ['-m', 'scripts.verify_personal_delegate', home] : [
    ...(useDesktop ? [] : ['-m', 'apps.api.app.personal']),
    '--data-dir', home, '--port', '0', '--no-browser', '--no-tray',
  ]
  const app = spawn(exe, args, { cwd: useDesktop ? home : process.cwd(), env, stdio: 'inherit', windowsHide: true })
  const exit = once(app, 'exit')
  try {
    for (let n = 0; n < 600; n++) {
      if (existsSync(marker) && readFileSync(marker, 'ascii').trim()) break
      assert.equal(app.exitCode, null, 'Launcher exited during startup')
      await pause(100)
    }
    assert.ok(existsSync(marker), 'Timed out starting nasus')
    const port = readFileSync(marker, 'ascii').trim()
    assert.match(port, /^\d+$/)
    return await verify(await connect('http://127.0.0.1:' + port), port)
  } finally {
    if (app.exitCode === null) app.kill(win ? 'SIGTERM' : 'SIGINT')
    await exit
  }
}

// Give only the app an invalid browser override. The independent UI driver
// still has a working engine, so it can repair the setting like a user.
async function verifyBrowserSettings(home, url) {
  const missing = join(home, 'missing', win ? 'chrome.exe' : 'chromium')
  const override = { ...process.env, NASUS_PERSONAL_CHROMIUM: missing }
  const saved = await launch(home, false, async (api, port) => {
    const initial = await api('browser/environment')
    assert.equal(initial.mode, 'auto')
    assert.equal(initial.override, missing)
    assert.ok(initial.driver_version)
    const detected = initial.candidates.find(c => c.available && ['system', 'playwright'].includes(c.source))
    if (win && !process.env.NASUS_PERSONAL_CHROMIUM) assert.ok(detected, 'No installed Windows browser detected')
    const browser = process.env.NASUS_PERSONAL_CHROMIUM || detected?.path
    assert.ok(browser && existsSync(browser), 'A local Chrome, Edge or Chromium is required for the portal check')
    const project = '浏览器环境验收'
    const { id } = await api('projects', { name: project })
    const path = 'projects/' + id + '/cycles/login'
    const login = action => api(path, { action, url })
    await login('open')
    let failed = await login('status')
    for (let n = 0; n < 100 && failed.state === 'opening'; n++) {
      await pause(150)
      failed = await login('status')
    }
    assert.equal(failed.state, 'failed', 'A startup failure must not appear as an expired login')
    assert.equal(failed.stage, 'path')
    assert.equal(failed.code, 'not_found')
    assert.ok(failed.message && failed.suggestion)
    const tester = spawn(python, ['scripts/verify_personal_browser.py', port, new URL(url).port,
      project, browser, missing], { stdio: 'inherit', windowsHide: true })
    const [status] = await once(tester, 'exit')
    assert.equal(status, 0, 'Browser configuration UI did not complete')
    const environment = await api('browser/environment')
    assert.equal(environment.mode, 'manual')
    assert.ok(environment.path && environment.revision > initial.revision)
    const ready = await login('status')
    assert.equal(ready.state, 'ready')
    await api(path, { action: 'forget', login_id: ready.login_id, url })
    // The ordinary UI runner also has to use the saved path, even though
    // this process still has the unusable environment override.
    await verifyOriginal(api, url)
    return environment.path
  }, override)
  await launch(mkdtempSync(join(home, 'separate-workspace-')), false, async api => {
    const other = await api('browser/environment')
    assert.equal(other.mode, 'auto')
    assert.equal(other.path, '')
  })
  await launch(home, false, async api => {
    const current = await api('browser/environment')
    assert.equal(current.mode, 'manual')
    assert.equal(current.path, saved)
    const reset = await api('browser/check', { revision: current.revision, path: '', save: true })
    assert.ok(reset.ok && reset.saved && reset.browser)
    const restored = await api('browser/environment')
    assert.equal(restored.mode, 'auto')
    assert.equal(restored.path, '')
    assert.ok(restored.revision > current.revision)
  })
  console.log('Passed', process.platform, mode, 'browser discovery, failure guidance, UI self-check, login retry, persistence and reset')
}

const home = mkdtempSync(join(tmpdir(), 'nasus UI 验收-'))
const isolated = mkdtempSync(join(tmpdir(), 'nasus UI 验收-'))
try {
  target.listen(0, '127.0.0.1')
  await once(target, 'listening')
  const url = 'http://127.0.0.1:' + target.address().port + '/delivery'
  if (withLogin) await verifyBrowserSettings(home, url)
  else await launch(home, false, api => verifyOriginal(api, url))
  if (!packaged || handoff) {
    const record = await launch(isolated, true, async api => {
      const result = await delegate(api, url)
      result.strategyPath = await verifyStrategy(api, url)
      result.isolationPath = await verifyIsolation(api, url)
      result.dynamicPath = await verifyDynamic(api, url)
      if (!handoff) {
        await verifyDynamic(api, url, result.dynamicPath)
        await sign(api, result.path, result.detail)
      }
      return result
    })
    if (handoff) await launch(isolated, false, async api => {
      await strategyGate(api, record.strategyPath, true)
      await verifyIsolation(api, url, record.isolationPath)
      await verifyDynamic(api, url, record.dynamicPath)
      await verifyHandoff(api, record)
    })
  }
  if (withLogin) await verifyLogin({ launch, handoff, page, importRequirement, verifyGate, sign })
} finally {
  target.close()
  target.closeAllConnections()
  for (const dir of [home, isolated]) rmSync(dir, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 })
}
