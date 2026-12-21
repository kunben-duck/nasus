import { startAddress } from './cycleConfig.ts'
import type { Cycle } from './cycles'

export type LoginWindow = {
  state: 'none' | 'opening' | 'pending' | 'ready' | 'expired'
  login_id: string; message: string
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

export function repeatsWrites(cycle: Pick<Cycle, 'allow_writes' | 'login_resume'>) {
  return cycle.allow_writes && cycle.login_resume === 'queued'
}
