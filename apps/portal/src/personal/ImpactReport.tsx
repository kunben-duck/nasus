import { useState } from 'react'
import { api, errorText, type Model } from './api'
import { modes, states, type Hunk, type Report } from './code'

function Patch({ hunks }: { hunks: Hunk[] }) {
  return hunks.map((h, i) => <div className="codeHunk" key={i}>
    <small>原 {h.old_line} 行 −{h.removed} → 新 {h.new_line} 行 +{h.added} {
      [...new Set([...(h.old_symbols || []), ...(h.new_symbols || [])])].join(' / ')}</small>
    {h.minus && <pre className="removed">{h.minus}</pre>}
    {h.plus && <pre>{h.plus}</pre>}
    {h.truncated && <small>仅显示部分片段</small>}
  </div>)
}

const buckets: Record<string, string> = { staged: '已暂存', unstaged: '未暂存', untracked: '未跟踪' }
const kind: Record<string, string> = { added: '新增', modified: '修改', deleted: '删除' }
const rank: Record<string, string> = { direct: '直接关联', dependency: '依赖关联', review: '待核实' }

export function ImpactReport({ report: r, model, refresh, draft }: {
  report: Report; model?: Model; refresh: () => Promise<void>; draft: (text: string) => void
}) {
  const [selected, setSelected] = useState(r.chosen)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  if (r.state !== 'done') return <p role="status" className={r.error ? 'error' : 'muted'}>{r.error || states[r.state]}</p>
  const ai = r.advice[0]
  const running = ai && ['queued', 'unlocking', 'sending'].includes(ai.state)
  async function action(explain: boolean) {
    setError('')
    setNotice('')
    setBusy(true)
    try {
      const path = 'comparisons/' + r.id
      if (explain) {
        if (!window.confirm('将本报告最多 12 个变更片段及文件位置发给 ' + model?.name +
          '，可能计费。不会发送完整仓库或历史用例。继续吗？')) return
        await api(path + '/explain', { model_id: model?.id }, crypto.randomUUID())
      } else {
        await api(path + '/selection', { ids: selected })
        setNotice('已保存 ' + selected.length + ' 条回归用例')
      }
      await refresh()
    } catch (e) { setError(errorText(e)) } finally { setBusy(false) }
  }
  return <article className="impact">
    <header><h2>{modes[r.args.mode]}影响报告</h2>
      <span>{r.args.mode === 'branch' && (r.args.strategy === 'direct' ? '两端直接比较' : '共同祖先比较')}</span>
    </header>
    <small>变更 {r.changes.length} 个文件 · 可能影响 {r.impacts.length} 个文件 · 回归候选 {r.recommendations.length} 条</small>
    <details><summary>比较依据 · {r.meta.start.slice(0, 10)} → {r.meta.end.slice(0, 10)}</summary>
      {r.meta.base && <p>选定基准 {r.meta.base}</p>}
      <p>实际起点 {r.meta.start}</p><p>终点 {r.meta.end}</p>
      {r.meta.index && <p>暂存区摘要 {r.meta.index}</p>}
      {r.meta.skipped && <p>两端未纳入：{Object.entries(r.meta.skipped).map(([k,v]) => k + ' ' + v).join(' · ') || '无'}</p>}
    </details>
    {Object.entries(r.meta.layers || {}).map(([key, paths]) => <details key={key}>
      <summary>{buckets[key]} · {paths.length}</summary>
      {paths.map(p => <section key={p}><p>{p}</p><Patch hunks={r.meta.layer_diffs?.[key]?.[p] || []} /></section>)}
    </details>)}
    <h3>变更事实</h3>
    {!r.changes.length && <p className="muted">纳入范围内没有净变化。</p>}
    {r.changes.map(c => <details key={c.path} open={r.changes.length === 1}>
      <summary>{kind[c.kind]} · {c.path}</summary>
      <small>{c.before?.slice(0,12) || '无'} → {c.after?.slice(0,12) || '无'} · {c.routes.map(x => x[0]).join(' · ')}</small>
      <Patch hunks={c.hunks} />
    </details>)}
    <details><summary>可能影响 · {r.impacts.length} 条静态路径（最多 4 层）</summary>
      {r.impacts.map(i => <p key={i.path}>{i.side === 'before' ? '变更前' : '变更后'} · {i.depth} 层 · {
        i.chain.map(e => e.from + ':' + e.line + ' ' + e.kind + ' ' + e.to).join(' ← ')}
        {i.routes.length > 0 && <small> · {i.routes.map(x => x[0]).join('、')}</small>}</p>)}
    </details>
    <details><summary>未解析边界 · {r.unknown_count} 项（含第三方引用，最多显示 200 项）</summary>
      {r.unknown.map(([p,n,v],i) => <p key={i}>{p}:{n} · {v}</p>)}
    </details>
    <header><h3>建议回归 · 已选 {selected.length} 条</h3>
      {r.active && !!r.recommendations.length && <button disabled={busy} onClick={() => void action(false)}>保存回归清单</button>}
    </header>
    {!r.recommendations.length && <p className="muted">没有匹配的历史用例，不能据此认定无需回归。</p>}
    {r.recommendations.map(c => <div className="candidate" key={c.id}>
      <input type="checkbox" aria-label={'选择 ' + c.number} checked={selected.includes(c.id)}
        disabled={!r.active || (!selected.includes(c.id) && c.outdated)} onChange={e => setSelected(
          e.target.checked ? [...selected, c.id] : selected.filter(x => x !== c.id))} />
      <div><a href={'#' + c.design} target="_blank" rel="noreferrer">{c.number} · {c.title}</a>
        <small>v{c.revision} · {c.confirmed ? '已确认' : '未确认'} · {c.outdated ? '修订已过期，需重新分析' : rank[c.level]}</small>
        <small>{c.reason} · {c.path}</small></div>
    </div>)}
    {notice && <p role="status" className="good">{notice}</p>}
    {!!r.gaps.length && <><h3>缺少明确关联 · {r.gaps.length} 个文件</h3>
      {r.gaps.map(p => <div className="gap" key={p}><span>{p}</span>
        {r.active && <button onClick={() => draft('请补充验证 ' + p + ' 的行为变化，重点核对修改前后的输入和预期结果。')}>起草补测需求</button>}
      </div>)}</>}
    <section className="aiNotes">
      <header><h3><i>auto_awesome</i> AI 影响解读</h3>
        {r.active && !!r.changes.length && <button disabled={!model || busy || !!running} onClick={() => void action(true)}>
          {running ? states[ai.state] : model ? '解读 · ' + model.name : '请先配置外部模型'}</button>}
      </header>
      {!ai && <p className="muted">仅完成本地分析。主动解读时才发送相关差异片段。</p>}
      {ai?.state === 'unlocking' && <p className="muted">请查看系统凭据授权弹窗。模型请求尚未发出，本地比较仍可使用。</p>}
      {ai?.error && <p className="error">{ai.error}</p>}
      {ai?.reply && <>
        <small>{ai.served} · {states[ai.state]} {ai.usage.total_tokens ? ' · ' + ai.usage.total_tokens + ' tokens' : ''}</small>
        <p>{ai.reply.summary}</p>
        <ul>{ai.reply.risks.map((risk, i) => <li key={i}>{risk}</li>)}</ul>
        {ai.reply.suggestions.map((tip, i) => <div key={i} className="gap"><span>{tip}</span>
          {r.active && <button onClick={() => draft(tip)}>起草补测需求</button>}</div>)}
      </>}
    </section>
    {error && <p role="alert" className="error">{error}</p>}
  </article>
}
