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
import { monitor, verifyExplore, verifyExplorationNodes } from './verify-personal-explore.mjs'
import { verifyWorkflow } from './verify-personal-workflow.mjs'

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
const withExplore = process.argv.includes('--with-explore')
assert.ok(!handoff || packaged, '--with-handoff requires --packaged and a source Python environment')
assert.ok(!withLogin || !packaged || handoff, 'Use --with-handoff to check login recovery in the packaged app')
assert.ok(!withExplore || !packaged || handoff, 'Use --with-handoff to check browser exploration in the packaged app')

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
const target = createServer((request, response) => {
  const url = new URL(request.url, 'http://127.0.0.1')
  if (request.method === 'GET' && url.pathname === '/delivery') {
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
      signal: AbortSignal.timeout(path.endsWith('/stream') ? 90000 : path.endsWith('/login') ? 60000 : 15000),
    })
    if (expectedError) {
      assert.equal(response.status, expectedError, path)
      return response.json()
    }
    if (!response.ok) throw new Error(path + ' failed: ' + response.status + ' ' + await response.text())
    if (response.headers.get('content-type')?.startsWith('text/event-stream')) {
      return response.body.pipeThrough(new TextDecoderStream())
    }
    if (response.headers.get('content-type') === 'image/jpeg') return Buffer.from(await response.arrayBuffer())
    if (response.headers.get('content-type')?.startsWith('text/markdown')) return response.text()
    return response.json()
  }
}

async function importRequirement(api, base, project, targetUrl, requirement) {
  const source = await api('files?name=delivery.md', requirement ??
    '在城市输入框输入“上海”，点击“查询”按钮，页面显示“可配送”。\nGET /availability 返回 HTTP 200，available = true。')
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
  const log = (await api('cycles/' + detail.id + '/output?limit=500')).filter(e => e.run_id === run.id)
  if (detail.explore) verifyExplorationNodes(run, log)
  assert.ok(log.some(e => e.kind === 'activity.dependencies'))
  assert.ok(log.some(e => e.kind === 'report.created'))
  if (detail.delegation && run.kind === 'initial') {
    const roles = new Set(log.filter(e => e.kind === 'activity.completed').map(e => e.role))
    for (const role of ['analyst', 'generator', 'reviewer', 'executor', 'browser']) {
      assert.ok(roles.has(role), 'Missing completed P5 node: ' + role)
    }
    assert.ok(log.some(e => e.role === 'generator' && e.kind === 'progress'))
    assert.ok(!log.some(e => e.kind === 'progress' && e.text.includes('个字符')))
    assert.ok(log.some(e => e.role === 'gate' && e.kind === 'activity.waiting'))
    const fallback = log.find(e => e.label === '验收条件原文回退' && e.kind === 'activity.completed')
    assert.ok(fallback, 'Missing verbatim recovery activity')
    assert.ok(log.some(e => e.kind === 'activity.dependencies' && JSON.parse(e.detail).requires.includes(fallback.activity_id)))
  }
  await verifyFrame(api, detail.id, log)
  return detail
}

async function verifyFrame(api, cycleId, log) {
  const frame = log.findLast(e => e.kind === 'browser.frame' && JSON.parse(e.detail).has_image)
  assert.ok(frame, 'No browser screenshot was recorded')
  const image = await api('cycles/' + cycleId + '/browser/' + frame.activity_id + '/frames/' + JSON.parse(frame.detail).index)
  assert.ok(image.length > 128 && image[0] === 0xff && image[1] === 0xd8)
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
  const [untouched, restored] = detail.delegation.acceptance
  const [ui, apiText] = detail.delegation.requirement.split('\n')
  assert.equal(untouched.description, ui)
  assert.equal(restored.original_description, 'GET /availability 不返回 HTTP 200，available = true。')
  assert.equal(restored.correction_reason, '原文要求返回 HTTP 200，草稿却要求不返回。')
  assert.equal(restored.fallback, true)
  assert.equal(restored.verification, 'exact')
  assert.equal(restored.description, apiText)
  assert.deepEqual(detail.delegation.criteria, [ui, apiText])
  assert.deepEqual(detail.cases.find(c => c.basis === apiText)?.criterion_ids, ['AC-002'])
  assert.equal(detail.cases.length, 2)
  const ids = cases => cases.map(c => c.case_id).sort()
  assert.deepEqual(ids(detail.cases), ids(await api(base + '/cases')))
  assert.equal(detail.runs[0].report.eligible, true)
  console.log('Passed', process.platform, 'P5 source with offline model fixture: import, review, design, admission, HTTP, browser and gate')
  console.log('Passed', process.platform, 'P7 source: reversed expectation repaired from original evidence before admission')
  return { path, detail }
}

