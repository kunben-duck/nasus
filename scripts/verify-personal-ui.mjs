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
const exe = packaged
  ? resolve(process.env.NASUS_PERSONAL_DISTPATH || 'output/personal/app', desktop)
  : resolve(process.env.NASUS_PERSONAL_PYTHON || join('.nasus', 'personal-venv', win ? 'Scripts/python.exe' : 'bin/python'))
assert.ok(existsSync(exe), 'Missing executable: ' + exe)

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
  } else {
    response.writeHead(404).end()
  }
})

async function verify(url, targetUrl) {
  const html = await (await fetch(url)).text()
  const session = html.match(/name="personal-session" content="([^"]+)"/)?.[1]
  assert.ok(session, 'Personal page did not load')
  const bundle = html.match(/<script[^>]+src="(\/assets\/[^"]+\.js)"/)?.[1]
  assert.ok(bundle && (await fetch(url + bundle)).ok, 'Missing personal UI bundle')
  assert.equal((await (await fetch(url + '/readyz')).json()).status, 'ready')
  async function api(path, body) {
    const post = body !== undefined
    const csv = typeof body === 'string'
    const response = await fetch(url + '/local/v1/' + path, {
      method: post ? 'POST' : 'GET',
      headers: { 'X-Personal-Session': session, 'Idempotency-Key': randomUUID(),
        'Content-Type': csv ? 'text/csv' : 'application/json' },
      body: csv ? body : JSON.stringify(body),
      signal: AbortSignal.timeout(15000),
    })
    if (!response.ok) throw new Error(path + ' failed: ' + response.status + ' ' + await response.text())
    if (response.headers.get('content-type') === 'image/jpeg') return Buffer.from(await response.arrayBuffer())
    return response.json()
  }
  const project = '配送测试'
  const { id: pid } = await api('projects', { name: project })
  const csv = await api('files?name=ui.csv',
    '编号,标题,步骤,预期\nUI-001,配送查询,在城市输入框输入“上海”，点击“查询”按钮,页面显示“可配送”')
  const { id } = await api('files/' + csv.id + '/import', { project, columns: csv.columns, sheet: csv.sheet })
  const root = 'projects/' + pid
  const [draft] = await api(root + '/case-search?q=UI-001')
  assert.equal(draft.design_id, id)
  await api('designs/' + id + '/cases/' + draft.case_id + '/revisions',
    { revision: draft.revision, content: draft.content, confirm: true })
  const base = root + '/cycles'
  const [{ case_id, revision, design_revision }] = await api(base + '/cases')
  const cycle = await api(base + '/auto', { url: targetUrl, authorized: true, browser_authorized: true,
    cases: [{ case_id, revision, design_revision }] })
  let detail
  for (let n = 0; n < 240; n++) {
    detail = await api(base + '/' + cycle.id)
    if (!['queued', 'running'].includes(detail.status)) break
    await pause(250)
  }
  const run = detail.runs.at(-1)
  assert.equal(detail.status, 'awaiting_signoff', 'Automatic UI cycle stopped: ' +
    JSON.stringify([detail.status, run.error, run.results.map(r => r.summary)]))
  assert.equal(run.report.passed, 1)
  assert.equal(detail.signature, null)
  assert.deepEqual(requests, ['上海'])
  const log = await api('cycles/' + cycle.id + '/output?limit=500')
  const frame = log.findLast(e => e.kind === 'browser.frame' && JSON.parse(e.detail).has_image)
  assert.ok(frame, 'No browser screenshot was recorded')
  const image = await api('cycles/' + cycle.id + '/browser/' + frame.activity_id + '/frames/' + JSON.parse(frame.detail).index)
  assert.ok(image.length > 128 && image[0] === 0xff && image[1] === 0xd8)
  console.log('Passed', process.platform, mode, 'startup, approved case, automatic browser operation, assertion, replay and gate')
}

const home = mkdtempSync(join(tmpdir(), 'nasus UI 验收-'))
try {
  target.listen(0, '127.0.0.1')
  await once(target, 'listening')
  const args = packaged ? [] : ['-m', 'apps.api.app.personal']
  const app = spawn(exe, [...args, '--data-dir', home, '--port', '0', '--no-browser', '--no-tray'],
    { cwd: packaged ? home : process.cwd(), stdio: 'inherit', windowsHide: true })
  const exit = once(app, 'exit')
  try {
    const marker = join(home, 'running.port')
    for (let n = 0; n < 600; n++) {
      if (existsSync(marker) && readFileSync(marker, 'ascii').trim()) break
      assert.equal(app.exitCode, null, 'Launcher exited during startup')
      await pause(100)
    }
    assert.ok(existsSync(marker), 'Timed out starting nasus')
    const port = readFileSync(marker, 'ascii').trim()
    assert.match(port, /^\d+$/)
    await verify('http://127.0.0.1:' + port, 'http://127.0.0.1:' + target.address().port + '/delivery')
  } finally {
    if (app.exitCode === null) app.kill(win ? 'SIGTERM' : 'SIGINT')
    await exit
  }
} finally {
  target.close()
  target.closeAllConnections()
  rmSync(home, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 })
}
