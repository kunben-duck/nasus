import { useState } from 'react'
import type { Action, Cycle } from './cycles'
import { evidenceLocator, position, repairLabel, stages, type Delegation } from './delegation'
import './delegation.css'

type Controls = {
  cycle: Cycle; disabled: boolean
  send: (body: Omit<Action, 'revision'>) => Promise<boolean>
}

const verification = {
  exact: '原文一致', normalized: '格式归一后匹配', semantic: '语义一致', pending: '待语义复核',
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
      return <details key={item.id} className="dgCriterion">
        <summary>
          <strong>{item.id}</strong> {item.description}
          <small>{verification[item.verification]} · {item.evidence.length} 段原文</small>
        </summary>
        {item.evidence.map((span, index) => <blockquote key={index}>
          <small>{locate(span)}</small>
          <p>{span.text}</p>
        </blockquote>)}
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
  return <section className="dgFlow" aria-label="全程测试进度">
    <ol className="dgStages" data-state={cycle.status}>
      {stages.map((label, i) =>
        <li key={label} aria-current={i === current ? 'step' : undefined} data-past={i < current}>
          <span>{i < current ? <i aria-hidden="true">check</i> : i + 1}</span>{label}
        </li>)}
    </ol>
    <details className="dgAssessment">
      <summary>需求分析与测试设计 · v{data.design_revision} · {data.acceptance?.length || data.criteria.length} 项验收条件 · {data.risks.length} 项风险</summary>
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
  return <fieldset className="dgNeed" disabled={disabled}>
    <h3>{clarify ? '需要补充需求信息' : '测试准备受阻'}</h3>
    {data.issue && <p>{data.issue}</p>}
    {clarify && <>
      <ol>{data.questions.map((question, i) => <li key={i}>{question}</li>)}</ol>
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
