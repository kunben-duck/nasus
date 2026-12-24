import { useId, useState, type ReactNode } from 'react'
import type { Action } from './cycles'
import {
  clarificationStages, collectReplies, selectReply,
  type Delegation, type PendingDecision, type ReplyDraft,
} from './delegation'

const sources = { user: '你的回答', requirement: '需求原文', history: '复用历史澄清', automatic: 'nasus 自主处理' }
const resolutions = { resolved: '已解决', excluded: '已排除', superseded: '已被替代', pending: '待核对' }

export function DecisionHistory({ data }: { data: Delegation }) {
  const decisions = data.decisions ?? []
  const active = decisions.filter(item => item.status === 'resolved' || item.status === 'excluded')
  const reused = active.reduce((sum, item) => sum + (item.source === 'history' ? 1 : 0) + (item.reused_count ?? 0), 0)
  const excluded = active.filter(item => item.status === 'excluded').length
  const deferred = data.deferred_questions ?? []
  return <>
    {!!decisions.length && <details className="dgHistory">
      <summary>业务决策 · 已解决 {active.length - excluded} 项
        {!!excluded && ' · 已排除 ' + excluded + ' 项'}
        {!!reused && ' · 复用历史澄清 ' + reused + ' 次'}</summary>
      <div className="dgBody">
        {decisions.map(({ id, stage, round, source, status, question, answer, criteria, reused_count }, i) =>
          <section key={i} className="dgRule" data-status={status}>
            <div className="dgVerdict">
              <strong>{id}</strong><span>{resolutions[status]}</span>
              <small>{[sources[source], clarificationStages[stage], round > 0 && '第 ' + round + ' 轮',
                reused_count && '已复用 ' + reused_count + ' 次', ...criteria]
                .filter(Boolean).join(' · ')}</small>
            </div>
            <p>{question}</p>
            {answer && <p className="dgAnswer">{answer}</p>}
          </section>)}
      </div>
    </details>}
    {!!deferred.length && <section className="dgGap" role="status">
      <strong>{deferred.length} 项规则待核对，存在覆盖缺口，不能准出。</strong>
      {data.stage === 'execution' && <p>已执行可独立核验的场景。补充需求后请重新发起全程测试。</p>}
      <details><summary>查看未覆盖的规则</summary>
        <ol>{deferred.map((q, i) => <li key={i}>{q}</li>)}</ol>
      </details>
    </section>}
  </>
}

function Question({ item, draft, edit, length, children }: {
  item: PendingDecision; draft: ReplyDraft; edit: (draft: ReplyDraft) => void; length: number
  children: ReactNode
}) {
  const name = useId()
  const { id, question, criteria, kind, reason, options, multiple, recommendation } = item
  const isChoice = !!options.length
  const adopted = draft.selected.includes(recommendation)
  const prompt = question.replace(/^AC-\d+\s+(?:需求冲突|业务信息缺失)\s*·\s*/, '')
  return <fieldset className="dgQuestion" aria-labelledby={name + '-title ' + name + '-question'}>
    <legend id={name + '-title'}><strong>{id}</strong> · {kind === 'conflict' ? '需求冲突' : '业务信息缺失'}
      {isChoice && (multiple ? ' · 多选' : ' · 单选')}{!!criteria.length && ' · ' + criteria.join('、')}</legend>
    <p className="dgPrompt" id={name + '-question'}>{prompt || question}</p>
    {reason && !question.includes(reason) && <p className="dgReason">{reason}</p>}
    {children}
    {isChoice && <div className="dgOptions">
      {options.map(option => <label key={option}>
        <input type={multiple ? 'checkbox' : 'radio'} name={name} value={option}
          checked={draft.selected.includes(option)} onChange={() => edit(selectReply(draft, item, option))} />
        <span>{option}</span>
      </label>)}
    </div>}
    {recommendation && options.includes(recommendation) && <div className="dgSuggestion">
      <span>nasus 建议 · {recommendation}</span>
      <button type="button" className="cyLink" disabled={adopted}
        onClick={() => edit(selectReply(draft, item, recommendation))}>{adopted ? '已采用建议' : '采用建议'}</button>
    </div>}
    <label>{isChoice ? multiple ? '自定义补充（可选）' : '或自定义回答' : '你的回答'}
      <textarea rows={2} maxLength={1000} value={draft.text} aria-invalid={length > 1000}
        placeholder={isChoice && !multiple ? '填写后将替代单选结果' : '填写本题的业务规则或预期结果'}
        onChange={e => edit({ selected: multiple ? draft.selected : [], text: e.target.value })} />
    </label>
    {length > 1000 && <p role="alert" className="cyWarn">选项和补充共 {length} 字，请缩减到 1000 字以内。</p>}
  </fieldset>
}

type Props = {
  data: Delegation; items: PendingDecision[]; disabled: boolean; writes: boolean
  send: (command: Omit<Action, 'revision'>) => Promise<boolean>
  evidence: (item: PendingDecision) => ReactNode
}

export function ClarificationPanel({ data, items, disabled, writes, send, evidence }: Props) {
  const [drafts, update] = useState(() => new Map<string, ReplyDraft>())
  const replies = collectReplies(items, drafts)
  const lengths = replies.map(({ answer }) => Array.from(answer).length)
  const completed = lengths.filter(n => n > 0 && n <= 1000).length
  const total = Array.from([data.requirement, ...data.answers, ...replies.map(r => r.answer)].join('\n')).length
  const rounds = data.clarification_rounds ?? data.answers.length
  const deferred = rounds >= 2 || !!data.deferred_questions?.length
  return <fieldset className="dgNeed dgQuestions" disabled={disabled}>
    <div className="dgQuestionHead">
      <h3>{deferred ? '补充待核对规则' : '第 ' + (rounds + 1) + ' 轮澄清'}</h3>
      <strong role="status">已回答 {completed} / {items.length}</strong>
    </div>
    {data.issue && !data.questions.includes(data.issue) && <p className="dgIssue">{data.issue}</p>}
    {items.map((item, i) => <Question key={item.id} item={item} length={lengths[i]}
      draft={drafts.get(item.id) ?? { selected: [], text: '' }}
      edit={value => update(previous => new Map(previous).set(item.id, value))}>
      {evidence(item)}
    </Question>)}
    {total > 24000 && <p role="alert" className="cyWarn">需求及历次补充合计超出 {total - 24000} 字，请缩短回答。</p>}
    <p>请逐题回答。提交后 nasus 会复核相关规则，按原授权继续测试。回答可能发送给已选模型并产生费用。
      {writes && '本次任务允许写入或删除数据。'}</p>
    <button type="button" className="primary" disabled={total > 24000 || completed !== items.length}
      onClick={() => void send({ action: 'clarify', replies })}>提交并继续</button>
  </fieldset>
}
