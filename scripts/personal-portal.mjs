import { spawnSync } from 'node:child_process'
import { existsSync, readFileSync, rmSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { isDeepStrictEqual } from 'node:util'

export function runNpm(cwd, args, stdio = 'inherit') {
  const npm = process.env.npm_execpath || (process.platform === 'win32'
    ? join(dirname(process.execPath), 'node_modules', 'npm', 'bin', 'npm-cli.js') : '')
  return spawnSync(npm ? process.execPath : 'npm', npm ? [npm, ...args] : args, { cwd, stdio, windowsHide: true })
}

function lockedPackages(portal) {
  let manifest, packages
  try {
    manifest = JSON.parse(readFileSync(join(portal, 'package.json'), 'utf8'))
    packages = JSON.parse(readFileSync(join(portal, 'package-lock.json'), 'utf8')).packages
  } catch {
    throw new Error('无法读取 apps/portal 的 package.json 或 package-lock.json，请检查文件是否完整。')
  }
  const groups = ['dependencies', 'devDependencies', 'optionalDependencies']
  if (!packages?.[''] || groups.some(key => !isDeepStrictEqual(manifest[key] ?? {}, packages[''][key] ?? {})
    || Object.keys(manifest[key] ?? {}).some(name => !packages['node_modules/' + name]))) {
    throw new Error('前端依赖清单与锁文件不一致，请核对 apps/portal 的两个 package 文件。')
  }
  // Vite ships native libraries as optional packages for different platforms.
  // A missing binary for the current platform prevents even a production build.
  const musl = process.platform === 'linux' && !process.report.getReport().header.glibcVersionRuntime
  return Object.entries(packages).filter(([path, pkg]) => {
    if (!path) return false
    if (!pkg.optional) return true
    if (!pkg.os?.includes(process.platform) || !pkg.cpu?.includes(process.arch)) return false
    return musl ? !/-gnu(eabihf)?$/.test(path) : !/-musl$/.test(path)
  })
}

function missing(portal, entries) {
  for (const [path, pkg] of entries) {
    try {
      if (JSON.parse(readFileSync(join(portal, path, 'package.json'), 'utf8')).version !== pkg.version) return path
      for (const tool of ['tsc', 'vite']) {
        if (!pkg.bin?.[tool]) continue
        const bin = process.platform === 'win32' ? tool + '.cmd' : tool
        if (!existsSync(join(portal, path, pkg.bin[tool]))
          || !existsSync(join(portal, 'node_modules', '.bin', bin))) return path
      }
    } catch {
      return path
    }
  }
}

export function ensurePortal(root) {
  const portal = join(root, 'apps', 'portal')
  const entries = lockedPackages(portal)
  if (!missing(portal, entries)) return
  console.error('正在补齐个人版前端依赖…')
  // npm can otherwise trust its cached inventory even when files are gone.
  // Leave the project's package-lock.json and installed packages in place.
  try {
    rmSync(join(portal, 'node_modules', '.package-lock.json'), { force: true })
  } catch {
    throw new Error('无法刷新前端依赖缓存，请检查 apps/portal/node_modules 的写入权限。')
  }
  const args = ['install', '--no-save', '--include=dev', '--include=optional', '--prefer-offline', '--no-audit', '--no-fund']
  const result = runNpm(portal, args, 'ignore')
  if (result.status !== 0) {
    throw new Error('前端依赖安装失败，请检查 npm、内网镜像或离线缓存以及目录写入权限。')
  }
  const unresolved = missing(portal, entries)
  if (unresolved) throw new Error('安装后前端依赖仍不完整，请检查 apps/portal/' + unresolved + '。')
}
