import { useState } from 'react'
import type { Action, Cycle } from './cycles'
import {
  acceptanceLabel, clarificationDetails, evidenceLocator, position, repairLabel, stages,
  type Acceptance, type Delegation,
} from './delegation'
import './delegation.css'

type Controls = {
  cycle: Cycle; disabled: boolean
  send: (body: Omit<Action, 'revision'>) => Promise<boolean>
}

function Evidence({ item, locate }: { item: Acceptance; locate: ReturnType<typeof evidenceLocator> }) {
  const issue = item.verdict === 'clarify' || item.verdict === 'unsupported'
  return <dl className="dgComparison">
    {item.original_description && <><dt>修正前</dt><dd>{item.original_description}</dd></>}
    <dt>原文证据</dt>
    <dd>{item.evidence.length ? item.evidence.map((span, index) => <blockquote key={index}>
      <small>{locate(span)}</small>
      <p>{span.text}</p>
    </blockquote>) : '未找到对应原文'}</dd>
    {item.correction_reason && item.correction_reason !== item.reason &&
      <><dt>纠错原因</dt><dd>{item.correction_reason}</dd></>}
    {item.reason && <>
      <dt>{issue ? acceptanceLabel(item) : '复核结论'}</dt>
      <dd className="dgReason" data-issue={issue}>{item.reason}</dd>
    </>}
  </dl>
}

function Criteria({ data, cases }: { data: Delegation; cases: Cycle['cases'] }) {
  if (!data.acceptance?.length) return data.criteria.length > 0 && <section>
    <h3>验收条件 · {data.criteria.length}</h3>
    <ul>{data.criteria.map((text, i) => <li key={i}>{text}</li>)}</ul>
  </section>
  const locate = evidenceLocator(data)
  return <section aria-label="验收条件与原文证据">
    <h3>验收条件与原文证据 · {data.acceptance.length}</h3>
    {data.acceptance.map(item => {
      const links = cases.filter(c => c.criterion_ids?.includes(item.id)).map(c => c.number)
      return <details key={item.id} className="dgCriterion" data-criterion={item.id}>
        <summary>
          <strong>{item.id}</strong> <span>{item.description}</span>
          <small>{acceptanceLabel(item)} · {item.evidence.length} 段原文</small>
        </summary>
        <Evidence item={item} locate={locate} />
        {links.length > 0 && <p className="cyHint">关联用例 · {links.join('、')}</p>}
      </details>
    })}
  </section>
}

export function DelegateProgress({ cycle, ...controls }: Controls) {
  const data = cycle.delegation
  if (!data) return null
  const current = position(data.stage, cycle.status, cycle.login_resume)
  const needsInput = cycle.status === 'blocked' && data.stage !== 'execution'
  const fallbacks = data.acceptance?.filter(item => item.fallback).length ?? 0
  return <section className="dgFlow" aria-label="全程测试进度">
    <ol className="dgStages" data-state={cycle.status}>
      {stages.map((label, i) =>
        <li key={label} aria-current={i === current ? 'step' : undefined} data-past={i < current}>
          <span>{i < current ? <i aria-hidden="true">check</i> : i + 1}</span>{label}
        </li>)}
    </ol>
    <details className="dgAssessment">
      <summary>需求分析与测试设计 · v{data.design_revision} · {data.acceptance?.length || data.criteria.length} 项验收条件
        {fallbacks > 0 && <> · {fallbacks} 项原文回退</>} · {data.risks.length} 项风险</summary>
      <div className="dgBody">
        <details><summary>需求原文与补充说明</summary>
          <p>{data.requirement}</p>
          {data.answers.map((answer, i) => <p key={i}>补充 {i + 1} · {answer}</p>)}
        </details>
        {data.summary && <p>{data.summary}</p>}
        <Criteria data={data} cases={cycle.cases} />
        {([['风险', data.risks], ['测试点', data.points]] as const)
          .map(([name, values]) => values.length > 0 && <section key={name}><h3>{name} · {values.length}</h3>
            <ul>{values.map((text, i) => <li key={i}>{text}</li>)}</ul></section>)}
        <p>参考历史用例 {data.history_count} 条 · 复用 {data.reused} 条 · 生成 {data.generated} 条</p>
        {data.code_summary && <p>代码影响 · {data.code_summary}</p>}
        {data.review && <p>交叉复核 · {data.review}</p>}
      </div>
    </details>
    {!!data.repairs?.length && <details className="dgAssessment">
      <summary>自动修正记录 · {data.repairs.length} 轮</summary>
      <ol className="dgBody dgRepairs">
        {data.repairs.map((row, i) => <li key={i}>
          <strong>第 {row.round} 轮 · {repairLabel(row)}</strong>
          <p>{row.reason}</p>
        </li>)}
      </ol>
    </details>}
    {needsInput && <Decision key={cycle.revision} cycle={cycle} {...controls} />}
  </section>
}

function Decision({ cycle, disabled, send }: Controls) {
  const [answer, reply] = useState('')
  const data = cycle.delegation!
  const clarify = data.questions.length > 0
  const { issues, questions } = clarificationDetails(data)
  const locate = evidenceLocator(data)
  return <fieldset className="dgNeed" disabled={disabled}>
    <h3>{clarify ? '需要确认业务规则' : '测试准备受阻'}</h3>
    {data.issue && <p>{data.issue}</p>}
    {clarify && <>
      {issues.map(item => <article key={item.id} className="dgIssue" data-criterion={item.id}
        aria-label={item.id + ' 验收条件对照'}>
        <strong>{item.id} · 验收条件</strong>
        <p>{item.description}</p>
        <Evidence item={item} locate={locate} />
      </article>)}
      {questions.length > 0 && <ol>{questions.map((question, i) => <li key={i}>{question}</li>)}</ol>}
      <label>补充说明<textarea rows={3} maxLength={1000} value={answer}
        placeholder="请补充具体业务规则、测试数据或预期结果" onChange={e => reply(e.target.value)} /></label>
    </>}
    {data.unknown === true && <p className="cyWarn">上次模型调用结果未知，重试可能重复计费。请先核对调用记录。</p>}
    <p>{clarify && '说明将发送给已选模型。'}继续后将按原授权自动执行，模型调用可能计费。{cycle.allow_writes && '本次任务允许写入或删除数据。'}</p>
    <button type="button" className="primary" disabled={clarify && !answer.trim()}
      onClick={() => void send(clarify ? { action: 'clarify', note: answer.trim() } : { action: 'retry' })}>
      {clarify ? '提交并继续' : '授权重试测试准备'}
    </button>
  </fieldset>
}

export function DelegateSupplement({ cycle, disabled, send, cancel }: Controls & { cancel: () => void }) {
  const [note, update] = useState('')
  const [consent, agree] = useState(false)
  return <fieldset className="cyConfirm" disabled={disabled}>
    <legend>补测原需求</legend>
    <strong>{cycle.title}</strong>
    <p>{cycle.origin}{cycle.entry_path} · 构建 {cycle.build} · 原有 {cycle.cases.length} 条用例</p>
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
