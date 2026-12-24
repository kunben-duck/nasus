import { lazy, Suspense, useState } from 'react'
import { downloadReport } from './api'
import { batchLabels, priorities, sameBatch, type Batch, type BatchSummary, type RequirementRef } from './batchPlan'
import { cycleLabels, cyclePath } from './cycles'
import { position, stages } from './delegation'
import { useReading } from './useCycle'
import { LegacyOrigins } from './BrowserOrigins'
import './cycle-batches.css'

const MarkdownRenderer = lazy(() => import('../shared/ui/MarkdownRenderer'))

function Badge({ status }: Pick<BatchSummary, 'status'>) {
  return <span className="cyBadge" data-state={status === 'attention' ? 'unverified' : status}>{batchLabels[status]}</span>
}

export function BatchList({ projectId, open }: { projectId: string; open: (path: string) => void }) {
  const { value, error } = useReading<BatchSummary[]>(cyclePath(projectId) + '/batches')
  const [all, expand] = useState(false)
  return <>
    {error && <p className="cyWarn" role="alert">测试批次读取失败。{error}</p>}
    {!!value?.length && <section className="cyBatches" aria-label="测试批次">
      <div className="cyLine">
        <strong>测试批次 · {value.length}</strong>
        {value.length > 3 && <button className="cyLink cyPush" aria-expanded={all} onClick={() => expand(!all)}>
          {all ? '只看最近 3 批' : '查看全部批次'}
        </button>}
      </div>
      {(all ? value : value.slice(0, 3)).map(item => <button key={item.id} className="cyRow" onClick={() => open('batch/' + item.id)}>
        <div><strong>{item.title}</strong><small>{item.environment} · 已出报告 {item.reported} / {item.total}
          {item.blocked > 0 && ' · 待处理 ' + item.blocked} · 批内复用 {item.reused} 条</small></div>
        <Badge status={item.status} />
        <small>{new Date(item.updated_at).toLocaleString('zh-CN', { hour12: false })}</small>
        <i aria-hidden="true">chevron_right</i>
      </button>)}
    </section>}
  </>
}

type Props = { projectId: string; project: string; id: string; back?: () => void; expected?: RequirementRef[] }

export function BatchProgress({ projectId, project, id, back, expected }: Props) {
  const path = cyclePath(projectId) + '/batches/' + encodeURIComponent(id)
  const { value, error, refresh, refreshing } = useReading<Batch>(path, !back)
  const matches = value?.id === id && (!expected || sameBatch(value.items, expected))
  return <>
    <div className="cyLine">
      {back && <button className="cyLink" onClick={back}><i aria-hidden="true">arrow_back</i>返回周期列表</button>}
      <button type="button" className="cyLink cyPush" disabled={refreshing} onClick={refresh}>
        <i aria-hidden="true">refresh</i>刷新批次
      </button>
    </div>
    {error && <p className="cyWarn" role="alert">{error}</p>}
    {!value && !error && <p role="status" className="cyHint">正在读取批次进度…</p>}
    {value && !matches && <p role="alert" className="cyWarn">批次与本轮需求或版本不符，请核对批次详情。</p>}
    {value && matches && <BatchReport project={project} batch={value} path={path} />}
  </>
}

