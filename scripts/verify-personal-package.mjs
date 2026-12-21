// Smoke-test the packaged executable without access to team runtime configuration.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { resolve } from 'node:path'
import { setTimeout as pause } from 'node:timers/promises'

const mac = process.platform === 'darwin'
const dist = process.env.NASUS_PERSONAL_DISTPATH || 'output/personal/app'
const binary = resolve(dist, mac
  ? 'Nasus Personal.app/Contents/MacOS/Nasus Personal'
  : 'Nasus Personal/Nasus Personal.exe')
assert.ok(existsSync(binary), 'Packaged executable not found: ' + binary)
const internal = resolve(dist, mac ? 'Nasus Personal.app/Contents/Frameworks' : 'Nasus Personal/_internal')
const lock = readFileSync('apps/api/app/personal/requirements.txt', 'utf8').split(/\r?\n/)
for (const name of ['deepagents', 'langchain-openai', 'langgraph-checkpoint-sqlite']) {
  const pin = lock.find(line => line.startsWith(name + '=='))
  assert.ok(pin, 'Missing lock for ' + name)
  const info = name.replaceAll('-', '_') + '-' + pin.split('==')[1] + '.dist-info'
  assert.ok(existsSync(resolve(internal, info, 'METADATA')), 'Missing packaged metadata: ' + pin)
}
assert.ok(existsSync(resolve(internal, 'sqlite_vec', mac ? 'vec0.dylib' : 'vec0.dll')), 'Missing sqlite-vec')

const driver = resolve(internal, 'playwright', 'driver')
assert.ok(existsSync(resolve(driver, mac ? 'node' : 'node.exe')), 'Missing Playwright driver')
assert.ok(existsSync(resolve(driver, 'package', 'cli.js')), 'Missing Playwright CLI')

const home = mkdtempSync(resolve('output/personal/offline-'))
const portFile = resolve(home, 'running.port')
const env = {
  ...Object.fromEntries(Object.entries(process.env).filter(([k]) => /^(SYSTEMROOT|PATH|LANG)$/i.test(k))),
  HOME: home, USERPROFILE: home, APPDATA: home, LOCALAPPDATA: home,
  TEMP: home, TMP: home, TMPDIR: home,
}

function start() {
  return spawn(binary, ['--data-dir', home, '--port', '0', '--no-browser', '--no-tray'],
    { env, cwd: home, stdio: 'ignore' })
}

async function checkTasks(api, headers, projectId) {
  const roles = await fetch(api + 'model-roles', { headers })
  assert.equal(roles.status, 200)
  const settings = await roles.json()
  for (const role of ['controller', 'analyst', 'generator']) assert.equal(settings[role], null)
  if (projectId) {
    assert.ok(!("max_calls" in settings) && !("max_tokens" in settings))
    const tasks = await fetch(api + 'projects/' + projectId + '/tasks', { headers })
    assert.equal(tasks.status, 200)
    assert.deepEqual(await tasks.json(), [])
    return
  }
  const updated = await fetch(api + 'model-roles', { method: 'PUT', headers,
    body: JSON.stringify({ controller: null, analyst: null, generator: null }) })
  assert.equal(updated.status, 200)
  const blocked = await fetch(api + 'tasks', { method: 'POST',
    headers: { ...headers, 'Idempotency-Key': 'offline-no-model' },
    body: JSON.stringify({ project: 'offline', message: 'offline task' }) })
  assert.equal(blocked.status, 409, 'Task without a configured model must be rejected')
}

