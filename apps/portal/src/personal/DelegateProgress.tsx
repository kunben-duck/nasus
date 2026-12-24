import { lazy, Suspense, useState } from 'react'
import { browserLabels, type Action, type Cycle, type PreparationReport } from './cycles'
import { cycleRoles } from './nodeOutput'
import { ClarificationPanel, DecisionHistory } from './ClarificationPanel'
import { OriginSummary } from './BrowserOrigins'
import {
  canRedesign, clarificationHistory, designChecks, designContinuation, diagnosticHistory, hasCoverageGap, position,
  preparationStop, responseUnknown, scenarioRows, sourceLines, stages,
  type Acceptance, type Delegation, type DesignCheck, type FieldDiagnostic,
} from './delegation'
import './delegation.css'

const MarkdownRenderer = lazy(() => import('../shared/ui/MarkdownRenderer'))

type Controls = {
  cycle: Cycle; disabled: boolean
  send: (body: Omit<Action, 'revision'>) => Promise<boolean>
}

const verdicts = {
  verified: '语义一致', fallback: '已采用原文', conflict: '需求冲突', missing: '业务信息缺失',
}
const assertionLabels = { ...browserLabels, expect_status: '核对 HTTP 状态码', expect_json: '核对 JSON 字段' }

function Condition({ item, lines, expanded }: { item: Acceptance; lines: number[]; expanded?: boolean }) {
  const { id, statement, evidence, status, reason, assertions } = item
  const explored = evidence[0]?.source === '只读探索设计'
  const locations = evidence.map(({ source, start, end }, index) => {
    const first = lines[start], last = lines[end - 1]
    const range = first && last ? ' · 第 ' + first + (last > first ? '–' + last : '') + ' 行' : ''
    return (assertions?.length ? '#' + (index + 1) + ' ' : '') + source + range
  })
  const quotes = evidence.map(({ quote }, index) => <blockquote key={index}>
    <small>{locations[index]}</small><p>{quote}</p>
  </blockquote>)
  return <div className="dgCondition" data-status={status}>
    <div className="dgVerdict"><strong>{id}</strong><span>{explored ? '自主探索' : verdicts[status]}</span></div>
    <p>{statement}</p>
    {reason && <p className="dgReason">{reason}</p>}
    {!!assertions?.length && <details className="dgAssertions">
      <summary>验收断言 · {assertions.length} 项</summary>
      <ul>{assertions.map(({ id: key, step, type, selector, value, evidence: refs }) =>
        <li key={key}>
          <small>{key} · 第 {step} 步</small>
          <div><strong>{assertionLabels[type] ?? type}</strong>{selector && ' · ' + selector}
            {value ? ' · ' + (type === 'expect_reply' ? '包含“' + value + '”' : value)
              : type === 'expect_value' && ' · 空值'}</div>
          <small>依据 · {refs.map(ref => locations[ref - 1] ?? '未找到证据 #' + ref).join('、') || '未关联原文'}</small>
        </li>)}</ul>
    </details>}
    {evidence.length > 0 && (expanded ? quotes : <details>
      <summary>{explored ? '探索依据' : '原文证据'} · {evidence.length} 段</summary>
      {quotes}
    </details>)}
  </div>
}

function AgentHistory({ data }: { data: Delegation }) {
  const actions = data.agent_actions
  const latest = actions?.at(-1)
  if (!actions || !latest) return null
  return <details className="dgHistory dgAgent">
    <summary>主 Agent 决策 · {actions.length} 条
      <span role="status"> · 最新 · {latest.action}{latest.target && ' · ' + latest.target}</span>
    </summary>
    <div className="dgBody">
      <ol reversed aria-label="本周期主 Agent 决策记录">
        {actions.slice().reverse().map(({ step, action, reason, target }) => <li key={step} value={step}>
          <strong>{action}</strong>{target && ' · ' + target}
          {reason && <p>{reason}</p>}
        </li>)}
      </ol>
    </div>
  </details>
}

const designStatus = { designed: '已补全设计', pending: '待核对', unsupported: '执行能力受限', retrying: '自主纠错中' }
const isolationStatus = { ready: '可推进', blocked: '已隔离', dependent: '前置场景受限' }
const executionStatus = { running: '执行中', passed: '执行通过', failed: '执行失败', blocked: '执行受阻' }
const preparation = { fresh: '新建独立会话', existing: '新建并准备已有会话', continue: '续用前置测试会话' }
type Inspector = { inspect?: (activityId: string) => void }

