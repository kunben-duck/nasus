import { startAddress } from './cycleConfig.ts'
import type { Cycle, LoginDiagnostic } from './cycles'

export type LoginWindow = {
  state: 'none' | 'opening' | 'pending' | 'ready' | 'expired' | 'failed'
  login_id: string; message: string
  stage?: string; code?: string; suggestion?: string; diagnostic?: LoginDiagnostic
}

const names: Record<LoginWindow['state'], string> = {
  none: '尚未登录', opening: '正在打开窗口…', pending: '等待手动登录', ready: '已确认登录',
  expired: '登录已失效', failed: '窗口启动失败',
}

export function checkingSso(info: LoginWindow) {
  return info.state === 'ready' && info.diagnostic?.code === 'sso_checking'
}

export function loginStatus(info: LoginWindow) {
  if (checkingSso(info)) return '正在等待单点登录返回…'
  if (info.state === 'pending' && info.diagnostic) return '原窗口已保留，等待登录确认'
  if (info.state === 'expired' && info.diagnostic?.code === 'window_closed') return '专用窗口已关闭'
  if (info.state === 'ready' && info.diagnostic?.code === 'sso_recovered') return '单点登录已恢复'
  return info.state === 'failed' && info.stage === 'navigation' ? '业务入口访问失败' : names[info.state]
}

const phases: Record<string, string> = {
  open: '打开页面', prepare: '准备会话', action: '业务操作', idle: '窗口检查',
  http: '接口请求', confirm: '确认登录',
}

// Display the local diagnostic only. Never derive a label from a page URL or a login window ID.
export function loginLocation({ phase, status, step, case_number, code }: LoginDiagnostic) {
  return [
    typeof case_number === 'string' && /^(TC-[a-z0-9_-]{1,64}|第 [1-9][0-9]* 条)$/i.test(case_number) && case_number,
    Object.hasOwn(phases, phase) && phases[phase],
    step && Number.isSafeInteger(step) && step > 0 && '第 ' + step + ' 步',
    status && Number.isInteger(status) && status >= 100 && status < 600 && 'HTTP ' + status,
    typeof code === 'string' && /^[a-z][a-z0-9_]{0,47}$/.test(code) && '诊断代码 ' + code,
  ].filter(Boolean).join(' · ')
}

// Keep the same diagnostic after reauthorization without rendering raw event JSON.
export function loginEvent(detail: string) {
  try {
    const diagnostic = JSON.parse(detail)?.login_diagnostic
    return diagnostic ? loginLocation(diagnostic) : ''
  } catch { return '' }
}

// A window number only identifies a dedicated, running window in the local launcher.
// Never include it in a project template, link, report or chat reference.
export type LoginChoice = 'off' | 'required' | { projectId: string; url: string; id: string }

export function loginEntry(value: string) {
  const url = startAddress(value)
  const address = new URL(url)
  const query = new URLSearchParams(address.hash.split('?')[1])
  for (const name of [...address.searchParams.keys(), ...query.keys()]) {
    if (/^(code|state|ticket|samlresponse|samlrequest|relaystate|id_token|access_token|session_state|sid|authcode|assertion)$/i.test(name)) {
      throw new Error('请填写被测业务系统的入口地址，勿粘贴登录回调地址。')
    }
  }
  return url
}

export function loginReady(choice: LoginChoice, projectId: string, url: string) {
  return choice === 'off' || (choice !== 'required' && choice.projectId === projectId &&
    choice.url === url.trim() && !!choice.id)
}

export function loginBinding(choice: LoginChoice, projectId: string, url: string) {
  if (choice === 'off') return {}
  if (choice === 'required' || !loginReady(choice, projectId, loginEntry(url))) {
    throw new Error('请在当前项目的专用窗口完成统一认证并确认登录。')
  }
  return { login_id: choice.id }
}

type Checkpoint = Pick<Cycle, 'allow_writes' | 'login_resume' | 'login_diagnostic'>

export function repeatsWrites(cycle: Checkpoint) {
  // Historical interruptions have no write marker. Keep their explicit consent requirement.
  return cycle.allow_writes && cycle.login_resume === 'queued' && cycle.login_diagnostic?.write_uncertain !== false
}

export function resumeLogin(cycle: Checkpoint, info: LoginWindow, checked: boolean) {
  if (info.state !== 'ready' || checkingSso(info) || !info.login_id) return
  const writes = repeatsWrites(cycle)
  if (writes && !checked) return
  return { action: 'reauth' as const, login_id: info.login_id, ...(writes && { confirm_repeat: true }) }
}
