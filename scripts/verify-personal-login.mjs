// The only identity provider here is a second disposable server on loopback.
// It has no accounts, passwords, tokens or access to a user's normal browser.
import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { once } from 'node:events'
import { mkdtempSync, rmSync } from 'node:fs'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { setTimeout as pause } from 'node:timers/promises'

async function waitFor(read, done, message) {
  for (let count = 0; count < 300; count++) {
    const value = await read()
    if (done(value)) return value
    await pause(200)
  }
  assert.fail(message)
}

async function serve(server) {
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  return 'http://127.0.0.1:' + server.address().port
}

function site(page) {
  const state = { count: 0, ready: 0, checks: [], builds: [], version: 'v1', expired: false }
  const provider = createServer((req, res) => {
    if (req.url === '/choose') {
      state.count++
      res.writeHead(200, { 'Content-Type': 'text/html' }).end(`<!doctype html>
        <title>Offline identity fixture</title>
        <script>fetch('/decision').then(() => location.replace('${state.origin}/welcome'))</script>`)
    } else if (req.url === '/decision') {
      // Hold the mock provider page until the test acts as the user. The
      // application may not accept this different origin as a logged-in page.
      const approve = () => res.writeHead(204).end()
      state.approve = approve
      res.on('close', () => {
        if (state.approve === approve) state.approve = undefined
      })
    } else res.writeHead(404).end()
  })
  const app = createServer((req, res) => {
    const url = new URL(req.url, state.origin)
    res.setHeader('Cache-Control', 'no-store')
    if (url.pathname === '/welcome') {
      // A fixed public flag, valid only in this disposable fixture. Chromium
      // handles its lifetime. No browser storage is exported to the test.
      state.expired = false
      return res.writeHead(302, { Location: '/delivery',
        'Set-Cookie': 'nasus-delivery-fixture=yes; HttpOnly; SameSite=Lax; Path=/' }).end()
    }
    if (url.pathname === '/favicon.ico') return res.writeHead(204).end()
    if (req.headers.cookie !== 'nasus-delivery-fixture=yes' || (state.expired && url.pathname === '/delivery')) {
      if (url.pathname === '/delivery') return res.writeHead(302, { Location: state.provider + '/choose' }).end()
      return res.writeHead(401).end()
    }
    if (url.pathname === '/delivery') {
      return res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' })
        .end(page + `<script>addEventListener('load', () => fetch('/loaded'))</script>`)
    }
    if (url.pathname === '/loaded') {
      state.ready++
      return res.writeHead(204).end()
    }
    if (url.pathname === '/check') {
      const city = url.searchParams.get('city')
      state.checks.push(city)
      return res.writeHead(200, { 'Content-Type': 'text/plain; charset=utf-8' }).end(city === '上海' ? '可配送' : '无效')
    }
    res.setHeader('Content-Type', 'application/json')
    if (url.pathname === '/availability') {
      state.checks.push(url.pathname)
      return res.end(JSON.stringify({ available: state.version === 'v2' }))
    }
    if (url.pathname === '/version') {
      state.builds.push(state.version)
      res.end(JSON.stringify({ build: state.version }))
      // Change deployment only after both real checks and the final v1 probe.
      if (state.checks.length === 2) state.version = 'v2'
      return
    }
    res.writeHead(404).end()
  })
  return Object.assign(state, { app, identity: provider })
}

async function authorize(api, base, fixture) {
  const url = fixture.origin + '/delivery'
  const login = (action, login_id) => api(base + '/login', { action, url, login_id })
  const previous = fixture.ready
  const opened = await login('open')
  assert.ok(opened.login_id, 'Login window failed to open')
  const waiting = await waitFor(() => login('status'), view => view.state !== 'opening', 'Could not launch browser')
  assert.equal(waiting.state, 'pending', waiting.message)
  await waitFor(() => fixture.approve, Boolean, 'Timed out waiting for the mock provider')
  await api(base + '/login', { action: 'confirm', url, login_id: opened.login_id }, 409)
  fixture.approve()
  fixture.approve = undefined
  await waitFor(() => fixture.ready, n => n > previous, 'Browser did not return to the target')
  const confirmed = await login('confirm', opened.login_id)
  assert.equal(confirmed.state, 'ready')
  assert.equal((await login('status')).login_id, confirmed.login_id)
  const other = await api(base + '/login', { action: 'status', url: fixture.provider + '/choose' })
  assert.equal(other.state, 'none')
  return confirmed.login_id
}