const fieldActions = {
  filtered: '已过滤', retry: '自动纠错', recovered: '纠错通过', isolated: '已隔离', blocked: '已拦截',
}

function FieldDiagnostics({ events, blocked, inspect }: Inspector & { events: FieldDiagnostic[]; blocked: boolean }) {
  const [hideFiltered, setHideFiltered] = useState(false)
  const { counts, rows } = diagnosticHistory(events)
  const canFilter = counts.filtered > 0 && counts.filtered < events.length
  const expand = !!counts.isolated || (blocked && !!counts.blocked)
  return <details className="dgHistory dgFields" open={expand}>
    <summary><span role="status">模型输出处理
      {Object.entries(counts).map(([action, count]) => count > 0 &&
        <span key={action}> · {fieldActions[action as FieldDiagnostic['action']]} {count} 次</span>)}
    </span></summary>
    <div className="dgBody">
      <div className="cyLine dgFilter">
        <small>按最新记录排序。模型返回的字段不会改变本轮执行授权。</small>
        {canFilter && <label className="cyPush"><input type="checkbox" checked={hideFiltered}
          onChange={e => setHideFiltered(e.target.checked)} />隐藏已过滤的字段</label>}
      </div>
      <ol aria-label="异常字段与处理记录">
        {rows.map(({ event, index, paths }) => {
          const { action, activity_id, node, role, category, reason } = event
          if (canFilter && hideFiltered && action === 'filtered') return null
          return <li key={index} data-action={action}>
            <div className="dgVerdict">
              <span>{fieldActions[action]}{paths.length > 1 && ' · ' + paths.length + ' 项'}</span>
              <strong>{node}</strong>
              <small>{cycleRoles[role] ?? '任务'}</small>
              {activity_id && inspect && <button className="cyLink cyPush" type="button" aria-haspopup="dialog"
                aria-label={'查看第 ' + (index + 1) + ' 条记录对应的' + node + '节点输出'}
                onClick={() => inspect(activity_id)}>节点输出</button>}
            </div>
            <p>{category}{category && reason && ' · '}{reason}</p>
            <div className="dgPaths">{paths.map((path, i) => <code key={i}>{path}</code>)}</div>
          </li>
        })}
      </ol>
    </div>
  </details>
}

function StrategyRow({ row, lines, inspect, steps }: Inspector & {
  row: ReturnType<typeof scenarioRows>[number]; lines: number[]; steps?: DesignCheck[]
}) {
  const { id, strategy, scenario, card } = row
  const business = card?.statement || scenario?.rule
  const execution = scenario?.execution_status
  const activity = strategy?.activity_id
  const runtime = scenario?.activity_id
  const prefix = id + ' · '
  const cause = scenario?.reason?.startsWith(prefix) ? scenario.reason.slice(prefix.length) : scenario?.reason
  const reasons = new Set([strategy?.reason, scenario?.code !== 'ready' ? cause : undefined])
  const advice = new Set([scenario?.suggestion, strategy?.suggestion])
  const history = strategy?.history?.filter(h => h.attempt !== strategy.attempts || h.reason !== strategy.reason) ?? []
  return <section className="dgStrategy" data-restricted={row.restricted} aria-label={id + ' 场景详情'}>
    <div className="dgVerdict">
      <strong>{id}</strong>
      {scenario && !execution && <span data-status={scenario.status}>{isolationStatus[scenario.status]}</span>}
      {execution && <span data-status={execution}>{executionStatus[execution]}</span>}
      {scenario?.access === 'write' && <small>涉及写入</small>}
      {scenario?.access === 'read' && <small>只读</small>}
      {strategy && <><span data-status={strategy.status}>{designStatus[strategy.status]}</span>
        <small>{strategy.source === 'local' ? '本机规则' : '模型推导'}
          {!!strategy.attempts && strategy.attempts > 1 && ' · 已尝试 ' + strategy.attempts + ' 次'}</small></>}
      {activity && inspect && <button className="cyLink cyPush" type="button" aria-haspopup="dialog"
        aria-label={'查看 ' + id + ' 策略节点输出'} onClick={() => inspect(activity)}>策略节点输出</button>}
      {runtime && inspect && <button className={'cyLink' + (activity ? '' : ' cyPush')} type="button" aria-haspopup="dialog"
        aria-label={'查看 ' + id + ' 执行节点输出'} onClick={() => inspect(runtime)}>执行节点输出</button>}
    </div>
    <dl>
      {business && <><dt>业务规则</dt><dd>{business}</dd></>}
      {scenario && <><dt>前置场景</dt><dd>{scenario.depends_on.join('、') || '无'}</dd></>}
      {scenario?.environment && <><dt>环境计划</dt>
        <dd>{preparation[scenario.environment.mode]} · 实例 {scenario.environment.instance}</dd></>}
      {strategy?.action && <><dt>测试操作</dt><dd>{strategy.action}</dd></>}
      {strategy?.expected && <><dt>预期结果</dt><dd>{strategy.expected}</dd></>}
    </dl>
    {(execution === 'blocked' || execution === 'failed') && scenario?.execution_reason &&
      <p className="cyWarn">本轮执行 · {scenario.execution_reason}</p>}
    {!strategy?.action && !!steps?.length && <details>
      <summary>测试操作与预期 · {steps.length} 步</summary>
      {steps.map(({ number, step, action, expected }, i) => <dl key={i}>
        <dt>{number}</dt><dd>第 {step} 步 · {action}</dd>
        <dt>预期结果</dt><dd>{expected}</dd>
      </dl>)}
    </details>}
    {[...reasons].map(text => text && <p key={text}>{text}</p>)}
    {[...advice].map(text => text && <p className="dgAdvice" key={text}>建议 · {text}</p>)}
    {!!history.length && <details>
      <summary>自主纠错记录 · {history.length} 条</summary>
      <ol>{history.map(({ attempt, reason, suggestion, activity_id }) => <li key={attempt}>
        第 {attempt} 次 · {reason}
        {activity_id && inspect && <button className="cyLink" type="button" aria-haspopup="dialog"
          aria-label={'查看 ' + id + ' 第 ' + attempt + ' 次推导的节点输出'} onClick={() => inspect(activity_id)}>节点输出</button>}
        {suggestion && <p>调整方向 · {suggestion}</p>}
      </li>)}</ol>
    </details>}
    {card && <details><summary>查看验收条件和原文证据</summary>
      <Condition item={card} lines={lines} expanded />
    </details>}
  </section>
}

