import { lazy, Suspense, useRef, useState } from 'react'
import type { Summary } from './api'
import { codeURL } from './code'
import { caseLink, type Delivery, type TaskDecision, type TaskPoint, type TaskReport, type TaskStatus } from './tasks'

const TaskDrafts = lazy(() => import('./TaskDrafts').then(m => ({ default: m.TaskDrafts })))

type Controls = {
  disabled: boolean; submit: (decision: TaskDecision) => Promise<boolean>; setDirty: (changed: boolean) => void
}
const priorities = { must: '必测', should: '建议测', verify: '待核实' }

function Question({ item, disabled, reply }: {
  item: Delivery['questions'][number]; disabled: boolean; reply: (text: string) => void
}) {
  return <section className="deliveryItem"><h3>{item.text}</h3>
    {item.answer ? <p className="answer">{item.answer}</p> :
      <button disabled={disabled} onClick={() => reply(item.text)}>在对话中回复</button>}
  </section>
}

function Scope({ item, disabled, submit, setDirty }: Controls & { item: Delivery['scopes'][number] }) {
  const [changes, setChanges] = useState<TaskPoint[]>()
  const points = changes ?? item.points
  const count = points.filter(p => p.included).length
  function change(index: number, patch: Partial<Pick<TaskPoint, 'title' | 'included'>>) {
    setChanges(points.map((p, i) => i === index ? { ...p, ...patch } : p))
    setDirty(true)
  }
  if (item.confirmed) return <details>
    <summary>{item.automatic ? '自动选取范围' : '已确认范围'} · {item.points.filter(p => p.included).length} 个测试点</summary>
    {item.points.map((p, i) => <p key={i}>{p.included ? '已选' : '未选'} · {p.title}<br /><small>依据：{p.source}</small></p>)}
  </details>
  return <section className="deliveryItem">
    <header><h3>确认测试范围</h3><span>已选 {count}/{points.length}</span></header>
    <fieldset disabled={disabled}>
      <div className="scopeChoices">{points.map((point, i) => <section className="scopePoint" key={i}>
        <header>
          <input type="checkbox" aria-label={'选择测试点 ' + (i + 1)} checked={point.included}
            onChange={e => change(i, { included: e.target.checked })} />
          <input aria-label={'测试点标题 ' + (i + 1)} value={point.title} maxLength={2000}
            onChange={e => change(i, { title: e.target.value })} />
        </header>
        <small>依据：{point.source}</small>
      </section>)}</div>
      <footer>
        {changes && <button onClick={() => { setChanges(undefined); setDirty(false) }}>撤销修改</button>}
        <button className="primary" disabled={!count || points.some(p => !p.title.trim())} onClick={async () => {
          const all = points.map(({ title, source, included }) => ({ title: title.trim(), source, included }))
          if (await submit({ action: 'scope', target: item.id, points: all })) setDirty(false)
        }}>确认范围并生成草稿</button>
      </footer>
    </fieldset>
  </section>
}

function Regression({ report, project, disabled, submit, setDirty }: Controls & { report: TaskReport; project: string }) {
  const [changes, setChanges] = useState<string[]>()
  const selected = changes ?? report.selected
  const toggle = (id: string, checked: boolean) => {
    const next = checked ? [...selected, id] : selected.filter(value => value !== id)
    const changed = next.length !== report.selected.length || next.some(value => !report.selected.includes(value))
    setChanges(changed ? next : undefined)
    setDirty(changed)
  }
  return <section className="deliveryItem regression">
    <header><h3>回归建议</h3>
      <a href={codeURL(project, report.root_id, report.report_id)}>查看报告 · {report.report_id.slice(0, 8)}</a></header>
    <p>{report.summary}</p>
    {report.delta && <p className="muted">变更文件范围 · 新增 {report.delta.added} · 更新 {report.delta.updated} · 移出比较范围 {report.delta.removed}</p>}
    {report.recommendations.length > 0 ? <fieldset disabled={disabled}>
      <div className="regressionList">
        {report.recommendations.map(c => <div className="regressionRow" key={c.case_id}>
          <label>
            <input type="checkbox" checked={selected.includes(c.case_id)} disabled={c.outdated && !selected.includes(c.case_id)}
              onChange={e => toggle(c.case_id, e.target.checked)} />
            <span><strong data-priority={c.priority}>{priorities[c.priority]}</strong> {c.number && c.number + ' · '}{c.title} · v{c.revision}
              {c.confirmed === false && ' · 未确认'}{c.outdated && ' · 历史版本，请重新分析'}
              <small>{c.reason}</small>{c.paths.map(path => <code key={path}>{path}</code>)}</span>
          </label>
          {c.design_id && <a href={caseLink(c.design_id, c.case_id)} aria-label={'查看用例 ' + (c.number || c.title)}>查看用例</a>}
        </div>)}
      </div>
      <footer>
        <small>已选 {selected.length}/{report.recommendations.length} · 仅保存在本任务，不影响原报告或其他任务。</small>
        <button className="primary" disabled={!changes} onClick={async () => {
          if (await submit({ action: 'select', target: report.report_id, selected })) {
            setChanges(undefined)
            setDirty(false)
          }
        }}>保存回归清单</button>
      </footer>
    </fieldset> : <p className="muted">未匹配到历史用例，不代表无需回归。</p>}
    {!!report.gaps.length && <details open>
      <summary>潜在覆盖缺口 · {report.gaps.length} 项待核实</summary>
      <p className="muted">这些文件还没有已确认用例的直接行为依据。历史匹配或间接关联只能作为回归建议，不代表已经测过。</p>
      <ul>{report.gaps.map((gap, i) => <li key={i}>{gap}</li>)}</ul>
    </details>}
  </section>
}

