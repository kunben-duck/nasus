// Smoke-test the packaged executable without access to team runtime configuration.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { existsSync, mkdtempSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { setTimeout as pause } from 'node:timers/promises'

const mac = process.platform === 'darwin'
const binary = resolve('output/personal/app', mac
  ? 'Nasus Personal.app/Contents/MacOS/Nasus Personal'
  : 'Nasus Personal/Nasus Personal.exe')
assert.ok(existsSync(binary), 'Run npm run package:personal first.')
const home = mkdtempSync(resolve('output/personal/offline-'))
const portFile = resolve(home, 'running.port')
const env = Object.fromEntries(Object.entries(process.env).filter(([k]) =>
  /^(HOME|USERPROFILE|APPDATA|LOCALAPPDATA|SYSTEMROOT|PATH|TEMP|TMP|TMPDIR|LANG)$/i.test(k)))

function start() {
  return spawn(binary, ['--data-dir', home, '--port', '0', '--no-browser', '--no-tray'],
    { env, cwd: home, stdio: 'ignore' })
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
  const workbook = await fetch(api + 'designs/' + id + '/exports/cases.xlsx?revision=1', { headers })
  assert.equal(workbook.status, 200)
  const preview = await upload('cases.xlsx', await workbook.arrayBuffer())
  assert.equal(preview.count, 1)
  assert.deepEqual(preview.examples[0].steps, csv.examples[0].steps)
}

async function check(id) {
  const app = start()
  const exit = once(app, 'exit')
  const previous = existsSync(portFile) ? readFileSync(portFile, 'ascii') : ''
  try {
    for (let n = 0; n < 200; n++) {
      if (existsSync(portFile) && readFileSync(portFile, 'ascii') !== previous) break
      assert.equal(app.exitCode, null, 'Unexpected exit at startup')
      await pause(100)
    }
    const url = 'http://127.0.0.1:' + readFileSync(portFile, 'ascii')
    const html = await (await fetch(url)).text()
    const session = html.match(/name="personal-session" content="([^"]+)"/)?.[1]
    assert.ok(session)
    assert.equal((await (await fetch(url + '/readyz')).json()).status, 'ready')
    const headers = { 'X-Personal-Session': session, 'Content-Type': 'application/json', 'Idempotency-Key': 'offline-test' }
    const api = url + '/local/v1/'
    const state = await (await fetch(api + 'workspace', { headers })).json()
    assert.equal(state.models.length, 0)
    assert.equal(state.designs.length, id ? 1 : 0)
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
console.log('Packaged startup, second launch, offline save, reopen, Markdown, CSV & Excel passed:', home)