export function BatchReport({ project, batch, path }: { project: string; batch: Batch; path: string }) {
  const [saving, save] = useState(false)
  const [error, warn] = useState('')
  const [expanded, expand] = useState(false)
  const base = '#workspace/' + encodeURIComponent(project) + '/cycles/'
  const designs = new Map(batch.items.map((r, i) => [r.design_id, i + 1]))
  const cycles = new Map(batch.items.map((r, i) => [r.cycle_id, i + 1]))

  async function download() {
    save(true)
    warn('')
    try {
      await downloadReport(path + '/report', 'nasus-批量测试-' + batch.id.slice(0, 12) + '.md')
    } catch { warn('汇总报告下载失败，请刷新后重试。') }
    finally { save(false) }
  }

  return <section className="cyBatch" aria-label="批次进度">
    <div className="cyLine">
      <h2>{batch.title}</h2>
      <Badge status={batch.status} />
      <button type="button" className="cyPush cyLink" onClick={() => void download()} disabled={saving}>
        <i aria-hidden="true">download</i>下载汇总报告
      </button>
    </div>
    {error && <p role="alert" className="cyWarn">{error}</p>}
    <p className="cyHint">{batch.environment} · {batch.origin}{batch.entry_path} · {batch.allow_writes ? 'Agent 可写入' : 'Agent 只读'}
      {batch.ui_agent && ' · 已授权模型驱动 UI 执行'}{batch.ui_vision && ' · 允许发送脱敏示意图'}
      {batch.login_required ? ' · 统一登录' : ' · 匿名访问'} · {batch.auto_regress ? '自动回归' : '手动回归'}</p>
    <LegacyOrigins origins={batch.browser_origins} />
    <div className="cyOverview">
      <div className="cyLine" role="status">
        <strong>已出报告 {batch.reported} / {batch.total} 份</strong>
        <progress aria-label="本轮报告进度" max={batch.total} value={batch.reported} />
        <span>需求通过 {batch.passed_requirements}</span>
        <span className={batch.blocked ? 'cyWarn' : ''}>待处理 {batch.blocked}</span>
      </div>
      <div className="cyStats">
        <strong>用例 {batch.case_total} 条</strong>
        <span data-state="passed">通过 <b>{batch.passed}</b></span>
        <span data-state="failed">失败 <b>{batch.failed}</b></span>
        <span>未验证 <b>{batch.unverified}</b></span>
        <span>批内复用 <b>{batch.reused}</b></span>
      </div>
      <p>{batch.criteria_total
        ? '已识别验收条件 ' + batch.criteria_total + ' 项 · 已验证 ' + batch.criteria_checked + ' 项（' +
          (batch.criteria_checked * 100 / batch.criteria_total).toFixed(1) + '%） · 通过 ' + batch.criteria_passed + ' 项'
        : '暂无可统计的验收条件'}</p>
      <p>未关闭缺陷 {batch.open_issues} · 已验证关闭 {batch.closed_issues} · 回归 {batch.regressions} 轮</p>
      {batch.reported < batch.total && <p className="cyHint">还有 {batch.total - batch.reported} 份需求暂无本轮有效报告，当前为阶段性汇总。</p>}
      {batch.mixed_builds && <p className="cyWarn">各需求报告的构建标识不同，请核对部署版本后再回归。</p>}
    </div>
    <div className="cyLine"><strong>需求进度</strong>
      <small>独立推进，复用的用例逐项执行。补充信息、重试及人工准出请进入各自的测试周期。</small>
    </div>
    <ol className="cyBatchRows">{batch.items.map((item, index) => {
      const url = base + encodeURIComponent(item.cycle_id)
      const status = item.waiting_on.length ? '等待前置需求' : cycleLabels[item.status]
      const stage = stages[position(item.stage, item.status)]
      return <li key={item.cycle_id}>
        <div className="cyLine">
          <strong>{index + 1}. {item.title}</strong>
          <span className="cyBadge" data-state={item.waiting_on.length ? 'pending' : item.status}>{status}</span>
          <a href={url} aria-label={'查看第 ' + (index + 1) + ' 份需求的周期'}>查看周期</a>
          {item.report_id && <a href={url + '/report'} aria-label={'查看第 ' + (index + 1) + ' 份需求的报告'}>查看报告</a>}
        </div>
        <p className="cyHint">v{item.design_revision} · {priorities[item.priority]}优先级
          {!!item.depends_on.length && ' · 前置项 ' + item.depends_on.map(id => designs.get(id)).join('、')}
          {stage && ' · ' + stage} · 构建 {item.build} · 第 {item.run_count} 轮</p>
        {item.reason && <p className="cyWarn">{item.reason}</p>}
        {(item.case_total > 0 || item.report_id) && <p>用例通过 {item.passed} · 失败 {item.failed} · 未验证 {item.unverified}
          {item.reused > 0 && ' · 复用 ' + item.reused + ' 条（来自第 ' + item.reuse_sources.map(id => cycles.get(id)).join('、') + ' 项）'}</p>}
      </li>
    })}</ol>
    <details className="cyFold" onToggle={e => expand(e.currentTarget.open)}>
      <summary>查看汇总报告</summary>
      {expanded && <div className="cyReport taskMarkdown">
        <Suspense fallback={<pre>{batch.markdown}</pre>}><MarkdownRenderer content={batch.markdown} /></Suspense>
      </div>}
    </details>
  </section>
}