function Strategies({ data, lines, inspect, checks, summarized }: Inspector & {
  data: Delegation; lines: number[]; checks?: Map<string, DesignCheck[]>; summarized: boolean
}) {
  const [issuesOnly, filter] = useState(false)
  const scenarios = data.scenarios ?? []
  const strategies = data.strategies ?? []
  if (!strategies.length && !scenarios.length) return null
  const rows = scenarioRows(data)
  const issues = rows.filter(row => row.attention)
  const restricted = issues.filter(row => row.restricted)
  const other = (issuesOnly && issues.length ? issues : rows).filter(row => !row.restricted)
  const designed = strategies.filter(item => item.status === 'designed').length
  const unsupported = strategies.filter(item => item.status === 'unsupported').length
  const retrying = strategies.filter(item => item.status === 'retrying').length
  const pending = strategies.length - designed - unsupported - retrying
  const isolated = scenarios.filter(item => item.status === 'blocked').length
  const dependent = scenarios.filter(item => item.status === 'dependent').length
  const failed = scenarios.filter(item => item.execution_status === 'failed' || item.execution_status === 'blocked').length
  const canFilter = issues.length > 0 && issues.length < rows.length
  const renderRow = (row: typeof rows[number]) => <StrategyRow key={row.id} row={row} lines={lines} inspect={inspect}
    steps={row.scenario && checks?.get(row.scenario.rule)} />
  return <details className="dgHistory" open={!summarized && !!(retrying || restricted.length || failed)}>
    <summary><span role="status">{scenarios.length ? <>场景依赖与执行策略 · 共 {scenarios.length} 项
      {!!isolated && ' · 已隔离 ' + isolated + ' 项'}
      {!!dependent && ' · 前置受限 ' + dependent + ' 项'}
      {!!failed && ' · 执行异常 ' + failed + ' 项'}</> : <>自主测试设计 · 已补全 {designed} 项</>}
      {!!pending && ' · 待核对 ' + pending + ' 项'}
      {!!retrying && ' · 自主纠错中 ' + retrying + ' 项'}
      {!!unsupported && !scenarios.length && ' · 受限 ' + unsupported + ' 项'}
      {summarized && ' · 查看全部原因与证据'}</span></summary>
    <div className="dgBody">
      {!!data.impacts?.length && <section className="dgImpacts" aria-label="受限根因及影响范围">
        <h3>受限根因及影响范围 · {data.impacts.length} 组</h3>
        {data.impacts.map(({ roots, affected, reason, suggestion }, index) =>
          <details key={roots[0]} open={index === 0 || undefined}>
            <summary>直接影响 {roots.length} 项 · 连带影响 {affected.length} 项</summary>
            <p>{reason}</p>
            <small>直接影响 · {roots.join('、')}</small>
            {!!affected.length && <small>连带影响 · {affected.join('、')}</small>}
            {suggestion && <p className="dgAdvice">{suggestion}</p>}
          </details>)}
      </section>}
      <div className="cyLine dgFilter">
        <small>测试操作与预期来自设计。实际结果请查看执行证据。</small>
        {canFilter && <label className="cyPush"><input type="checkbox" checked={issuesOnly}
          onChange={e => filter(e.target.checked)} />仅看异常和待处理场景 · {issues.length}</label>}
      </div>
      {!!restricted.length && <section aria-label="全部受限场景">
        <h3>受限场景及原因 · {restricted.length} 项</h3>
        {restricted.map(renderRow)}
      </section>}
      {!!restricted.length && !!other.length && <h3>其余场景 · {other.length} 项</h3>}
      {other.map(renderRow)}
    </div>
  </details>
}

