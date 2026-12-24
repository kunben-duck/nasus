import { useCallback, useEffect, useRef, useState } from 'react'
import { api, errorText } from './api'
import { cyclePath, type Action, type Cycle } from './cycles'
import {
  checkingSso, loginEntry, loginLocation, loginStatus, repeatsWrites, resumeLogin, type LoginChoice, type LoginWindow,
} from './cycleLogin'
import { BrowserEnvironment } from './BrowserEnvironment'
import { PageNetworkNotice } from './BrowserOrigins'
import { browserStage } from './browserOptions'

type Resume = { cycle: Cycle; send: (body: Omit<Action, 'revision'>) => Promise<boolean> }
type Selection = {
  projectId: string; url: string; onChange?: (value: LoginChoice) => void; resume?: Resume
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
    {error && <p className="cyWarn">{url.trim() ? error : '请先填写被测系统的业务入口。'}</p>}
    <LoginArea projectId={projectId} url={entry} onChange={onChange} />
  </>
}

function LoginArea(props: Selection) {
  const panel = useRef<HTMLDetailsElement>(null)
  function inspect() {
    if (!panel.current) return
    panel.current.open = true
    panel.current.querySelector('summary')?.focus()
    panel.current.scrollIntoView({ block: 'nearest' })
  }

  return <>
    {props.url && <LoginPanel key={props.projectId + '/' + props.url} {...props} inspect={inspect} />}
    <BrowserEnvironment panel={panel} />
  </>
}

