type Candidate = {
  name: string; path: string; source: 'system' | 'playwright' | 'environment' | 'manual'; available: boolean
}

export type BrowserSettings = {
  mode: 'auto' | 'manual'; path: string; override: string; revision: number
  driver_version: string; candidates: Candidate[]
}

export type BrowserCheck = {
  ok: boolean; browser: string; saved: boolean
  rows: { stage: string; ok: boolean; message: string; suggestion: string }[]
}

const stages = new Map([
  ['driver', 'Playwright 驱动'], ['path', '浏览器路径'], ['launch', '浏览器启动'],
  ['context', '创建隔离环境'], ['page', '创建页面'], ['navigation', '打开业务入口'], ['check', '环境自检'],
])

export function browserStage(stage?: string) {
  return stages.get(stage ?? '') ?? '浏览器检查'
}

export function browserChoices(info: BrowserSettings) {
  // A configured browser can also match a system installation. Show each path once.
  const paths = new Map<string, Candidate>()
  for (const candidate of info.candidates) {
    if (candidate.available && candidate.path && !paths.has(candidate.path)) paths.set(candidate.path, candidate)
  }
  return [...paths.values()]
}

export function initialBrowser(info: BrowserSettings) {
  if (info.mode === 'auto') return ''
  return browserChoices(info).some(c => c.path === info.path) ? info.path : 'custom'
}

export function browserRequest(info: BrowserSettings, selection: string, custom: string) {
  // Empty is the explicit auto mode. An unfinished manual entry must never reset the saved selection.
  const path = selection === 'custom' ? custom.trim().replace(/^"(.*)"$/, '$1').trim() : selection
  if (selection === 'custom' && !path) return
  return { path, revision: info.revision }
}