function canOfferGrant(cycle: Cycle) {
  return cycle.can_grant_writes && !cycle.write_grant_pending && !cycle.prepare_sessions
    && !cycle.signature && !cycle.stale_reason && !!cycle.entry_path && !!cycle.runs?.length
}

function CurrentGrant({ cycle }: { cycle: Cycle }) {
  return <p className="cyHint">本周期权限 · {cycle.browser_authorized && '浏览器已授权 · '}
    {cycle.browser_origins?.length ? '入口和额外来源写入' : '同源写入'}{cycle.allow_writes ? '已授权' : '未授权'} · 独立会话准备{cycle.prepare_sessions ? '已授权' : '未授权'}</p>
}

function blockedByGrant(cycle: Cycle, cause?: Stop['cause']) {
  const writes = !cycle.allow_writes && (cause?.code === 'write_denied' || /未授权.*写入/.test(cause?.reason ?? ''))
  const sessions = !cycle.prepare_sessions && cause?.code === 'shared_target'
    && (cause.reason.includes('会话') || cause.suggestion?.includes('独立会话'))
  return writes || sessions
}

function WriteGrant({ cycle, send, disabled, stop }: Controls & { stop?: Stop }) {
  const [confirmed, confirm] = useState(false)
  const [prepare, choose] = useState(true)
  if (cycle.write_grant_pending) return <p role="status" className="cyHint">
    已收到补充授权。当前操作仍按原权限完成，nasus 将在安全检查点核对后继续。
  </p>
  const run = cycle.runs?.at(-1)
  const d = cycle.delegation
  if (!canOfferGrant(cycle) || !run || !d) return null
  return <details className="dgHistory" open={cycle.status === 'blocked' && (!stop?.cause || blockedByGrant(cycle, stop.cause))}>
    <summary>{cycle.allow_writes ? '补充独立会话准备授权' : '补充写入授权'}</summary>
    <fieldset className="dgBody" disabled={disabled}>
      <strong>需求 v{d.design_revision} · 构建 {cycle.build}</strong>
      <p>{cycle.origin}{cycle.entry_path}</p>
      {!!cycle.browser_origins?.length && <p className="cyWarn">写入和删除授权也将适用于额外服务来源 · {cycle.browser_origins.join('、')}</p>}
      <p>{d.stage === 'execution' ? '本轮结束后保留通过的独立只读结果，重新核验受限场景。' :
        'nasus 将在当前操作完成后核对新授权，保留已确认的业务决策。'}模型调用可能计费。</p>
      <label className="csCheck"><input type="checkbox" checked={prepare} disabled={cycle.allow_writes}
        onChange={e => { choose(e.target.checked); confirm(false) }} />
        允许按需新建独立测试会话，必要时发送合成测试消息准备已有会话</label>
      {prepare && <small>准备已有会话时仅发送一次“nasus 测试会话”。会话和消息可能保留在被测系统中。</small>}
      <label className="csCheck"><input type="checkbox" checked={confirmed}
        onChange={e => confirm(e.target.checked)} />
        我已核对测试环境，授权本需求及其回归在{cycle.browser_origins?.length ? '入口及以上额外来源' : '此同源范围内'}写入和删除数据</label>
      <button type="button" className="primary" disabled={!confirmed} onClick={() => {
        if (!confirmed || !cycle.entry_path) return
        void send({ action: 'grant_writes', write_scope: {
          run_id: run.id, origin: cycle.origin, entry_path: cycle.entry_path, build: cycle.build,
          design_id: d.design_id, design_revision: d.design_revision, confirm: true, prepare_sessions: prepare,
          ...(cycle.browser_origins?.length && { browser_origins: cycle.browser_origins }),
        } })
      }}>确认补充授权并继续</button>
    </fieldset>
  </details>
}

