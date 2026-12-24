import type { Candidate, CaseRef, Start } from './cycles'

// The service validates requests too. Catch common credential mistakes before local export.
export function checkSecrets(value: string) {
  if (/bearer\s+|(?:sk-|ghp_|github_pat_)[\w-]{6,}|-----BEGIN .*PRIVATE KEY|(?:password|token|authorization|api[_ -]?key|secret|密码|密钥)["']?\s*[:=：]|https?:\/\/[^/\s]+@/i.test(value)) {
    throw new Error('请移除测试步骤中的凭据。')
  }
}

export function checkPath(path: string) {
  if (!path.startsWith('/') || path.startsWith('//') || /[\s#\\]/.test(path) ||
    /\/\.{1,2}(?:\/|\?|$)/.test(path) || path.length > 2048) {
    throw new Error('请填写以单个 / 开头的路径，不能包含域名、空白、片段或相对目录。')
  }
  let decoded: string
  try { decoded = decodeURIComponent(path) }
  catch { throw new Error('请检查路径中的百分号编码。') }
  checkSecrets(decoded)
}

export const maxCases = 50
export function initialScope(candidates: Candidate[], supplement: boolean) {
  // Don't send a partial project when users expected full coverage.
  return new Set(supplement || candidates.length > maxCases ? [] : candidates.map(c => c.case_id))
}

export function selectedCases(candidates: Candidate[], selected: Set<string>, previous = 0): CaseRef[] {
  if (!previous && !selected.size) throw new Error('请至少选择一条已确认用例。')
  if (selected.size + previous > maxCases) throw new Error('一个周期最多执行 50 条用例。')
  const refs = candidates.filter(c => selected.has(c.case_id))
    .map(({ case_id, revision, design_revision }) => ({ case_id, revision, design_revision }))
  if (refs.length !== selected.size) throw new Error('已确认用例发生变化，请重新选择。')
  return refs
}

export function startAddress(value: string) {
  const url = value.trim()
  if (url.length > 2048) throw new Error('被测系统地址不能超过 2048 个字符。')
  const parts = /^https?:\/\/([^/?#]+)(.*)$/i.exec(url)
  if (!parts || /[\s\\]/.test(url) || !URL.canParse(url)) {
    throw new Error('请填写完整的 HTTP 或 HTTPS 地址，可包含应用路径。')
  }
  const [, server, entry] = parts
  if (server.includes('@')) throw new Error('请移除地址中的账号和密码。')
  if (server.endsWith(':') || new URL(url).port === '0') throw new Error('请检查被测系统的端口。')
  if (/^(localhost|127\.0\.0\.1)$/i.test(server)) throw new Error('本机服务请指定端口。')
  const [path, hash, ...extra] = entry.split('#')
  checkPath(path.startsWith('/') ? path : '/' + path)
  if (hash !== undefined) {
    if (!hash.startsWith('/') || extra.length) throw new Error('应用路由请使用 #/ 开头的路径。')
    checkPath(hash)
  }
  return url
}

export const maxBrowserOrigins = 16

// Match exact origins. Never silently turn a pasted page, wildcard or callback URL into a broader grant.
export function browserAuthorization(entry: string, text = ''): { browser_origins?: string[] } {
  const lines = text.split('\n').map(line => line.trim()).filter(Boolean)
  if (!lines.length) return {}
  const originOf = (input: string) => {
    const url = new URL(startAddress(input))
    if (url.hostname === 'localhost') url.hostname = '127.0.0.1'
    return url.origin
  }
  const primary = originOf(entry)
  const origins = new Set<string>()
  for (const line of lines) {
    if (!/^https?:\/\/[^\s\\/?#@*%]+\/?$/i.test(line) || line.length > 500) {
      throw new Error('每行请填写一个 HTTP 或 HTTPS 服务来源，不含路径、通配符、参数或登录信息。')
    }
    const origin = originOf(line)
    if (origin === primary) throw new Error('被测系统入口已在授权范围内，请移除相同来源。')
    if (origins.has(origin)) throw new Error('额外服务来源不能重复。')
    origins.add(origin)
  }
  if (origins.size > maxBrowserOrigins) throw new Error('最多授权 ' + maxBrowserOrigins + ' 个额外服务来源。')
  return { browser_origins: [...origins] }
}

export type Target = Pick<Start, 'title' | 'environment' | 'build' | 'origin' | 'auto_bug' | 'auto_regress' | 'parallel_review'>
  & { build_path: string; build_field: string }

export const blankTarget: Target = { title: '', environment: '', origin: '', build: '', build_path: '',
  build_field: 'build', auto_regress: false, auto_bug: false, parallel_review: false }

export function buildOptions(data: Target) {
  const build_path = data.build_path.trim(), build_field = data.build_field.trim()
  if (build_path) {
    checkPath(build_path)
    checkSecrets(build_field + '=')
    if (!build_field) throw new Error('请指定返回构建版本的 JSON 字段。')
  }
  if (data.auto_regress && !build_path) throw new Error('自动回归需要填写构建检查路径。')
  return { build_path, build_field }
}
