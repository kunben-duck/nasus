import { spawnSync } from 'node:child_process'
import { existsSync } from 'node:fs'
import { join } from 'node:path'

const python = process.env.NASUS_PERSONAL_PYTHON || join('.nasus', 'personal-venv',
  process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
if (!existsSync(python)) {
  console.error('请先按 docs/personal.md 安装个人版依赖。')
  process.exit(1)
}
const [command, ...args] = process.argv.slice(2)
const commands = {
  start: ['-m', 'apps.api.app.personal', ...args],
  test: ['-m', 'unittest', 'discover', '-s', 'apps/api/personal_tests', '-v'],
  package: ['-m', 'PyInstaller', '--noconfirm', '--distpath', process.env.NASUS_PERSONAL_DISTPATH || 'output/personal/app',
    '--workpath', 'output/personal/build', 'scripts/personal.spec'],
}
const result = spawnSync(python, commands[command], { stdio: 'inherit' })
if (result.error) throw result.error
process.exitCode = result.status ?? 1