function PreparationDiagnostic({ report, summarized }: { report: PreparationReport; summarized: boolean }) {
  const [expanded, expand] = useState(false)
  const notice = '历史快照，权限和结论以当前运行为准。'
  const markdown = report.current ? report.markdown : '**' + notice + '**\n\n' + report.markdown
  function download() {
    const link = document.createElement('a')
    link.href = URL.createObjectURL(new Blob([markdown], { type: 'text/markdown;charset=utf-8' }))
    link.download = 'nasus-' + (report.current ? '' : '历史快照-') + '测试准备诊断-' + report.run_id.slice(0, 12) + '-' + report.at.replace(/\D/g, '') + '.md'
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(link.href), 30000)
  }
  return <section className={report.current ? 'dgGap' : 'dgHistory'} aria-label="测试准备诊断">
    <div className="cyLine">
      <strong>{report.current ? '测试准备诊断报告' : '上次准备受阻时的诊断报告'}</strong>
      <small>{new Date(report.at).toLocaleString()}</small>
      <button type="button" className="cyPush cyLink" onClick={download}>
        <i aria-hidden="true">download</i>下载诊断报告</button>
    </div>
    {!report.current && <p className="cyWarn">{notice}</p>}
    {report.current && <>
      <p role="status">本轮未执行用例，不能准出。直接受限 {report.direct} 项，连带影响 {report.dependent} 项。</p>
      {!summarized && <p>{report.next_step}</p>}
    </>}
    <details onToggle={e => expand(e.currentTarget.open)}>
      <summary>查看诊断详情与处理建议</summary>
      {expanded && <div className="cyReport taskMarkdown">
        <Suspense fallback={<pre>{markdown}</pre>}><MarkdownRenderer content={markdown} /></Suspense>
      </div>}
    </details>
  </section>
}

function CoverageGaps({ data, lines }: { data: Delegation; lines: number[] }) {
  if (!hasCoverageGap(data)) return null
  const gaps = data.deferred_criteria ?? []
  const shown = new Set(data.scenarios?.map(row => row.id))
  const covered = new Set(data.scenarios?.flatMap(({ id, reason }) => [reason, id + ' · ' + reason]))
  const reasons = data.deferred_questions?.filter(reason => !covered.has(reason)) ?? []
  const missing = gaps.filter(({ card }) => !shown.has(card.id))
  return <section className="dgGap" role="status">
    <strong>{!!gaps.length && gaps.length + ' 项验收条件未纳入本轮执行，'}存在覆盖缺口，不能准出。</strong>
    {data.stage === 'execution' && <p>本轮只检查已纳入的场景。请核对下方可用的授权操作和上方受限原因。</p>}
    {!!(missing.length || reasons.length) && <details open={!shown.size}>
      <summary>{gaps.length || data.strategies?.length ? '查看未覆盖的场景和原因' : '查看未覆盖的规则'}</summary>
      <div className="dgBody">
        {!!reasons.length && <ol>{reasons.map((q, i) => <li key={i}>{q}</li>)}</ol>}
        {missing.map(({ card }) => <Condition key={card.id} item={card} lines={lines} />)}
      </div>
    </details>}
  </section>
}

