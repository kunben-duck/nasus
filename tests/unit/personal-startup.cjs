const assert = require('node:assert/strict')
const { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } = require('node:fs')
const { tmpdir } = require('node:os')
const { join } = require('node:path')
const { test } = require('node:test')

async function fixture(t) {
  const { ensurePortal } = await import('../../scripts/personal-portal.mjs')
  const root = mkdtempSync(join(tmpdir(), 'nasus startup '))
  const portal = join(root, 'apps', 'portal')
  const cli = join(root, 'fake npm.cjs')
  const prev = process.env.npm_execpath
  process.env.npm_execpath = cli
  t.after(() => {
    if (prev === undefined) delete process.env.npm_execpath
    else process.env.npm_execpath = prev
    rmSync(root, { recursive: true, force: true })
  })
  const path = name => join(portal, name)
  mkdirSync(portal, { recursive: true })
  const manifest = { dependencies: { ui: '^1' }, devDependencies: { vite: '^8' } }
  const lock = { packages: {
    '': manifest,
    'node_modules/ui': { version: '1.1.0' },
    'node_modules/ui/node_modules/sub': { version: '2.0.0' },
    'node_modules/vite': { version: '8.0.3', bin: { vite: 'bin/vite.js' } },
    'node_modules/other': { version: '1.0.0', optional: true, os: ['not-here'], cpu: [process.arch] },
    'node_modules/native': { version: '1.0.0', optional: true, os: [process.platform], cpu: [process.arch] },
  } }
  writeFileSync(path('package.json'), JSON.stringify(manifest))
  writeFileSync(path('package-lock.json'), JSON.stringify(lock))
  writeFileSync(cli, String.raw`
    const fs = require('node:fs')
    const path = require('node:path')
    fs.appendFileSync('calls', JSON.stringify(process.argv.slice(2)) + '\n')
    function put(file, value = '') {
      fs.mkdirSync(path.dirname(file), { recursive: true })
      fs.writeFileSync(file, value)
    }
    if (fs.existsSync('node_modules/.package-lock.json')) process.exit(0)
    for (const [name, pkg] of Object.entries(JSON.parse(fs.readFileSync('package-lock.json')).packages)) {
      if (!name || name === 'node_modules/other') continue
      put(name + '/package.json', JSON.stringify(pkg))
    }
    put('node_modules/vite/bin/vite.js')
    put('node_modules/.bin/vite' + (process.platform === 'win32' ? '.cmd' : ''))
    put('node_modules/.package-lock.json', '{}')
  `)
  return { check: () => ensurePortal(root), path, cli, manifest, lock }
}

test('personal startup installs from the portal lock once, then checks locally without npm', async t => {
  const { check, path, manifest, lock } = await fixture(t)
  check()
  check()
  const args = JSON.parse(readFileSync(path('calls'), 'utf8'))
  assert.equal(args[0], 'install')
  for (const arg of ['--no-save', '--include=dev', '--include=optional', '--prefer-offline', '--no-audit']) {
    assert.ok(args.includes(arg))
  }
  assert.equal(readFileSync(path('package.json'), 'utf8'), JSON.stringify(manifest))
  assert.equal(readFileSync(path('package-lock.json'), 'utf8'), JSON.stringify(lock))
  assert.ok(existsSync(path('node_modules/.package-lock.json')))
  assert.equal(existsSync(path('node_modules/other')), false)
})

test('personal startup repairs transitive, native, version and build tool gaps with a warm cache', async t => {
  const { check, path, lock } = await fixture(t)
  check()
  writeFileSync(path('node_modules/keep-me'), 'unchanged')
  for (const file of ['ui/node_modules/sub/package.json', 'native/package.json', 'vite/bin/vite.js']) {
    rmSync(path('node_modules/' + file))
    check()
    assert.ok(existsSync(path('node_modules/' + file)))
  }
  lock.packages['node_modules/ui'].version = '1.2.0'
  writeFileSync(path('package-lock.json'), JSON.stringify(lock))
  check()
  assert.equal(JSON.parse(readFileSync(path('node_modules/ui/package.json'))).version, '1.2.0')
  assert.equal(readFileSync(path('node_modules/keep-me'), 'utf8'), 'unchanged')
})

test('personal startup reports a failed install and rechecks an incomplete install', async t => {
  const { check, cli } = await fixture(t)
  writeFileSync(cli, 'process.exit(1)')
  assert.throws(check, /前端依赖安装失败/)
  writeFileSync(cli, 'process.exit(0)')
  assert.throws(check, /前端依赖仍不完整/)
})

test('personal startup never silently rewrites mismatched dependency manifests', async t => {
  const { check, path } = await fixture(t)
  writeFileSync(path('package.json'), '{"dependencies":{"ui":"^2"}}')
  assert.throws(check, /锁文件不一致/)
  assert.equal(existsSync(path('calls')), false)
})