async function verifyConflict(api, targetUrl) {
  const project = '配送需求冲突'
  const { id: pid } = await api('projects', { name: project })
  const base = 'projects/' + pid + '/cycles'
  const requirement = '查询上海的配送范围，页面显示“可配送”。\n查询上海的配送范围，页面显示“不可配送”。'
  const { id: design_id } = await api('designs', { project, requirement })
  const { revision: design_revision } = await api('designs/' + design_id)
  const { id } = await api(base + '/delegate', { design_id, design_revision, url: targetUrl,
    authorized: true, browser_authorized: true, explore: true })
  const path = base + '/' + id
  const { current } = await monitor(api, path)
  const detail = await api(path)
  assert.equal(detail.status, 'blocked', detail.delegation.issue)
  const [item] = detail.delegation.acceptance
  assert.equal(item.verdict, 'clarify')
  assert.equal(item.issue_kind, 'conflict')
  assert.deepEqual(item.evidence.map(e => e.text), requirement.split('\n'))
  assert.equal(detail.delegation.questions.length, 1)
  assert.ok(current.some(e => e.role === 'reviewer' && e.kind === 'progress' && e.text.includes(item.id)))
  assert.deepEqual(detail.cases, [])
  assert.deepEqual(requests, [], 'A disputed requirement must not reach the target')
  return [project, id, 'conflict']
}

async function sign(api, path, detail, phase = 'P5') {
  const run = detail.runs.at(-1)
  await api(path + '/actions', { revision: detail.revision, action: 'sign', name: '测试签署人',
    note: '验收脚本模拟人工确认', report_id: run.report.id })
  const signed = await api(path)
  assert.equal(signed.status, 'released')
  assert.equal(signed.signature.report_id, run.report.id)
  assert.match(await api(path + '/report?run_id=' + run.id), /测试签署人/)
  console.log('Passed', process.platform, mode, phase, 'explicit signoff and signed report export')
}

async function verifyHandoff(api, { path, detail }) {
  // Reopen an existing reviewed task in the unmodified packaged executable.
  // No model calls or credentials are needed for re-executing its frozen plan.
  const reopened = await api(path)
  assert.equal(reopened.status, 'awaiting_signoff')
  assert.equal(reopened.runs[0].report.id, detail.runs[0].report.id)
  assert.deepEqual(reopened.delegation.acceptance, detail.delegation.acceptance)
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

async function launch(home, fixture, verify) {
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
  const app = spawn(exe, args, { cwd: useDesktop ? home : process.cwd(), stdio: 'inherit', windowsHide: true })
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

async function verifyPortal(port, ...route) {
  const check = spawn(python, ['-m', 'scripts.verify_personal_portal', port, ...route],
    { stdio: 'inherit', windowsHide: true })
  assert.equal((await once(check, 'exit'))[0], 0, 'Personal portal browser check failed')
}

const home = mkdtempSync(join(tmpdir(), 'nasus UI 验收-'))
const isolated = mkdtempSync(join(tmpdir(), 'nasus UI 验收-'))
try {
  target.listen(0, '127.0.0.1')
  await once(target, 'listening')
  const url = 'http://127.0.0.1:' + target.address().port + '/delivery'
  await launch(home, false, async (api, port) => {
    await verifyOriginal(api, url)
    if (withExplore) {
      await verifyPortal(port)
      console.log('Passed', process.platform, mode, 'P6 personal UI startup and browser exploration controls')
    }
  })
  if (!packaged || handoff) {
    const record = await launch(isolated, true, async (api, port) => {
      const result = await delegate(api, url)
      if (!handoff) await sign(api, result.path, result.detail)
      if (withExplore) {
        result.conflict = await verifyConflict(api, url)
        if (!handoff) await verifyPortal(port, ...result.conflict)
      }
      return result
    })
    if (handoff) await launch(isolated, false, async (api, port) => {
      await verifyHandoff(api, record)
      if (record.conflict) await verifyPortal(port, ...record.conflict)
    })
    if (record.conflict) console.log('Passed', process.platform, mode, 'P7 blocked conflict, evidence comparison and clarification control')
  }
  if (withLogin) await verifyLogin({ launch, handoff, page, importRequirement, verifyGate, sign, explore: withExplore })
  if (withExplore) {
    const checks = { launch, handoff, importRequirement, verifyFrame, verifyPortal, sign }
    await verifyExplore(checks)
    await verifyWorkflow(checks)
  }
} finally {
  target.close()
  target.closeAllConnections()
  for (const dir of [home, isolated]) rmSync(dir, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 })
}