export function DelegateProgress({ cycle, inspect, ...controls }: Controls & Inspector) {
  const data = cycle.delegation
  if (!data) return null
  const current = position(data.stage, cycle.status, cycle.login_resume)
  const needsInput = cycle.status === 'blocked' && data.stage !== 'execution'
  const stop = preparationStop(cycle)
  const checks = designChecks(data, cycle.cases)
  const lines = data.acceptance?.length || data.deferred_criteria?.length ? sourceLines(data) : []
  const restored = data.acceptance?.filter(item => item.status === 'fallback').length
  return <section className="dgFlow" aria-label="全程测试进度">
    <ol className="dgStages" data-state={cycle.status}>
      {stages.map((label, i) =>
        <li key={label} aria-current={i === current ? 'step' : undefined} data-past={i < current}>
          <span>{i < current ? <i aria-hidden="true">check</i> : i + 1}</span>{label}
        </li>)}
    </ol>
    {!stop && cycle.browser_authorized && !cycle.stale_reason && <CurrentGrant cycle={cycle} />}
    <AgentHistory data={data} />
    {cycle.preparation_report && <PreparationDiagnostic key={cycle.preparation_report.at}
      report={cycle.preparation_report} summarized={!!stop?.cause} />}
    <details className="dgAssessment">
      <summary>需求分析与测试设计 · v{data.design_revision} · {data.criteria.length + (data.deferred_criteria?.length ?? 0)} 项验收条件 · {data.risks.length} 项风险
        {!!restored && <> · {restored} 项采用原文</>}
        {!!data.repairs?.length && <> · {data.repairs.length} 条自动调整记录</>}</summary>
      <div className="dgBody">
        <details><summary>需求原文</summary>
          <p>{data.requirement}</p>
        </details>
        {data.summary && <p>{data.summary}</p>}
        {!!data.repairs?.length && <section>
          <h3>自动调整记录</h3>
          <ol>{data.repairs.map((text, i) => <li key={i}>{text}</li>)}</ol>
        </section>}
        {!!data.criteria.length && <section>
          <h3>{data.exploration ? '自主探索与导航检查' : data.acceptance?.length ? '验收条件与原文证据' : checks ? '验收条件与用例步骤' : '验收条件'} · {data.criteria.length}</h3>
          {checks && <small>这里展示用例设计中的预期。实际结果请查看“执行证据”。</small>}
          <ul className={data.acceptance?.length ? 'dgConditions' : undefined}>{data.criteria.map((criterion, i) => {
            const links = checks?.get(criterion)
            const item = data.acceptance?.[i]
            return <li key={item?.id ?? i}>{item ? <Condition item={item} lines={lines} /> : criterion}
              {checks && (links?.length ? <ul className="dgChecks">
                {links.map(({ number, step, expected }, j) => <li key={j}>
                  <strong>{number} · 原用例第 {step} 步</strong>
                  <span>预期 · {expected}</span>
                </li>)}
              </ul> : <small className="dgMissing">未找到关联的用例步骤</small>)}
            </li>
          })}</ul>
        </section>}
        {([['风险', data.risks], ['测试点', data.points]] as const)
          .map(([name, values]) => values.length > 0 && <section key={name}><h3>{name} · {values.length}</h3>
            <ul>{values.map((text, i) => <li key={i}>{text}</li>)}</ul></section>)}
        <p>参考历史用例 {data.history_count} 条 · 复用 {data.reused} 条 · 生成 {data.generated} 条</p>
        {data.code_summary && <p>代码影响 · {data.code_summary}</p>}
        {data.review && <p>交叉复核 · {data.review}</p>}
      </div>
    </details>
    {!!data.field_diagnostics?.length && <FieldDiagnostics key={'fields-' + cycle.id} events={data.field_diagnostics}
      blocked={needsInput} inspect={inspect} />}
    <Strategies key={cycle.id} data={data} lines={lines} inspect={inspect} checks={checks} summarized={!!stop?.cause} />
    <DecisionHistory data={data} />
    {!!data.answers.length && <details className="dgHistory">
      <summary>已补充 {data.answers.length} 次 · 查看澄清记录</summary>
      <div className="dgBody">
        {clarificationHistory(data).map(({ answer, questions, stage, replies }, i) => <section key={i}>
          <strong>第 {i + 1} 轮{stage && ' · ' + stage}</strong>
          {replies?.length ? replies.map(reply => <div key={reply.id}>
            <p>{reply.id} · {reply.question}</p>
            <p className="dgAnswer">你的回答 · {reply.answer}</p>
          </div>) : <>
            {!!questions?.length && <ol>{questions.map((question, j) => <li key={j}>{question}</li>)}</ol>}
            <p>你的补充 · {answer}</p>
          </>}
        </section>)}
      </div>
    </details>}
    {!canRedesign(data) && !cycle.preparation_report?.current && <CoverageGaps data={data} lines={lines} />}
    <WriteGrant key={JSON.stringify([cycle.id, cycle.runs?.at(-1)?.id, data.design_id, data.design_revision,
      cycle.origin, cycle.entry_path, cycle.build, cycle.allow_writes, cycle.browser_origins])} cycle={cycle} stop={stop} {...controls} />
    {needsInput && <Decision key={cycle.id + '/' + cycle.revision} cycle={cycle} lines={lines}
      stop={stop} inspect={inspect} {...controls} />}
  </section>
}