async function forget(api, base, fixture, login_id) {
  const url = fixture.origin + '/delivery'
  await api(base + '/login', { action: 'forget', login_id, url })
  assert.equal((await api(base + '/login', { action: 'status', url })).state, 'none')
}

async function answerBusinessQuestions(api, path, fixture) {
  const detail = await waitFor(() => api(path), d => !['queued', 'running'].includes(d.status),
    'Timed out waiting for clarification')
  assert.equal(detail.status, 'blocked', detail.delegation.issue)
  const pending = detail.delegation.pending_decisions
  assert.equal(pending?.length, 2, JSON.stringify([detail.delegation.issue, detail.delegation.questions]))
  assert.equal(new Set(pending.map(item => item.id)).size, 2)
  assert.deepEqual(fixture.checks, [], 'No business checks before both replies')
  const history = await api('cycles/' + detail.id + '/output?limit=500')
  assert.ok(history.some(e => e.label === '独立澄清复核' && e.kind === 'progress'))
  const replies = pending.map(item => {
    assert.deepEqual(item.criteria, ['AC-001'])
    assert.equal(item.kind, 'missing')
    const answer = item.question.includes('客户') ? '企业客户' : '标准配送'
    assert.ok(item.options.includes(answer))
    return { id: item.id, answer }
  })
  // Submit in reverse order so a positional association would fail the test.
  await api(path + '/actions', { action: 'clarify', revision: detail.revision, replies: replies.reverse() })
}

async function initial(api, fixture, importRequirement, verifyGate) {
  const project = '离线统一认证验收'
  const { id } = await api('projects', { name: project })
  const base = 'projects/' + id + '/cycles'
  const url = fixture.origin + '/delivery'
  const command = await importRequirement(api, base, project, url, '前提：上海配送查询仅核对指定客户类型与配送方式的预置数据。\n')
  await api('models', { name: '验收专用', url: 'https://model.invalid/v1', model: 'offline-delivery', api_key: randomUUID() })
  const login_id = await authorize(api, base, fixture)
  const other = await api('projects', { name: '独立项目' })
  assert.equal((await api('projects/' + other.id + '/cycles/login', { action: 'status', url })).state, 'none')
  const cycle = await api(base + '/delegate', { ...command, login_id, auto_regress: true, build_path: '/version' })
  const path = base + '/' + cycle.id
  const defaults = await api(base + '/delegate-defaults')
  assert.ok(defaults.login_required && !defaults.login_id)
  await answerBusinessQuestions(api, path, fixture)
  const detail = await waitFor(() => api(path), d => !['queued', 'running', 'waiting_fix'].includes(d.status),
    'Automatic regression did not complete')
  assert.equal(detail.status, 'awaiting_signoff', JSON.stringify([detail.status, detail.login_message,
    detail.runs.at(-1).error, detail.delegation.issue, detail.delegation.questions]))
  assert.equal(detail.login_required, true)
  assert.deepEqual(detail.runs.map(r => [r.kind, r.build, r.report.failed]), [['initial', 'v1', 1], ['regression', 'v2', 0]])
  assert.deepEqual(detail.issues.map(issue => issue.state), ['closed'])
  assert.deepEqual(fixture.builds.slice(0, 2), ['v1', 'v1'])
  assert.ok(fixture.builds.filter(build => build === 'v2').length >= 3)
  assert.deepEqual(fixture.checks.splice(0, 2).sort(), ['/availability', '上海'])
  await verifyGate(api, path, fixture.checks)
  assert.equal(fixture.count, 1, 'Regression must reuse the confirmed browser')
  const history = await api('cycles/' + cycle.id + '/output?limit=500')
  const stored = JSON.stringify([defaults, detail, history])
  for (const privateValue of [fixture.provider, 'nasus-delivery-fixture', login_id]) {
    assert.ok(!stored.includes(privateValue), 'Private login data appeared in the test record')
  }
  console.log('Passed', process.platform, 'P5 offline cross-origin login, project isolation, protected UI/API, build watch and automatic regression with one login')
  return { base, path }
}

