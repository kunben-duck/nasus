import { useEffect, useState } from 'react'
import { api, errorText, type Content } from './api'
import { caseLink, type Delivery } from './tasks'

const labels = {
  confirmed: '已确认', draft: '仅草稿', review: '需复核', missing: '未覆盖',
  question: '待澄清', scope: '待审范围', reuse: '建议复用', excluded: '已排除', pending: '待生成',
}

type Row = NonNullable<Delivery['coverage']>[number]
export function Coverage({ rows, fill }: { rows: Row[]; fill?: (rule: string) => void }) {
  const [pending, setPending] = useState(false)
  const confirmed = rows.filter(row => row.state === 'confirmed').length
  const missing = rows.filter(row => row.state === 'missing').length
  return <details className="taskEvidence">
    <summary>需求覆盖核对 · 已确认 {confirmed} / {rows.length} 条{missing > 0 && ' · 未覆盖 ' + missing + ' 条'}</summary>
    <p>按原文和需求条件核对设计依据，不代表测试已执行。草稿、复用建议和已过期的修订不计入已确认。原文中的背景说明也可能需要人工辨别。</p>
    <label><input type="checkbox" checked={pending} onChange={e => setPending(e.target.checked)} /> 只看未确认</label>
    {pending && confirmed === rows.length && <p>所有条目都有已确认的设计依据。</p>}
    {rows.map((row, i) => pending && row.state === 'confirmed' ? null : <div className="traceRule" key={i}>
      <strong data-state={row.state}>{labels[row.state]}</strong>
      <div>{row.rule}
        {!!row.links.length && <small>{row.links.join(' · ')}</small>}
        {row.state === 'missing' && <button disabled={!fill} title={fill ? '仅填入输入框，不会自动发送' : '请先清空输入并移除附件，等待任务结束'}
          onClick={() => fill?.(row.rule)}>填入原文补写</button>}
      </div>
    </div>)}
  </details>
}

type Hit = { number: string; case_id: string; design_id: string; revision: number; confirmed: boolean; content: Content }
export function CaseSearch({ projectId, revision }: { projectId: string; revision?: number }) {
  const [query, setQuery] = useState('')
  const [results, setResults] = useState<Hit[]>()
  const [error, setError] = useState('')
  const term = query.trim()
  useEffect(() => {
    if (!term) return
    let stale = false
    const timer = setTimeout(() => {
      api<Hit[]>('projects/' + projectId + '/case-search?q=' + encodeURIComponent(term))
        .then(hits => { if (!stale) { setResults(hits); setError('') } })
        .catch(e => { if (!stale) setError(errorText(e)) })
    }, 250)
    return () => { stale = true; clearTimeout(timer) }
  }, [term, projectId, revision])
  return <details className="taskEvidence">
    <summary>检索项目历史用例</summary>
    <input type="search" aria-label="检索项目历史用例" maxLength={300} placeholder="输入编号、标题、前置条件、操作或预期结果"
      value={query} onChange={e => {
        setQuery(e.target.value)
        if (e.target.value.trim() !== term) { setResults(undefined); setError('') }
      }} />
    <p role="status">{!term ? '只检索当前项目，不调用模型。' : error || (!results ? '正在查找…'
      : results.length ? '按相关性展示前 ' + results.length + ' 条' : '没有匹配的用例，请尝试其他关键词。')}</p>
    <div className="historyHits">{!error && results?.map(hit => <details key={hit.case_id}>
      <summary>{hit.number} · {hit.content.title} <small>v{hit.revision} · {hit.confirmed ? '已确认' : '未确认'}</small></summary>
      {hit.content.precondition && <p>前置条件：{hit.content.precondition}</p>}
      <ol>{hit.content.steps.map((step, i) => <li key={i}>{step.action} → {step.expected}</li>)}</ol>
      <a href={caseLink(hit.design_id, hit.case_id)}>查看用例</a>
    </details>)}</div>
  </details>
}