function briefIds(ids: string[]) {
  return ids.length > 4 ? ids.slice(0, 4).join('、') + ' 等 ' + ids.length + ' 项' : ids.join('、')
}

type Stop = NonNullable<ReturnType<typeof preparationStop>>

function BlockedReason({ cycle, cause, inspect }: Inspector & { cycle: Cycle; cause: Stop['cause'] }) {
  const id = cause?.roots[0]
  const strategy = cycle.delegation?.strategies?.find(item => item.id === id)
  const activity = strategy?.activity_id
  const prefix = id + ' · '
  const reason = cause?.reason.startsWith(prefix) ? cause.reason.slice(prefix.length) : cause?.reason
  let advice = cause?.suggestion || (cycle.preparation_report?.current && cycle.preparation_report.next_step)
    || '请在上方查看该场景的原文与执行策略。'
  if (blockedByGrant(cycle, cause)) {
    advice = canOfferGrant(cycle)
      ? '如测试环境允许，请核对上方“' + (cycle.allow_writes ? '补充独立会话准备授权' : '补充写入授权') + '”并确认继续。'
      : '请核对本轮目标与授权范围。恢复进度不会增加权限。'
  } else if (cause?.code === 'expected_evidence') {
    advice = '请对照验收原文核对受限断言的依据。若业务规则有变，请保存需求新版本后再发起测试。'
  }
  return <>
    {cause && <>
      <p role="status" className="dgIssue">{briefIds(cause.roots)} · {reason}</p>
      <div className="cyLine">
        {cause.code && <small>诊断代码 <code>{cause.code}</code></small>}
        {!!cause.affected.length && <small>连带影响 {briefIds(cause.affected)}</small>}
        {!!strategy?.attempts && <small>{id} 已尝试 {strategy.attempts} 次</small>}
        {activity && inspect && <button type="button" className="cyLink" aria-haspopup="dialog"
          onClick={() => inspect(activity)}>查看 {id} 策略节点输出</button>}
      </div>
    </>}
    <CurrentGrant cycle={cycle} />
    {cause && <p>{advice}</p>}
  </>
}

