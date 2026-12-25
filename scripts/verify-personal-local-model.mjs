// Exercise real model transport, persistence and tool probes in a disposable workspace.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { once } from 'node:events'
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { setTimeout as pause } from 'node:timers/promises'

const mode = process.argv[2]
assert.ok(['--source', '--packaged'].includes(mode), 'Specify --source or --packaged')
const packaged = mode === '--packaged'
const win = process.platform === 'win32'
const desktop = process.platform === 'darwin' ? 'Nasus Personal.app/Contents/MacOS/Nasus Personal'
  : 'Nasus Personal/Nasus Personal' + (win ? '.exe' : '')
const executable = packaged ? resolve(process.env.NASUS_PERSONAL_DISTPATH || 'output/personal/app', desktop)
  : resolve(process.env.NASUS_PERSONAL_PYTHON || join('.nasus', 'personal-venv', win ? 'Scripts/python.exe' : 'bin/python'))
assert.ok(existsSync(executable), 'Missing executable: ' + executable)

const calls = []
function chat(request, response) {
  const chunks = []
  request.on('data', data => chunks.push(data))
  request.on('end', () => {
    const { messages, tools, model } = JSON.parse(Buffer.concat(chunks).toString())
    const result = messages.at(-1)
    const phase = tools ? 'probe' : result.role === 'tool' ? 'receipt' : 'connect'
    calls.push({ model, phase, host: request.headers.host, method: request.method, path: request.url,
      hasKey: 'authorization' in request.headers })
    if (model === 'local-host' && phase === 'connect') {
      response.writeHead(200, { 'Content-Type': 'text/event-stream', 'X-Request-ID': 'local-stream' })
      for (const delta of [{ role: 'assistant', reasoning_content: 'private-thought' }, { content: '{"ok":' }, { content: 'true}' }]) {
        response.write('data: ' + JSON.stringify({ choices: [{ index: 0, delta }] }) + '\n\n')
      }
      const end = { model, choices: [{ index: 0, delta: {}, finish_reason: 'stop' }], usage: { total_tokens: 12 } }
      response.end('data: ' + JSON.stringify(end) + '\n\ndata: [DONE]\n\n')
      return
    }
    const message = { role: 'assistant', content: phase === 'receipt' ? result.content : '{"ok":true}' }
    if (phase === 'probe') {
      message.content = ''
      message.tool_calls = [{ id: 'local-check', type: 'function',
        function: { name: 'check_receipt', arguments: '{}' } }]
    }
    response.writeHead(200, { 'Content-Type': 'application/json' })
    response.end(JSON.stringify({ model, choices: [{ message, finish_reason: tools ? 'tool_calls' : 'stop' }] }))
  })
}

const servers = []
async function listen(host, handler, port = 0) {
  const server = createServer(handler)
  server.listen(port, host)
  try {
    await once(server, 'listening')
  } catch (error) {
    // Never send requests to an existing model if the example port is occupied.
    if (port && ['EADDRINUSE', 'EACCES'].includes(error.code)) return listen(host, handler)
    throw error
  }
  servers.push(server)
  return server.address().port
}

async function launch(home, proxy, verify) {
  const marker = join(home, 'running.port')
  rmSync(marker, { force: true, maxRetries: 5, retryDelay: 200 })
  const env = Object.fromEntries(Object.entries(process.env).filter(([k]) => !/^(http|https|no|all)_proxy$/i.test(k)))
  Object.assign(env, { HTTP_PROXY: proxy, HTTPS_PROXY: proxy, ALL_PROXY: proxy, NO_PROXY: '' })
  const args = [...(packaged ? [] : ['-m', 'apps.api.app.personal']),
    '--data-dir', home, '--port', '0', '--no-browser', '--no-tray']
  const app = spawn(executable, args, { env, cwd: packaged ? home : process.cwd(), stdio: 'inherit', windowsHide: true })
  const exit = once(app, 'exit')
  try {
    let port
    for (let n = 0; n < 600; n++) {
      if (existsSync(marker) && (port = readFileSync(marker, 'ascii').trim())) break
      assert.equal(app.exitCode, null, 'Unexpected exit during startup')
      await pause(100)
    }
    assert.match(port || '', /^\d+$/, 'Timed out waiting for launcher')
    const url = 'http://127.0.0.1:' + port
    const html = await (await fetch(url)).text()
    const session = html.match(/name="personal-session" content="([^"]+)"/)?.[1]
    assert.ok(session, 'Personal page did not load')
    await verify(async (path, body, status) => {
      const response = await fetch(url + '/local/v1/' + path, {
        method: body ? 'POST' : 'GET', body: JSON.stringify(body), signal: AbortSignal.timeout(45000),
        headers: { 'Content-Type': 'application/json', 'X-Personal-Session': session, 'Idempotency-Key': randomUUID() },
      })
      const data = await response.json()
      assert.equal(response.status, status, path + ': ' + (data.message ?? response.status))
      return data
    })
  } finally {
    if (app.exitCode === null) app.kill(win ? 'SIGTERM' : 'SIGINT')
    await exit
  }
}