export function TaskDelivery({ delivery, latest, linkedDraft, designs, project, status, disabled, submit, setDirty, reply }: Controls & {
  latest: boolean; linkedDraft?: string
  delivery: Delivery; designs: Summary[]; project: string; status: TaskStatus; reply: (text: string) => void
}) {
  const edited = useRef(new Set<string>())
  const [editing, setEditing] = useState(false)
  const [view, setView] = useState({ latest, open: latest || !!linkedDraft })
  // Collapse when a new turn starts, but never unmount unsaved edits.
  const expanded = editing || (view.latest === latest && view.open)
  const { questions, scopes, drafts, reuse, reports, change_warning: warning } = delivery
  const canContinue = ['ready', 'stopped', 'failed'].includes(status)
  const waiting = Number(!!warning) + questions.filter(q => !q.answer).length + scopes.filter(s => !s.confirmed).length
  const pending = drafts.filter(d => d.status === 'draft').length
  const summary = [
    questions.length && questions.length + ' 个问题',
    scopes.length && '测试范围',
    drafts.length && drafts.length + ' 条用例',
    reuse.length && reuse.length + ' 条复用建议',
    reports.length && reports.length + ' 份回归报告',
    warning && '比较依据有变',
  ].filter(Boolean).join(' · ')
  function controls(key: string, continues = false): Controls {
    return { disabled: disabled || (continues && !canContinue), submit, setDirty: changed => {
      if (changed) edited.current.add(key)
      else edited.current.delete(key)
      setEditing(edited.current.size > 0)
      setDirty(edited.current.size > 0)
    } }
  }
  return <section className="taskDelivery" aria-label="本轮成果">
    <button className="deliveryToggle" type="button" aria-expanded={expanded} disabled={editing}
      onClick={() => setView({ latest, open: !expanded })}>
      <i aria-hidden="true">{expanded ? 'expand_more' : 'chevron_right'}</i>
      <strong>本轮成果</strong><span>{summary}</span>
      {waiting > 0 && <small>待处理 {waiting}</small>}
      {pending > 0 && <small>待复核 {pending}</small>}
      {editing && <small>编辑中</small>}
    </button>
    {expanded && <div className="deliveryBody">
      {waiting > 0 && <p className="muted">{!disabled && !canContinue ? '请先处理上一轮暂停原因。' :
        '回答问题、确认范围或重新分析会继续执行任务，可能调用模型并计费。'}</p>}
      {warning && <div className="changeWarning">
        <p role="alert">{warning}</p>
        <button disabled={disabled || !canContinue} onClick={() => void submit({ action: 'accept_change', target: 'change' })}>
          确认变化并重新分析</button>
      </div>}
      {questions.map(q => <Question key={q.id} item={q} reply={reply} disabled={disabled} />)}
      {scopes.map(s => <Scope key={s.id} item={s} {...controls(s.id, true)} />)}
      {reports.map(r => <Regression key={r.report_id} report={r} project={project} {...controls(r.report_id)} />)}
      {!!reuse.length && <details open>
        <summary>历史用例建议 · {reuse.length} 条</summary>
        {reuse.map((c, i) => <p key={c.case_id + ':' + i}>
          {c.design_id ? <a href={caseLink(c.design_id, c.case_id)}>{c.title}</a> : <strong title={c.case_id}>{c.title}</strong>}
          {c.revision && ' · v' + c.revision}{c.confirmed === false && ' · 未确认'}{c.outdated && ' · 修订已变更'} · {c.reason}
          {c.source && <small> · 依据：{c.source}</small>}
        </p>)}
      </details>}
      {!!drafts.length && <Suspense fallback={<p role="status">正在读取用例草稿…</p>}>
        <TaskDrafts drafts={drafts} designs={designs} linkedId={linkedDraft} {...controls('drafts')} />
      </Suspense>}
    </div>}
  </section>
}