function Decision({ cycle, disabled, send, lines, stop, inspect }: Controls & Inspector & { lines: number[]; stop?: Stop }) {
  const [answer, reply] = useState('')
  const data = cycle.delegation!
  const clarify = data.questions.length > 0
  const continuation = designContinuation(cycle)
  const canContinue = continuation?.action === 'continue_design'
  const pending = data.acceptance?.filter(item => item.status === 'conflict' || item.status === 'missing')
  // Preserve the exact question history, without asking twice beside the same evidence.
  const questions = data.questions.filter(question => !pending?.some(item => question === item.reason
    || question === item.id + ' ' + verdicts[item.status] + ' · ' + item.reason))
  const unknown = responseUnknown(data)
  const note = answer.trim()
  if (data.requires_new_cycle) return <section className="dgNeed">
    <h3>需要重新核对测试范围</h3>
    <p role="status" className="dgIssue">{data.issue}</p>
    <a href={'#' + data.design_id}>打开原需求</a>
  </section>
  if (canContinue && canRedesign(data)) return <fieldset className="dgNeed" disabled={disabled}>
    <h3>上次设计未覆盖全部验收条件</h3>
    <p>nasus 会复用已有回答，尝试推导操作与预期。复核通过后按原授权继续测试，无需补写测试步骤。</p>
    <p>如需只读探索授权入口，可将符合需求的控件名称和角色发送给所选模型。模型调用可能计费。
      {cycle.allow_writes && '本次任务允许写入或删除数据。'}</p>
    <button type="button" className="primary" onClick={() => void send(continuation)}>重新推导测试设计</button>
  </fieldset>
  if (clarify && data.pending_decisions?.length) {
    return <ClarificationPanel data={data} items={data.pending_decisions} writes={cycle.allow_writes}
      disabled={disabled} send={send} evidence={item => {
        const associated = data.acceptance?.filter(card => item.criteria.includes(card.id))
        return !!associated?.length && <details className="dgContext">
          <summary>查看关联的验收条件和原文证据</summary>
          {associated.map(card => <Condition key={card.id} item={card} lines={lines} expanded />)}
        </details>
      }} />
  }
  const recheck = canContinue && data.can_recheck
  const exhausted = data.recovery_exhausted && !clarify
  const showIssue = data.issue && !data.questions.includes(data.issue)
    && !(stop?.cause && (data.issue.includes('当前没有可独立执行的场景') || data.issue === stop.cause.reason))
  return <fieldset className="dgNeed" disabled={disabled}>
    <h3>{stop?.cause?.code === 'expected_evidence' ? '测试设计受限 · 用例预期未匹配验收原文'
      : stop ? '当前没有可独立执行的场景' : recheck ? '复核已有澄清记录'
      : canContinue ? '可以按已有信息继续' : clarify ? `第 ${data.answers.length + 1} 轮澄清 · ${data.questions.length} 项待核对`
      : exhausted ? '测试准备受限' : '测试准备已暂停'}</h3>
    {showIssue && <p className="dgIssue" role="status">{data.issue}</p>}
    {stop && <BlockedReason cycle={cycle} cause={stop.cause} inspect={inspect} />}
    {clarify && !canContinue && !!pending?.length && <section className="dgDisputes" aria-label="待核对的验收条件和原文证据">
      {pending.map(item => <Condition key={item.id} item={item} lines={lines} expanded />)}
    </section>}
    {canContinue ? <details><summary>上次评估的问题（无需重复回答）</summary>
      <ol>{data.questions.map((question, i) => <li key={i}>{question}</li>)}</ol>
    </details> : !!questions.length && <ol>{questions.map((question, i) => <li key={i}>{question}</li>)}</ol>}
    {canContinue && <p>可以不补充，按原授权继续核对，仍须通过全部校验才能执行。</p>}
    {clarify && <>
      <label>补充说明{canContinue && '（选填）'}<textarea rows={3} maxLength={1000} value={answer}
        placeholder="只需补充影响执行或判断结果的关键规则、数据或预期" onChange={e => reply(e.target.value)} /></label>
      <p>提交后 nasus 会复核补充内容涉及的规则，可能将内容发送给已选模型。</p>
    </>}
    {unknown && <p className="dgIssue">上次模型调用结果未知，重试可能重复计费，请先核对上次调用记录。</p>}
    {exhausted ? <>
      <p role="status">已停止重复尝试。当前进度已保留，相同条件下不会再次生成测试设计。</p>
      {data.design_id && <a href={'#' + data.design_id}>查看原需求</a>}
    </> : <>
      {continuation?.action === 'retry' && !unknown && <p>{stop
        ? '已保留验收条件和已有回答，继续时只处理受限场景。'
        : '请先核对错误，nasus 会从未完成的节点继续。'}</p>}
      <p>{!canContinue && '校验通过后将按原授权自动执行。'}模型调用可能计费。
        {cycle.allow_writes && '本次任务允许写入或删除数据。'}</p>
      <div className="cyLine">
        {continuation && <button type="button" className="primary" disabled={!!note}
          onClick={() => void send(continuation)}>{recheck ? '复核已有回答' : canContinue ? '按已有信息继续'
            : unknown ? '确认重试模型调用' : stop ? '从断点继续设计' : '继续测试准备'}</button>}
        {clarify && <button type="button" className={canContinue && !note ? '' : 'primary'} disabled={!note}
          onClick={() => void send({ action: 'clarify', note })}>提交并继续</button>}
      </div>
    </>}
  </fieldset>
}

export function DelegateSupplement({ cycle, disabled, send, cancel }: Controls & { cancel: () => void }) {
  const [note, update] = useState('')
  const [consent, agree] = useState(false)
  return <fieldset className="cyConfirm" disabled={disabled}>
    <legend>补测原需求</legend>
    <strong>{cycle.title}</strong>
    <p>{cycle.origin}{cycle.entry_path} · 构建 {cycle.build} · 原有 {cycle.cases.length} 条用例</p>
    <OriginSummary origins={cycle.browser_origins} writes={cycle.allow_writes} />
    <p>按原计划重跑本需求的全部用例，保留历史证据并重新生成报告。
      {cycle.allow_writes && '操作可能再次写入或删除数据。'}
      {(cycle.parallel_review || cycle.model_planning) && '模型调用可能产生费用。'}</p>
    <label>补测说明<textarea rows={3} value={note} maxLength={1000}
      onChange={e => { update(e.target.value); agree(false) }} /></label>
    <label className="cyCheck"><input type="checkbox" checked={consent} onChange={e => agree(e.target.checked)} />
      我授权按原范围再次执行测试并在本机保存证据</label>
    <div className="cyLine">
      <button className="primary" disabled={!consent || !note.trim()} onClick={async () => {
        if (await send({ action: 'supplement', note: note.trim(), browser_authorized: true })) cancel()
      }}>授权并开始补测</button>
      <button onClick={cancel}>取消</button>
    </div>
  </fieldset>
}
