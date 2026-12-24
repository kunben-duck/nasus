import type { Cycle, NetworkEvent } from './cycles'

export function PageNetworkNotice() {
  return <p className="cyHint">Agent 仅在授权站点操作。页面发起的请求由浏览器按原生规则处理。即使 Agent 只读，页面也可能自动提交数据，请使用可信的测试环境。</p>
}

// Keep pre-P24 evidence readable without offering to expand obsolete network grants.
export function LegacyOrigins({ origins }: { origins?: string[] }) {
  if (!origins?.length) return null
  return <p className="cyHint">旧版额外服务授权记录 · {origins.join('、')}（仅供查阅）</p>
}

const phases = { open: '打开页面', prepare: '准备会话', action: '业务操作' }
const resources: Record<string, string> = {
  image: '图片', font: '字体', script: '脚本', stylesheet: '样式表', document: '文档',
  xhr: '接口 · XHR', fetch: '接口 · Fetch', eventsource: '事件流', media: '媒体',
  manifest: '应用清单', texttrack: '字幕', other: '其他资源',
}

function description(row: NetworkEvent) {
  return (row.origin || '来源已隐藏') + ' · 第 ' + row.step + ' 步 · ' + phases[row.phase] + ' · ' + row.method + ' · ' +
    (resources[row.resource_type] ?? row.resource_type)
}

export function NetworkEvidence({ rows }: { rows: NetworkEvent[] }) {
  return rows.map((row, i) => <p key={i} className="cyHint">
    旧版记录 · {row.severity === 'blocked' ? '请求受阻' : '已跳过非关键资源'} · {description(row)}
  </p>)
}

export function BrowserOrigins({ cycle }: { cycle: Cycle }) {
  const run = cycle.runs.at(-1)
  const exploring = !!run?.exploration_network?.length
  const numbers = new Map(cycle.cases.map(item => [item.case_id, item.number]))
  const blocked = new Map<string, string[]>()
  const warnings = new Set<string>()
  for (const result of run?.results ?? []) {
    const number = numbers.get(result.case_id) ?? result.case_id
    const last = result.steps?.at(-1)
    if (!result.network && result.status === 'unverified' && last?.method === 'UI' &&
        last.actual === '页面请求超出授权的测试环境，已阻止访问。') {
      const label = '旧版未记录请求来源'
      blocked.set(label, [...(blocked.get(label) ?? []), number])
    }
    for (const event of result.network ?? []) {
      const key = description(event)
      if (event.severity === 'warning') warnings.add(key)
      else {
        const affected = blocked.get(key) ?? []
        affected.push(number)
        blocked.set(key, affected)
      }
    }
  }
  const available = cycle.status === 'blocked' || (cycle.status === 'waiting_fix' && !!run?.report?.unverified)
  const retry = available && !cycle.stale_reason && !cycle.signature && (exploring || !!blocked.size)
  return <>
    <LegacyOrigins origins={cycle.browser_origins} />
    {retry && <div className="cyNetwork" role="status">
      <strong>旧版浏览器请求曾受阻</strong>
      <p>页面请求现由浏览器处理，无需补充服务授权。{exploring
        ? '可在本周期继续测试准备。'
        : '可在本周期选择“重试当前构建”，重新执行全部已纳入用例。'}</p>
      {!exploring && cycle.allow_writes && <p>重试可能重复写入或删除数据，请先核对上次执行结果。</p>}
    </div>}
    {(exploring || !!blocked.size || !!warnings.size) && <details className="cyLoginInfo">
      <summary>查看旧版浏览器请求记录</summary>
      {run?.exploration_network && <NetworkEvidence rows={run.exploration_network} />}
      {Array.from(blocked, ([label, cases]) => <p key={label}>请求受阻 · {label} · {cases.join('、')}</p>)}
      {Array.from(warnings, label => <p key={label}>已跳过非关键资源 · {label}</p>)}
    </details>}
  </>
}
