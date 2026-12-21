import { useCallback, useEffect, useRef, useState } from 'react'
import { api, errorText } from './api'
import { cyclePath, type Action, type Cycle } from './cycles'
import { loginEntry, repeatsWrites, type LoginChoice, type LoginWindow } from './cycleLogin'

type Selection = {
  projectId: string; url: string; onChange?: (value: LoginChoice) => void
}
type Request = 'status' | 'open' | 'confirm' | 'forget'
const names: Record<LoginWindow['state'], string> = {
  none: '尚未登录', opening: '正在打开窗口…', pending: '等待手动登录', ready: '已确认登录', expired: '登录已失效',
}

export function LoginOption({ value, onChange, projectId, url }: Selection & {
  value: LoginChoice; onChange: (value: LoginChoice) => void
}) {
  let entry = '', error = ''
  if (value !== 'off') {
    try { entry = loginEntry(url) }
    catch (e) { error = errorText(e) }
  }
  return <>
    <label className="csCheck"><input type="checkbox" checked={value !== 'off'}
      onChange={e => onChange(e.target.checked ? 'required' : 'off')} />
      使用统一认证登录</label>
    {value !== 'off' && (error ? <p className="cyWarn">{url.trim() ? error : '请先填写被测系统的业务入口。'}</p>
      : <LoginPanel key={projectId + '/' + url} projectId={projectId} url={entry} onChange={onChange} />)}
  </>
}

function LoginPanel({ projectId, url, onChange }: Selection) {
  const [info, update] = useState<LoginWindow>()
  const [busy, setBusy] = useState(false)
  const [error, warn] = useState('')
  const [connection, failed] = useState('')
  const [clearing, clear] = useState('')
  const path = cyclePath(projectId) + '/login'
  const requests = useRef({ seq: 0, posting: false })
  const choice = useRef('')

  const select = useCallback((id: string) => {
    if (choice.current === id) return
    choice.current = id
    onChange?.(id ? { projectId, url, id } : 'required')
  }, [projectId, url, onChange])

  const receive = useCallback((value: LoginWindow) => {
    update(value)
    failed('')
    select(value.state === 'ready' ? value.login_id : '')
  }, [select])

  // Poll only this local window. Never re-open, confirm or re-submit on a timer.
  useEffect(() => {
    let disposed = false
    const control = requests.current
    let timer: number
    async function poll() {
      if (!control.posting && !document.hidden) {
        const ticket = ++control.seq
        try {
          const value = await api<LoginWindow>(path, { action: 'status', url })
          if (ticket === control.seq) receive(value)
        } catch (e) {
          if (ticket === control.seq) {
            select('')
            failed(errorText(e))
          }
        }
      }
      if (!disposed) timer = window.setTimeout(poll, 2000)
    }
    timer = window.setTimeout(poll, 250)
    return () => { disposed = true; control.seq++; window.clearTimeout(timer) }
  }, [path, receive, select, url])

  async function command(action: Exclude<Request, 'status'>) {
    const control = requests.current
    if (control.posting || !info) return
    const ticket = ++control.seq
    control.posting = true
    setBusy(true)
    clear('')
    warn('')
    select('')
    try {
      const value = await api<LoginWindow>(path, { action, url, ...(action !== 'open' && { login_id: info.login_id }) })
      if (ticket === control.seq) receive(value)
    } catch (e) {
      if (ticket === control.seq) warn(errorText(e))
    } finally {
      control.posting = false
      if (ticket === control.seq) setBusy(false)
    }
  }

  const state = info?.state
  const confirming = clearing && clearing === info?.login_id
  return <fieldset className="cyLogin" aria-label="统一认证" disabled={busy}>
    <div className="cyLine">
      <i aria-hidden="true">lock</i>
      <strong role="status" data-state={state}>{connection ? '正在重新连接…' : !state ? '正在查看登录状态…' : names[state]}</strong>
      <small>{new URL(url).origin}</small>
    </div>
    {onChange && (state === 'ready'
      ? <p>后续测试和回归将复用本项目在该系统的登录。请保留专用窗口，退出 nasus 或关闭窗口后需重新登录。</p>
      : <p>在专用窗口手动完成统一认证，回到业务页面后在此确认。登录过程不录制，请勿关闭专用窗口。</p>)}
    {info?.message && (!onChange || state === 'expired') && <p className="cyHint">{info.message}</p>}
    {(connection || error) && <p role="alert" className="cyWarn">{connection || error}</p>}
    {confirming && <p className="cyWarn">将关闭专用窗口，使用此登录的其他测试也需要重新认证。</p>}
    <div className="cyLine">
      {confirming ? <>
        <button type="button" onClick={() => void command('forget')}>确认清除</button>
        <button type="button" onClick={() => clear('')}>取消</button>
      </> : <>
        {onChange && (state === 'none' || state === 'expired') &&
          <button type="button" disabled={!!connection} onClick={() => void command('open')}>
            {state === 'expired' ? '重新登录' : '打开登录窗口'}</button>}
        {onChange && state === 'pending' && <button type="button" disabled={!!connection}
          onClick={() => void command('confirm')}>我已登录，确认使用</button>}
        {info?.login_id && <button type="button" className="cyLink" disabled={!!connection}
          onClick={() => clear(info.login_id)}>清除登录</button>}
      </>}
    </div>
  </fieldset>
}

export function CycleLogin({ cycle, send, disabled }: {
  cycle: Cycle; disabled: boolean; send: (body: Omit<Action, 'revision'>) => Promise<boolean>
}) {
  const [id, bind] = useState('')
  const [repeat, consent] = useState(false)
  const [manage, expand] = useState(false)
  const onChange = useCallback((value: LoginChoice) => {
    bind(typeof value === 'object' ? value.id : '')
    consent(false)
  }, [])
  const projectId = cycle.project_id
  const url = cycle.origin + (cycle.entry_path || '/')
  const writes = repeatsWrites(cycle)
  if (cycle.status !== 'waiting_login') return <details className="cyLoginInfo" open={manage}
    onToggle={e => expand(e.currentTarget.open)}>
    <summary>统一认证 · 管理本项目在该系统的登录</summary>
    {manage && <LoginPanel projectId={projectId} url={url} />}
  </details>

  return <fieldset id="cycle-reauth" className="cyConfirm cyReauth" disabled={disabled}>
    <legend>等待登录</legend>
    <p>{cycle.login_message || '请登录被测系统并重新授权。'}</p>
    {cycle.login_resume === 'waiting_fix' && <p>重新授权后将恢复构建检查，检测到新构建时自动回归。</p>}
    <LoginPanel projectId={projectId} url={url} onChange={onChange} />
    {writes && <label className="cyCheck"><input type="checkbox" checked={repeat} disabled={!id}
      onChange={e => consent(e.target.checked)} />
      我已核对写入结果，允许重新执行中断的用例，可能重复写入或删除数据。</label>}
    <button className="primary" type="button" disabled={!id || (writes && !repeat)}
      onClick={() => void send({ action: 'reauth', login_id: id, ...(writes && { confirm_repeat: true }) })}>
      重新授权并继续</button>
  </fieldset>
}