const home = mkdtempSync(join(tmpdir(), 'nasus 本地模型-'))
try {
  const v4 = await listen('127.0.0.1', chat, 60091)
  const v6 = await listen('::1', chat)
  let proxied = 0
  const proxy = 'http://127.0.0.1:' + await listen('127.0.0.1', (_, response) => {
    proxied++
    response.writeHead(502).end()
  })
  const models = [
    { model: 'local-v4', url: 'http://127.0.0.1:' + v4 + '/v1' },
    { model: 'local-host', url: 'http://localhost:' + v4 + '/v1/chat/completions', api_key: '' },
    { model: 'local-v6', url: 'http://[::1]:' + v6 + '/v1' },
  ]
  const ids = []
  await launch(home, proxy, async api => {
    const options = { name: '本地测试', allow_http: true }
    await api('models', { ...options, ...models[0] }, 422)
    assert.equal(calls.length, 0, 'A local connection requires confirmation before contacting the model')
    assert.deepEqual((await api('model-logs', undefined, 200)).items, [])
    for (const item of models) {
      if (item.model === 'local-host') {
        await api('model-logs/settings', { detailed: true, retention_days: 3 }, 200)
      }
      const { id } = await api('models', { ...options, ...item, allow_local: true }, 201)
      assert.ok(id)
      ids.push(id)
    }
  })
  await launch(home, proxy, async api => {
    const log = await api('model-logs?source=connect', undefined, 200)
    assert.deepEqual(log.settings, { detailed: true, retention_days: 3 })
    assert.equal(log.items.length, 3)
    assert.ok(log.items.every(item => item.status === 'success' && !('request' in item)))
    const summary = await api('model-logs/' + log.items[2].id, undefined, 200)
    assert.equal(summary.detailed, false)
    assert.equal(summary.request, null)
    const detail = await api('model-logs/' + log.items[1].id, undefined, 200)
    assert.equal(detail.request_id, 'local-stream')
    assert.equal(detail.request.model, 'local-host')
    assert.equal(detail.response.choices[0].message.content, '{"ok":true}')
    assert.equal(detail.usage.total_tokens, 12)
    assert.equal(detail.frames.length, 5)
    assert.ok(detail.first_token_ms != null && detail.elapsed_ms >= detail.first_token_ms)
    assert.ok(!JSON.stringify(detail).includes('private-thought'))
    const saved = (await api('workspace', undefined, 200)).models
    assert.deepEqual(saved.map(m => m.id), ids)
    assert.deepEqual(saved.map(m => m.url), models.map(m => m.url))
    for (const id of ids) {
      const result = await api('models/' + id + '/capabilities', {}, 200)
      assert.equal(result.tools, true, result.message)
    }
    const probes = await api('model-logs?source=probe&status=success', undefined, 200)
    assert.equal(probes.items.length, 6)
    assert.equal(new Set(probes.items.map(item => item.trace_id)).size, 3)
    assert.equal((await api('model-logs/clear', { confirm: true }, 200)).deleted, 9)
    assert.deepEqual((await api('model-logs', undefined, 200)).items, [])
    assert.equal((await api('workspace', undefined, 200)).models.length, 3)
    console.log('Passed', process.platform, mode, 'model logs: summary, SSE, redaction, restart, trace and cleanup')
  })
  assert.equal(proxied, 0, 'The model transport used the proxy')
  const expected = item => ({ model: item.model, host: new URL(item.url).host,
    method: 'POST', path: '/v1/chat/completions', hasKey: false })
  assert.deepEqual(calls, [
    ...models.map(item => ({ ...expected(item), phase: 'connect' })),
    ...models.flatMap(item => ['probe', 'receipt'].map(phase => ({ ...expected(item), phase }))),
  ])
  console.log('Passed', process.platform, mode, 'local models: keyless IPv4, localhost, IPv6, direct transport, restart and tools')
} finally {
  for (const server of servers) {
    server.close()
    server.closeAllConnections()
  }
  rmSync(home, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 })
}