function LoginPanel({ projectId, url, onChange, inspect, resume }: Selection & { inspect: () => void }) {
  const [info, update] = useState<LoginWindow>()
  const [busy, setBusy] = useState(false)
  const [error, warn] = useState('')
  const [connection, failed] = useState('')
  const [clearing, clear] = useState('')
  const [approved, approve] = useState('')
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
    select(value.state === 'ready' && !checkingSso(value) ? value.login_id : '')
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

  const state = info?.state
  const checking = info && checkingSso(info)
  const canResume = resume && !checking && info?.login_id && (state === 'pending' || state === 'ready')
  const repeat = resume && repeatsWrites(resume.cycle)
  const binding = info?.login_id ? state + '/' + info.login_id : ''
  const checked = !!binding && approved === binding
  const confirming = clearing && clearing === info?.login_id

  async function command(action: 'open' | 'confirm' | 'forget' | 'resume') {
    const control = requests.current
    if (control.posting || !info || connection) return
    if (action === 'resume' && (!canResume || (repeat && !checked))) return
    const ticket = ++control.seq
    control.posting = true
    setBusy(true)
    clear('')
    warn('')
    select('')
    try {
      // Only an explicit resume click may authorize the cycle. Confirmation can
      // rotate the binding, so always use the returned window ID for this click.
      const request = action === 'resume' ? (info.state === 'pending' ? 'confirm' : null) : action
      const value = request ? await api<LoginWindow>(path, {
        action: request, url, ...(request !== 'open' && { login_id: info.login_id }),
      }) : info
      if (ticket !== control.seq) return
      receive(value)
      if (action === 'resume' && resume) {
        const body = resumeLogin(resume.cycle, value, checked)
        if (body) await resume.send(body)
      }
    } catch (e) {
      if (ticket === control.seq) warn(errorText(e))
    } finally {
      control.posting = false
      if (ticket === control.seq) setBusy(false)
    }
  }

  const diagnostic = info?.diagnostic
  const sameReason = diagnostic && diagnostic.code === resume?.cycle.login_diagnostic?.code
  return <fieldset className="cyLogin" aria-label="统一认证" disabled={busy}>
    <div className="cyLine">
      <i aria-hidden="true">lock</i>
      <strong role="status" data-state={checking ? 'checking' : state}>{connection ? '正在重新连接…' : info ? loginStatus(info) : '正在查看登录状态…'}</strong>
      <small>{new URL(url).origin}</small>
    </div>
    {info?.state === 'failed' && <div className="cyFailure" role="alert">
      <p><strong>{browserStage(info.stage)}</strong> · {info.message}</p>
      {info.suggestion && <p>{info.suggestion}</p>}
    </div>}
    {diagnostic && !sameReason && <p className="cyHint">{diagnostic.message} {loginLocation(diagnostic)}</p>}
    {onChange && state === 'ready' && !checking &&
      <p>后续测试和回归将复用本项目在该系统的登录。请保留专用窗口，退出 nasus 或关闭窗口后需重新登录。</p>}
    {(onChange || resume) && (state === 'none' || state === 'pending') &&
      <p>{diagnostic ? '回到业务页面后在此确认。' : '请在专用窗口完成登录，回到业务页面后在此确认。'}登录过程不录制，请勿关闭窗口。</p>}
    {!diagnostic && info?.message && state !== 'failed' && ((!onChange && !resume) || state === 'expired') &&
      <p className="cyHint">{info.message}</p>}
    {(connection || error) && <p role="alert" className="cyWarn">{connection || error}</p>}
    {repeat && !confirming && <label className="cyCheck"><input type="checkbox" checked={checked}
      disabled={!canResume || !!connection} onChange={e => approve(e.target.checked ? binding : '')} />
      我已核对写入结果，允许重新执行中断的用例，可能重复写入或删除数据。</label>}
    {confirming && <p className="cyWarn">将关闭专用窗口，使用此登录的其他测试也需要重新认证。</p>}
    <div className="cyLine">
      {confirming ? <>
        <button type="button" onClick={() => void command('forget')}>确认清除</button>
        <button type="button" onClick={() => clear('')}>取消</button>
      </> : <>
        {(onChange || resume) && (state === 'none' || state === 'expired' || state === 'failed') &&
          <button type="button" disabled={!!connection} onClick={() => void command('open')}>
            {state === 'failed' ? '重新打开窗口' : state === 'expired' ? '重新登录' : '打开登录窗口'}</button>}
        {state === 'failed' && <button type="button" className="cyLink" onClick={inspect}>检查浏览器环境</button>}
        {onChange && state === 'pending' && <button type="button" disabled={!!connection}
          onClick={() => void command('confirm')}>我已登录，确认使用</button>}
        {canResume && <button type="button" className="primary" disabled={!!connection || (repeat && !checked)}
          onClick={() => void command('resume')}>
          {state === 'pending' ? '确认登录并继续原周期' : '授权此登录并继续原周期'}
        </button>}
        {info?.login_id && state !== 'failed' && <button type="button" className="cyLink" disabled={!!connection}
          onClick={() => clear(info.login_id)}>清除登录</button>}
      </>}
    </div>
  </fieldset>
}

export function CycleLogin({ cycle, send, disabled }: Resume & { disabled: boolean }) {
  const [manage, expand] = useState(false)
  const projectId = cycle.project_id
  const url = cycle.origin + (cycle.entry_path || '/')
  if (cycle.status !== 'waiting_login') return <details className="cyLoginInfo" open={manage}
    onToggle={e => expand(e.currentTarget.open)}>
    <summary>统一认证 · 管理本项目在该系统的登录</summary>
    {manage && <LoginArea projectId={projectId} url={url} />}
  </details>

  const diagnostic = cycle.login_diagnostic
  return <fieldset id="cycle-reauth" className="cyConfirm cyReauth" disabled={disabled}>
    <legend>等待登录</legend>
    <p>{cycle.login_message || diagnostic?.message || '请登录被测系统并重新授权。'}</p>
    {diagnostic && <p className="cyHint">{loginLocation(diagnostic)}</p>}
    {cycle.browser_authorized && <PageNetworkNotice />}
    {cycle.login_resume === 'waiting_fix' &&
      <p>重新授权后将恢复构建检查，检测到新构建时自动回归。</p>}
    <LoginArea key={cycle.id + '/' + cycle.revision} projectId={projectId} url={url} resume={{ cycle, send }} />
  </fieldset>
}