async function checkFiles(api, headers) {
  async function upload(name, body) {
    const response = await fetch(api + 'files?name=' + name, { headers, body, method: 'POST' })
    assert.equal(response.status, 200, 'Failed to preview ' + name)
    return response.json()
  }
  const requirement = readFileSync('apps/api/personal_tests/fixtures/order-filter.md')
  const document = await upload('order.md', requirement)
  assert.equal(document.text, requirement.toString().trim())
  const csv = await upload('cases.csv', '编号,标题,步骤,预期\nA,筛选,"打开\n重置","列表\n全部"')
  const imported = await fetch(api + 'files/' + csv.id + '/import', {
    method: 'POST', headers: { ...headers, 'Idempotency-Key': 'offline-import' },
    body: JSON.stringify({ project: '回读', columns: csv.columns, sheet: csv.sheet }),
  })
  assert.equal(imported.status, 201)
  const { id } = await imported.json()
  const space = await (await fetch(api + 'workspace', { headers })).json()
  const project = space.designs.find(row => row.id === id).project_id
  for (const term of ['A', '重置', '全部']) {
    const response = await fetch(api + 'projects/' + project + '/case-search?q=' + encodeURIComponent(term), { headers })
    assert.equal(response.status, 200)
    const hits = await response.json()
    assert.equal(hits.length, 1)
    assert.equal(hits[0].design_id, id)
    assert.equal(hits[0].confirmed, false)
    assert.deepEqual(hits[0].content.steps, csv.examples[0].steps)
  }
  const workbook = await fetch(api + 'designs/' + id + '/exports/cases.xlsx?revision=1', { headers })
  assert.equal(workbook.status, 200)
  const preview = await upload('cases.xlsx', await workbook.arrayBuffer())
  assert.equal(preview.count, 1)
  assert.deepEqual(preview.examples[0].steps, csv.examples[0].steps)
}

async function check(id) {
  // Windows may leave this test-only marker behind after terminating the previous process.
  rmSync(portFile, { force: true })
  const started = performance.now()
  const app = start()
  const exit = once(app, 'exit')
  try {
    let port
    for (let n = 0; n < 600; n++) {
      port = existsSync(portFile) ? readFileSync(portFile, 'ascii') : ''
      if (port) break
      assert.equal(app.exitCode, null, 'Unexpected exit at startup')
      await pause(100)
    }
    assert.ok(port, 'Timed out waiting for packaged startup')
    const url = 'http://127.0.0.1:' + port
    const html = await (await fetch(url)).text()
    const session = html.match(/name="personal-session" content="([^"]+)"/)?.[1]
    assert.ok(session)
    assert.equal((await (await fetch(url + '/readyz')).json()).status, 'ready')
    console.log(`Packaged process to ready (${id ? 'reopened workspace' : 'new workspace'}): ${Math.round(performance.now() - started)} ms`)
    const headers = { 'X-Personal-Session': session, 'Content-Type': 'application/json', 'Idempotency-Key': 'offline-test' }
    const api = url + '/local/v1/'
    const state = await (await fetch(api + 'workspace', { headers })).json()
    assert.equal(state.models.length, 0)
    assert.deepEqual(state.tasks, [])
    assert.equal(state.generator_id, null)
    assert.equal(state.designs.length, id ? 1 : 0)
    await checkTasks(api, headers, state.designs[0]?.project_id)
    if (id) {
      const item = await (await fetch(api + 'designs/' + id, { headers })).json()
      assert.equal(item.requirement, '离线保存需求')
      assert.equal(item.status, 'draft')
      assert.equal(item.jobs.length, 0)
      await checkFiles(api, headers)
      return
    }
    const duplicate = start()
    try {
      const [code] = await once(duplicate, 'exit', { signal: AbortSignal.timeout(15000) })
      assert.equal(code, 0)
    } finally {
      if (duplicate.exitCode === null) duplicate.kill()
    }
    const saved = await fetch(api + 'designs', { headers, method: 'POST',
      body: JSON.stringify({ project: '空白工作空间', requirement: '离线保存需求' }) })
    assert.equal(saved.status, 202)
    return (await saved.json()).id
  } finally {
    app.kill(mac ? 'SIGINT' : 'SIGTERM')
    await exit
  }
}

const id = await check()
assert.ok(id)
await check(id)
console.log('Packaged dependencies, tasks, model roles, startup, second launch, offline save, reopen, Markdown, CSV, history & Excel passed:', home)
