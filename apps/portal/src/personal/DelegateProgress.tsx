import { useState } from 'react'
import type { Action, Cycle } from './cycles'
import { clarificationHistory, designChecks, designContinuation, position, stages } from './delegation'
import './delegation.css'

type Controls = {
  cycle: Cycle; disabled: boolean
  send: (body: Omit<Action, 'revision'>) => Promise<boolean>
}

export function DelegateProgress({ cycle, ...controls }: Controls) {
  const data = cycle.delegation
  if (!data) return null
  const current = position(data.stage, cycle.status, cycle.login_resume)
  const needsInput = cycle.status === 'blocked' && data.stage !== 'execution'
  const checks = designChecks(data, cycle.cases)
  return <section className="dgFlow" aria-label="全程测试进度">
    <ol className="dgStages" data-state={cycle.status}>
      {stages.map((label, i) =>
        <li key={label} aria-current={i === current ? 'step' : undefined} data-past={i < current}>
          <span>{i < current ? <i aria-hidden="true">check</i> : i + 1}</span>{label}
        </li>)}
    </ol>
    <details className="dgAssessment">
      <summary>需求分析与测试设计 · v{data.design_revision} · {data.criteria.length} 项验收条件 · {data.risks.length} 项风险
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
          <h3>{checks ? '验收条件与用例步骤' : '验收条件'} · {data.criteria.length}</h3>
          {checks && <small>这里展示用例设计中的预期。实际结果请查看“执行证据”。</small>}
          <ul>{data.criteria.map((criterion, i) => {
            const links = checks?.get(criterion)
            return <li key={i}>{criterion}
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
    {!!data.answers.length && <details className="dgHistory">
      <summary>已补充 {data.answers.length} 次 · 查看澄清记录</summary>
      <div className="dgBody">
        {clarificationHistory(data).map(({ answer, questions, stage }, i) => <section key={i}>
          <strong>第 {i + 1} 轮{stage && ' · ' + stage}</strong>
          {!!questions?.length && <ol>{questions.map((question, j) => <li key={j}>{question}</li>)}</ol>}
          <p>你的补充 · {answer}</p>
        </section>)}
      </div>
    </details>}
    {needsInput && <Decision key={cycle.revision} cycle={cycle} {...controls} />}
  </section>
}

function Decision({ cycle, disabled, send }: Controls) {
  const [answer, reply] = useState('')
  const data = cycle.delegation!
  const clarify = data.questions.length > 0
  const continuation = designContinuation(cycle)
  const canContinue = continuation?.action === 'continue_design'
  const note = answer.trim()
  if (data.requires_new_cycle) return <section className="dgNeed">
    <h3>需要重新核对测试范围</h3>
    <p role="status" className="dgIssue">{data.issue}</p>
    <a href={'#' + data.design_id}>打开原需求</a>
  </section>
  return <fieldset className="dgNeed" disabled={disabled}>
    <h3>{canContinue ? '可以按已有信息继续' : clarify ? `第 ${data.answers.length + 1} 轮澄清 · ${data.questions.length} 项待核对`
      : '测试准备受阻，等待手动重试'}</h3>
    {data.issue && !data.questions.includes(data.issue) && <p className="dgIssue" role="status">{data.issue}</p>}
    {canContinue ? <details><summary>上次评估的问题（无需重复回答）</summary>
      <ol>{data.questions.map((question, i) => <li key={i}>{question}</li>)}</ol>
    </details> : clarify && <ol>{data.questions.map((question, i) => <li key={i}>{question}</li>)}</ol>}
    {canContinue && <p>可以不补充，按原授权继续核对，仍须通过全部校验才能执行。</p>}
    {clarify && <>
      <label>补充说明{canContinue && '（选填）'}<textarea rows={3} maxLength={1000} value={answer}
        placeholder="只需补充影响执行或判断结果的关键规则、数据或预期" onChange={e => reply(e.target.value)} /></label>
      <p>如提交补充，nasus 会重新评估需求，可能将内容发送给已选模型。</p>
    </>}
    {continuation?.action === 'retry' && <p>请核对错误后再重试。如上次调用结果未知，重试可能重复计费。</p>}
    <p>{!canContinue && '校验通过后将按原授权自动执行。'}模型调用可能计费。{cycle.allow_writes && '本次任务允许写入或删除数据。'}</p>
    <div className="cyLine">
      {continuation && <button type="button" className="primary" disabled={!!note}
        onClick={() => void send(continuation)}>{canContinue ? '按已有信息继续' : '授权重试测试准备'}</button>}
      {clarify && <button type="button" className={canContinue && !note ? '' : 'primary'} disabled={!note}
        onClick={() => void send({ action: 'clarify', note })}>提交并继续</button>}
    </div>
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