async function supplement(api, fixture, { base, path }, handoff, verifyGate, sign) {
  const detail = await api(path)
  const report_id = detail.runs.at(-1).report.id
  assert.equal(detail.status, 'awaiting_signoff')
  if (handoff) assert.equal((await api(base + '/login', { action: 'status', url: fixture.origin + '/delivery' })).state, 'none')
  else fixture.expired = true
  const priorReady = fixture.ready
  await api(path + '/actions', { revision: detail.revision, action: 'return', note: '补测原范围', report_id })
  const returned = await api(path)
  await api(path + '/actions', { revision: returned.revision, action: 'supplement', browser_authorized: true, note: '重新核对' })
  const blocked = await waitFor(() => api(path), d => !['queued', 'running'].includes(d.status), 'Expected a login pause')
  assert.equal(blocked.status, 'waiting_login')
  assert.equal(blocked.login_resume, 'queued')
  assert.equal(blocked.signature, null)
  assert.deepEqual(blocked.issues, detail.issues)
  // A live browser follows the site's redirect. The Agent must hand off
  // without operating the provider or reaching the application again.
  const visits = handoff ? 1 : 2
  assert.equal(fixture.count, visits)
  assert.equal(fixture.ready, priorReady)
  assert.equal(blocked.runs.at(-1).results.some(row => row.steps.some(step => step.method === 'UI')), false)
  const window = await api(base + '/login', { action: 'status', url: fixture.origin + '/delivery' })
  if (handoff) {
    assert.equal(window.state, 'none')
  } else {
    assert.equal(window.state, 'pending')
    assert.equal(typeof fixture.approve, 'function', 'The original sign-in page must remain open')
    assert.equal(window.diagnostic.code, blocked.login_diagnostic.code)
    assert.ok(['off_origin', 'login_route'].includes(window.diagnostic.code))
  }
  const outputPath = 'cycles/' + blocked.id + '/output?limit=500'
  const before = await api(outputPath)
  assert.ok(before.some(event => event.run_id === blocked.runs.at(-1).id &&
    event.kind === 'activity.waiting' && event.text.includes('登录')))
  const login_id = await authorize(api, base, fixture)
  assert.ok(!JSON.stringify(before).includes(fixture.provider), 'Provider URL appeared in the execution trace')
  assert.deepEqual(await api(outputPath), before, 'No output or screenshots during manual login')
  await api(path + '/actions', { revision: blocked.revision, action: 'reauth', login_id })
  const fresh = await verifyGate(api, path, fixture.checks)
  assert.equal(fresh.runs.at(-1).id, blocked.runs.at(-1).id)
  assert.equal(fresh.runs.length, 3)
  assert.deepEqual(fresh.issues, detail.issues)
  assert.equal(fixture.count, visits + (handoff ? 1 : 0))
  if (!handoff) assert.notEqual(window.login_id, login_id, 'Manual confirmation must renew the grant')
  await sign(api, path, fresh)
  await forget(api, base, fixture, login_id)
  console.log('Passed', process.platform, handoff ? 'executable restart' : 'expired browser login',
    'P5 waiting for login, explicit reauthorization, same-run retest, release and cleanup')
}

export async function verifyLogin({ launch, handoff, page, importRequirement, verifyGate, sign }) {
  const fixture = site(page)
  const home = mkdtempSync(join(tmpdir(), 'nasus UI 验收-'))
  try {
    fixture.origin = await serve(fixture.app)
    fixture.provider = await serve(fixture.identity)
    const task = await launch(home, true, async api => {
      const record = await initial(api, fixture, importRequirement, verifyGate)
      if (!handoff) await supplement(api, fixture, record, false, verifyGate, sign)
      return record
    })
    if (handoff) await launch(home, false, api => supplement(api, fixture, task, true, verifyGate, sign))
  } finally {
    for (const server of [fixture.identity, fixture.app]) {
      server.close()
      server.closeAllConnections()
    }
    rmSync(home, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 })
  }
}
