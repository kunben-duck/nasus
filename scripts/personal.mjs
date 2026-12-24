import { spawnSync } from 'node:child_process'
import { existsSync, readdirSync } from 'node:fs'
import { homedir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { ensurePortal, runNpm } from './personal-portal.mjs'

const root = fileURLToPath(new URL('../', import.meta.url))
const win = process.platform === 'win32'
const envDir = join(root, '.nasus', 'personal-venv')
const python = process.env.NASUS_PERSONAL_PYTHON || join(envDir, win ? 'Scripts/python.exe' : 'bin/python')

function check(result) {
  if (result.error) throw result.error
  if (result.status !== 0) process.exit(result.status ?? 1)
}

function run(executable, args) {
  check(spawnSync(executable, args, { cwd: root, stdio: 'inherit', env: { PYTHONUTF8: '1', ...process.env } }))
}

function createEnvironment() {
  const choices = win ? [['py', '-3.12'], ['python3.12'], ['python']] : [['python3.12'], ['python3']]
  // uv-managed CPython can be installed without a shell shim on PATH.
  const managed = process.env.UV_PYTHON_INSTALL_DIR || join(homedir(), '.local', 'share', 'uv', 'python')
  if (!win && existsSync(managed)) {
    for (const name of readdirSync(managed).filter(n => /^cpython-3\.12(?:\.\d+)?-/.test(n))) {
      choices.push([join(managed, name, 'bin', 'python3.12')])
    }
  }
  for (const [exe, ...options] of choices) {
    const probe = spawnSync(exe, [...options, '-c', 'import sys; sys.exit(sys.version_info[:2] != (3, 12))'],
      { stdio: 'ignore' })
    if (probe.status !== 0) continue
    console.log('[nasus] 正在创建个人版 Python 3.12 虚拟环境…')
    run(exe, [...options, '-m', 'venv', '--without-pip', envDir])
    return
  }
  throw new Error('未找到 Python 3.12。请安装 Python 3.12 或设置 NASUS_PERSONAL_PYTHON 指向已有解释器。')
}

function main([command, ...args]) {
  const start = command === 'dev' || command === 'start'
  if (!existsSync(python)) {
    if (process.env.NASUS_PERSONAL_PYTHON) throw new Error('找不到 NASUS_PERSONAL_PYTHON 指定的解释器，请核对路径。')
    if (!start) throw new Error('请先运行 npm run dev:personal 准备个人版依赖。')
    createEnvironment()
  }
  if (command === 'dev') {
    ensurePortal(root)
    check(runNpm(root, ['run', 'build:personal']))
  }
  if (start) return run(python, ['-m', 'apps.api.app.personal', ...args])
  if (command === 'test') return run(python, ['-m', 'unittest', 'discover', '-s', 'apps/api/personal_tests', '-v'])
  if (command === 'package') return run(python, ['-m', 'PyInstaller', '--noconfirm', '--distpath',
    process.env.NASUS_PERSONAL_DISTPATH || 'output/personal/app', '--workpath', 'output/personal/build', 'scripts/personal.spec'])
  throw new Error('请选择 dev、start、test 或 package。')
}

try {
  main(process.argv.slice(2))
} catch (error) {
  console.error('[nasus]', error.message)
  process.exitCode = 1
}
