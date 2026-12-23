const { test } = require('node:test')
const assert = require('node:assert/strict')
const {
  loginBinding, loginEntry, loginReady, repeatsWrites,
} = require('../../apps/portal/src/personal/cycleLogin.ts')
const { fromDefaults, requestFor, changeAddress, position, stages } = require('../../apps/portal/src/personal/delegation.ts')
const { cycleLabels } = require('../../apps/portal/src/personal/cycles.ts')

const projectId = 'project-1'
const url = 'https://qa.example.org:8443/app#/orders'
const design = { project_id: projectId, id: 'd1', mode: 'auto', revision: 1 }
const login = { projectId, url, id: 'window-1' }

test('anonymous launch remains the default and never uses a previously remembered window', () => {
  const settings = fromDefaults({ url, login_id: login.id, allow_writes: true })
  assert.equal(settings.login, 'off')
  assert(loginReady(settings.login, projectId, url))
  const body = requestFor(projectId, design, settings)
  assert(!Object.hasOwn(body, 'login_id'))
  assert(!body.allow_writes)
})

test('a project preference remembers the switch only and blocks submission until confirmation', () => {
  const settings = fromDefaults({ url, login_id: login.id, login_required: true })
  assert.equal(settings.login, 'required')
  assert(!loginReady(settings.login, projectId, url))
  assert.throws(() => requestFor(projectId, design, settings), /统一认证/)
  const request = requestFor(projectId, design, { ...settings, login })
  assert.equal(request.login_id, login.id)
  assert.equal(request.allow_writes, false)
  assert(!Object.hasOwn(request, 'login'))
})

test('switching projects or changing an address requires a fresh local status and write authorization', () => {
  assert.deepEqual(loginBinding(login, projectId, ' ' + url + ' '), { login_id: login.id })
  for (const [pid, entry] of [[projectId, url + '/next'], ['project-2', url], [projectId, 'https://qa.example.org/app']]) {
    assert(!loginReady(login, pid, entry))
    assert.throws(() => loginBinding(login, pid, entry), /统一认证/)
  }
  const next = changeAddress({ ...fromDefaults({ url }), login, allow_writes: true }, url + '/next')
  assert.equal(next.login, 'required')
  assert.equal(next.allow_writes, false)
  assert.throws(() => requestFor(projectId, design, next), /统一认证/)
})

test('the login window opens a business entry and does not accept callback or credential URLs', () => {
  assert.equal(loginEntry(url), url)
  assert.equal(loginEntry('http://localhost:8765/app?city=sh'), 'http://localhost:8765/app?city=sh')
  for (const value of ['?code=abc', '?SAMLResponse=abc', '#/callback?ticket=abc', '#/login?%63ode=abc', '?access_token=abc']) {
    assert.throws(() => loginEntry('https://example.org/app' + value))
  }
  assert.throws(() => loginEntry('https://user:x@example.org/'))
})

test('login interruption keeps the appropriate phase and only replayed execution needs write consent', () => {
  assert.equal(cycleLabels.waiting_login, '等待登录')
  for (const [login_resume, title] of [['queued', '测试执行'], ['waiting_fix', '缺陷与报告'], ['awaiting_signoff', '人工准出']]) {
    assert.equal(stages[position('execution', 'waiting_login', login_resume)], title)
    assert.equal(repeatsWrites({ allow_writes: true, login_resume }), login_resume === 'queued')
    assert(!repeatsWrites({ allow_writes: false, login_resume }))
  }
})

test('login startup and target navigation failures are separate from an expired login', () => {
  const { loginStatus } = require('../../apps/portal/src/personal/cycleLogin.ts')
  for (const stage of ['driver', 'path', 'launch', 'context', 'page']) {
    assert.equal(loginStatus({ state: 'failed', stage }), '窗口启动失败')
  }
  assert.equal(loginStatus({ state: 'failed', stage: 'navigation' }), '业务入口访问失败')
  assert.equal(loginStatus({ state: 'expired' }), '登录已失效')
  assert.equal(loginStatus({ state: 'pending' }), '等待手动登录')
})

test('browser selection keeps an invalid saved path visible and resets to auto only explicitly', () => {
  const { browserChoices, browserRequest, initialBrowser, browserStage } =
    require('../../apps/portal/src/personal/browserOptions.ts')
  const path = String.raw`C:\Program Files\Google\Chrome\Application\chrome.exe`
  const found = { name: 'Chrome', path, available: true, source: 'system' }
  const missing = { name: 'Edge', path: 'D:/old/msedge.exe', available: false, source: 'manual' }
  const settings = {
    mode: 'manual', path: missing.path, revision: 11, override: path,
    candidates: [missing, found, { ...found, source: 'environment' }],
  }
  assert.deepEqual(browserChoices(settings), [found])
  assert.equal(initialBrowser(settings), 'custom')
  assert.equal(initialBrowser({ ...settings, path }), path)
  assert.equal(initialBrowser({ ...settings, mode: 'auto', path: '' }), '')
  for (const blank of ['', ' ', '""']) assert.equal(browserRequest(settings, 'custom', blank), undefined)
  assert.deepEqual(browserRequest(settings, 'custom', ' "' + path + '" '), { path, revision: 11 })
  assert.deepEqual(browserRequest(settings, path, 'other'), { path, revision: 11 })
  assert.deepEqual(browserRequest(settings, '', path), { path: '', revision: 11 })
  assert.equal(browserStage('page'), '创建页面')
  assert.equal(browserStage('unknown'), '浏览器检查')
})

test('environment check is available before a target is set and on reauthorization without auto-opening', async t => {
  const path = require('node:path')
  const root = path.resolve(__dirname, '../../apps/portal')
  const portal = require('node:module').createRequire(path.join(root, 'package.json'))
  const { createElement } = portal('react')
  const { renderToStaticMarkup } = portal('react-dom/server')
  const server = await portal('vite').createServer({
    root, configFile: false, server: { middlewareMode: true, hmr: false, ws: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  })
  t.after(() => server.close())
  global.document = { querySelector: () => ({ content: '' }) }
  t.after(() => { delete global.document })
  const { LoginOption, CycleLogin } = await server.ssrLoadModule('/src/personal/LoginPanel.tsx')
  for (const form of [
    createElement(LoginOption, { projectId, url: '', value: 'off' }),
    createElement(LoginOption, { projectId, url: '', value: 'required' }),
    createElement(LoginOption, { projectId, url, value: 'required' }),
    createElement(CycleLogin, { cycle: { project_id: projectId, origin: url, status: 'waiting_login' } }),
  ]) {
    const text = renderToStaticMarkup(form)
    assert.match(text, /<details class="browserEnvironment"><summary>浏览器环境自检/)
    assert.doesNotMatch(text, /开始自检|登录已失效|窗口启动失败/)
  }
})
