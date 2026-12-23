import { useRef, useState, type Ref } from 'react'
import { api, errorText } from './api'
import {
  browserChoices, browserRequest, browserStage, initialBrowser,
  type BrowserCheck, type BrowserSettings,
} from './browserOptions'
import './browser-environment.css'

type Operation = 'read' | 'choose' | 'check' | 'save'
const messages: Record<Operation, string> = {
  read: '正在识别本机浏览器…', choose: '请在本机选择浏览器…',
  check: '正在测试专用窗口…', save: '正在自检，通过后将保存设置…',
}

function CheckResult({ result }: { result: BrowserCheck }) {
  return <section className="beResult" data-ok={result.ok} aria-label="浏览器自检结果">
    <strong role="status">{result.ok ? '自检通过' : '自检未通过'}
      {result.browser && ' · ' + result.browser}{result.saved && ' · 已保存'}
    </strong>
    <ol>{result.rows.map((row, index) =>
      <li key={index} data-ok={row.ok}>
        <i aria-hidden="true">{row.ok ? 'check_circle' : 'error'}</i>
        <div><strong>{browserStage(row.stage)}{!row.ok && '未通过'}</strong> · {row.message}
          {row.suggestion && <p>{row.suggestion}</p>}</div>
      </li>)}</ol>
  </section>
}

export function BrowserEnvironment({ panel }: { panel?: Ref<HTMLDetailsElement> }) {
  const [info, update] = useState<BrowserSettings>()
  const [selection, select] = useState('')
  const [custom, enter] = useState('')
  const [result, show] = useState<BrowserCheck>()
  const [busy, setBusy] = useState<Operation>()
  const [error, warn] = useState('')
  const pending = useRef(false)
  const request = info && browserRequest(info, selection, custom)
  const changed = !!request && request.path !== info?.path
  const choices = info ? browserChoices(info) : []
  const invalid = info?.candidates.find(c => !c.available && c.path === (info.path || info.override))

  function change(value: string, path?: string) {
    select(value)
    if (path !== undefined) enter(path)
    show(undefined)
    warn('')
  }

  async function run(action: Operation) {
    if (pending.current) return
    pending.current = true
    setBusy(action)
    warn('')
    let saved = false
    try {
      if (action === 'choose') {
        const { path } = await api<{ path: string }>('browser/choose', {})
        if (path) change('custom', path)
        return
      }
      show(undefined)
      if (action !== 'read') {
        if (!request) return
        const report = await api<BrowserCheck>('browser/check', { ...request, save: action === 'save' })
        show(report)
        if (!report.saved) return
        saved = true
      }
      const settings = await api<BrowserSettings>('browser/environment')
      update(settings)
      select(initialBrowser(settings))
      enter(settings.path)
    } catch (e) {
      if (saved) update(undefined)
      warn(errorText(e))
    } finally {
      pending.current = false
      setBusy(undefined)
    }
  }

  return <details className="browserEnvironment" ref={panel}
    onToggle={event => { if (event.currentTarget.open && !info) void run('read') }}>
    <summary>浏览器环境自检{info && <small> · {info.path ? '已指定浏览器' : info.override ? '环境变量' : '自动识别'}</small>}</summary>
    <fieldset disabled={!!busy} aria-label="本机测试浏览器">
      {info && <>
        <div className="cyLine beHeader">
          <span>Playwright {info.driver_version || '未检测到'} · 识别到 {choices.length} 个浏览器</span>
          <button type="button" className="cyLink" onClick={() => void run('read')}>重新识别</button>
        </div>
        {info.path && <p className="cyHint">当前指定路径 · {info.path}</p>}
        {invalid && <p className="cyWarn">{info.path ? '已保存的浏览器路径' : '环境变量指定的浏览器路径'}不可用，请重新选择并保存。</p>}
        <div className="cyLine beChoice">
          <label>浏览器选择<select aria-label="浏览器选择" value={selection}
            onChange={event => change(event.target.value)}>
            <option value="">{info.override ? '默认 · 使用环境变量' : '自动识别'}</option>
            {choices.map(c => <option value={c.path} key={c.path}>{c.name} · {c.path}</option>)}
            <option value="custom">手动输入路径</option>
          </select></label>
          <button type="button" onClick={() => void run('choose')}>浏览…</button>
        </div>
        {selection === 'custom' && <label>浏览器路径<input value={custom} autoComplete="off" spellCheck={false}
          aria-label="浏览器路径" maxLength={4096} placeholder="浏览器可执行文件的绝对路径"
          onChange={event => change('custom', event.target.value)} /></label>}
        {!!selection && selection !== 'custom' && selection !== info.path && <p className="cyHint">{selection}</p>}
        {!selection && info.override && <p className="cyHint">NASUS_PERSONAL_CHROMIUM 已指定 {info.override}，默认只尝试该路径。</p>}
        {!selection && !info.override && !choices.length && <p className="cyWarn">未找到浏览器。请手动选择或运行自检查看建议。</p>}
        <p className="cyHint">仅选择可信的 Chrome、Edge 或 Chromium。自检会短暂打开空白窗口，不访问被测系统。设置适用于本机工作区后续新开的窗口。</p>
        <div className="cyLine beActions">
          <button type="button" disabled={!request} onClick={() => void run('check')}>开始自检</button>
          {changed && <button type="button" className="primary" onClick={() => void run('save')}>自检并保存</button>}
          {selection && <button type="button" className="cyLink" onClick={() => change('')}>
            {info.override ? '恢复环境变量' : '恢复自动识别'}</button>}
        </div>
        {changed && !busy && <p className="cyHint">此选择尚未保存。请点击“自检并保存”应用设置。</p>}
      </>}
      {busy && <p role="status">{messages[busy]}</p>}
      {result && <CheckResult result={result} />}
      {error && <p role="alert" className="cyWarn">{error}</p>}
      {!info && !busy && error && <button type="button" className="cyLink" onClick={() => void run('read')}>重新识别</button>}
    </fieldset>
  </details>
}
