import { useState } from 'react'
import { browserAuthorization, maxBrowserOrigins } from './cycleConfig'
import type { Action, Cycle, NetworkEvent, Result } from './cycles'

type FieldProps = { entry: string; value: string; change: (text: string) => void; writes: boolean }

function parse(entry: string, value: string) {
  try {
    return { origins: browserAuthorization(entry, value).browser_origins ?? [], error: '' }
  } catch (error) {
    return { origins: [], error: error instanceof Error ? error.message : '请核对服务来源。' }
  }
}

function OriginInput({ value, change, error }: Pick<FieldProps, 'value' | 'change'> & { error: string }) {
  return <>
    <label>额外服务来源 · 每行一个
      <textarea rows={2} value={value} spellCheck={false} autoComplete="off" aria-invalid={!!error}
        placeholder="https://api.example.com" onChange={event => change(event.target.value)} />
    </label>
    <small>最多 {maxBrowserOrigins} 个，仅填写协议、主机名和可选端口。请勿粘贴路径、参数或凭据。</small>
    {error && <p className="cyWarn" role="alert">{error}</p>}
  </>
}

function GrantNotice({ writes }: { writes: boolean }) {
  return <p className={writes ? 'cyWarn' : 'cyHint'}>仅授权你信任的测试服务。页面可加载这些来源的脚本，也可向它们发送数据，
    {writes ? '包括写入和删除请求' : '仅限只读请求'}。主页面仍限原站。额外来源的请求不携带原站 Cookie 或授权头，接口需支持跨源访问，依赖原站登录的服务可使用同源网关。</p>
}

export function OriginField({ entry, value, change, writes }: FieldProps) {
  const { origins, error } = parse(entry, value)
  return <details>
    <summary>额外服务来源{origins.length ? ' · ' + origins.length + ' 个待授权' : '（可选）'}</summary>
    <p className="cyHint">前端与接口分开部署时，可在此指定浏览器需要访问的服务。留空时遇到受限请求再核对。</p>
    <OriginInput value={value} change={change} error={error} />
    <GrantNotice writes={writes} />
  </details>
}

export function OriginPreview({ entry, value, writes }: Omit<FieldProps, 'change'>) {
  const { origins, error } = parse(entry, value)
  return error ? <p className="cyWarn">{error}</p> : <OriginSummary origins={origins} writes={writes} />
}

export function OriginSummary({ origins, writes, batch }: { origins?: string[]; writes: boolean; batch?: boolean }) {
  if (!origins?.length) return null
  return <p className={writes ? 'cyWarn' : 'cyHint'}>{batch && '批次初始授权的'}额外服务来源 · {writes ? '允许写入和删除' : '只读'} · {origins.join('、')}</p>
}

const phases = { open: '打开页面', prepare: '准备会话', action: '业务操作' }
const resources: Record<string, string> = {
  image: '图片', font: '字体', script: '脚本', stylesheet: '样式表', document: '文档',
  xhr: '接口 · XHR', fetch: '接口 · Fetch', eventsource: '事件流', media: '媒体',
  manifest: '应用清单', texttrack: '字幕', other: '其他资源',
}

function description(row: NetworkEvent) {
  return '第 ' + row.step + ' 步 · ' + phases[row.phase] + ' · ' + row.method + ' · ' +
    (resources[row.resource_type] ?? row.resource_type)
}

export function NetworkEvidence({ rows }: { rows: NetworkEvent[] }) {
  return rows.map((row, i) => <p key={i} className={row.severity === 'blocked' ? 'cyWarn' : 'cyHint'}>
    {row.severity === 'blocked' ? '请求受阻' : '已跳过非关键资源'} · {description(row)} · {row.origin || '来源已隐藏'}
    {row.severity === 'blocked' && !row.grantable && ' · 不可追加授权'}
  </p>)
}

type Props = { cycle: Cycle; disabled: boolean; send: (body: Omit<Action, 'revision'>) => Promise<boolean> }

function OriginGrant({ cycle, disabled, send, results }: Props & { results: Result[] }) {
  const candidates = cycle.pending_origins ?? []
  const exploring = !!cycle.runs.at(-1)?.exploration_network?.length
  const [selected, choose] = useState<string[]>([])
  const [typed, edit] = useState('')
  const [repeat, confirm] = useState(false)
  const { origins, error } = candidates.length ? { origins: selected, error: '' } : parse(cycle.origin, typed)
  const existing = cycle.browser_origins ?? []
  const duplicate = origins.some(origin => existing.includes(origin))
  const over = existing.length + origins.length > maxBrowserOrigins
  const unlocked = results.filter(row => {
    const blocks = row.network?.filter(event => event.severity === 'blocked')
    return row.status === 'unverified' && blocks?.some(event => origins.includes(event.origin)) &&
      blocks.every(event => event.grantable && (existing.includes(event.origin) || origins.includes(event.origin)))
  })
  const canResume = exploring ? origins.length === candidates.length : !candidates.length || unlocked.length > 0
  const ready = !error && origins.length > 0 && !duplicate && !over && canResume && (!cycle.origin_confirm_repeat || repeat)
  return <fieldset className="cyConfirm cyOrigins" disabled={disabled}>
    <legend>补充浏览器访问授权</legend>
    <p>{cycle.origin} · 仅本周期及其回归。{exploring ? '核对全部必要来源后继续只读探索。' : '沿用当前用例设计和其他已完成用例的结果。'}</p>
    {candidates.length ? <>
      {!exploring && <p>请核实并选择受信任的服务。仅重跑所需来源已获授权的受阻用例，以及因它们受阻而跳过的后续用例。</p>}
      {candidates.map(origin => <label key={origin} className="cyCheck">
        <input type="checkbox" checked={selected.includes(origin)} onChange={event => {
          choose(event.target.checked ? [...selected, origin] : selected.filter(item => item !== origin))
          confirm(false)
        }} />
        <code>{origin}</code>
      </label>)}
      {!exploring && !!origins.length && <p role="status">{unlocked.length ? '可恢复 ' + unlocked.length + ' 条直接受阻用例。'
        : '尚未选齐任一受阻用例所需的服务。'}</p>}
    </> : <>
      <p>旧版记录未保存被拦截的来源。可填写已核实的服务，也可按原授权重试以获取请求诊断。</p>
      <OriginInput value={typed} change={value => { edit(value); confirm(false) }} error={error} />
    </>}
    {duplicate && <p role="alert" className="cyWarn">请移除已经授权的服务。</p>}
    {over && <p role="alert" className="cyWarn">额外服务总数不能超过 {maxBrowserOrigins} 个。</p>}
    <GrantNotice writes={cycle.allow_writes} />
    {cycle.origin_confirm_repeat && <label className="cyCheck">
      <input type="checkbox" checked={repeat} onChange={event => confirm(event.target.checked)} />
      我已核对上次执行结果，允许重跑受阻场景，可能重复写入、删除数据或产生费用。
    </label>}
    <button className="primary" disabled={!ready} type="button" onClick={() => {
      if (ready) void send({ action: 'authorize_origins', browser_origins: origins,
        ...(cycle.origin_confirm_repeat && { confirm_repeat: true }) })
    }}>授权{candidates.length ? '所选' : '上述'}来源并继续测试</button>
  </fieldset>
}

export function BrowserOrigins({ cycle, ...controls }: Props) {
  const run = cycle.runs.at(-1)
  const results = run?.results ?? []
  const numbers = new Map(cycle.cases.map(item => [item.case_id, item.number]))
  const blocked = new Map<string, string[]>()
  const warnings = new Set<string>()
  for (const result of results) {
    for (const event of result.network ?? []) {
      const key = (event.origin || '来源已隐藏') + ' · ' + description(event)
      if (event.severity === 'warning') warnings.add(key)
      else {
        const label = key + (event.grantable ? '' : ' · 不可追加授权')
        const affected = blocked.get(label) ?? []
        affected.push(numbers.get(result.case_id) ?? result.case_id)
        blocked.set(label, affected)
      }
    }
  }
  return <>
    <OriginSummary origins={cycle.browser_origins} writes={cycle.allow_writes} />
    {!!run?.exploration_network?.length && <div className="cyNetwork" role="status">
      <strong>只读探索受阻</strong>
      <NetworkEvidence rows={run.exploration_network} />
    </div>}
    {!!blocked.size && <div className="cyNetwork" role="status">
      <strong>本轮浏览器请求受阻</strong>
      {Array.from(blocked, ([label, cases]) => <p key={label}>{label} · {cases.join('、')}</p>)}
    </div>}
    {!!warnings.size && <details className="cyLoginInfo">
      <summary>已跳过非关键资源 · {warnings.size} 项，可能影响页面显示</summary>
      {Array.from(warnings, label => <p key={label}>{label}</p>)}
    </details>}
    {cycle.can_authorize_origins === true && cycle.status === 'blocked' && !cycle.stale_reason && !cycle.signature && run &&
      <OriginGrant key={JSON.stringify([cycle.id, cycle.revision, run.id, cycle.pending_origins])}
        cycle={cycle} results={results} {...controls} />}
  </>
}
