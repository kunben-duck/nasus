import { useEffect, useRef, useState } from 'react'
import { api, download, errorText, type Content, type Design, type Summary } from './api'
import { CaseFields } from './Cases'
import { caseLink, type TaskDecision, type TaskDraft } from './tasks'

const labels = { draft: '待确认', confirmed: '已确认', rejected: '已拒绝' }

function Differences({ before, after, latest = false }: { before: Content; after: Content; latest?: boolean }) {
  const fields = [['用例标题', before.title, after.title], ['前置条件', before.precondition, after.precondition]]
  for (let i = 0; i < Math.max(before.steps.length, after.steps.length); i++) {
    fields.push(['操作 ' + (i + 1), before.steps[i]?.action, after.steps[i]?.action],
      ['预期 ' + (i + 1), before.steps[i]?.expected, after.steps[i]?.expected])
  }
  const changed = fields.filter(([, from, to]) => from !== to)
  if (!changed.length) return <p className="muted">与{latest ? '最新' : '原'}版本内容一致。</p>
  return <table className="draftDiff">
    <thead><tr><th>差异</th><th>{latest ? '库中最新版' : '原版本'}</th><th>建议版本</th></tr></thead>
    <tbody>{changed.map(([name, from, to]) => <tr key={name}>
      <th>{name}</th><td>{from || '无'}</td><td>{to || '无'}</td>
    </tr>)}</tbody>
  </table>
}

function CurrentCase({ item, designs }: { item: TaskDraft; designs: Summary[] }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const current = item.conflict
  if (!current) return null
  async function locate() {
    const address = location.href
    setBusy(true)
    setError('')
    try {
      // Older task drafts only identify the case. Resolve on demand, within its own project.
      for (const d of designs) {
        const record = await api<Design>('designs/' + d.id)
        if (address !== location.href) return
        if (record.points.some(p => p.cases.some(c => c.id === item.case_id))) {
          location.hash = caseLink(d.id, item.case_id)
          return
        }
      }
      setError('未在当前项目中找到该用例，请刷新任务。')
    } catch (e) { setError(errorText(e)) } finally { setBusy(false) }
  }
  return <section className="changeWarning">
    <p role="alert">原用例已有新版本，不能直接确认。请核对差异后重新提出修订。</p>
    {item.design_id ? <a href={caseLink(item.design_id, item.case_id)}>查看当前用例</a> :
      item.case_id && <button disabled={busy} onClick={() => void locate()}>{busy ? '正在定位…' : '查看当前用例'}</button>}
    {error && <p role="alert" className="error">{error}</p>}
    <details><summary>库中最新内容 · {current.title}</summary>
      <p>前置条件：{current.precondition || '无'}</p>
      <ol>{current.steps.map((s, i) => <li key={i}>{s.action} · 预期：{s.expected}</li>)}</ol>
    </details>
  </section>
}

function Published({ id, caseId }: { id: string; caseId?: string }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function exportCases() {
    setError('')
    setBusy(true)
    try {
      const design = await api<Design>('designs/' + id)
      await download(design, 'cases.xlsx')
    } catch (e) { setError(errorText(e)) } finally { setBusy(false) }
  }
  return <>
    <footer><a href={caseLink(id, caseId)}>查看已保存的需求与用例</a>
      <button disabled={busy} onClick={() => void exportCases()}><i aria-hidden="true">download</i>导出该需求用例 · Excel</button>
    </footer>
    {error && <p role="alert" className="error">{error}</p>}
  </>
}

export function TaskDrafts({ drafts, designs, disabled, submit, setDirty }: {
  drafts: TaskDraft[]; designs: Summary[]; disabled: boolean; submit: (decision: TaskDecision) => Promise<boolean>
  setDirty: (changed: boolean) => void
}) {
  const review = useRef<HTMLElement>(null)
  const [linkedId] = useState(() => location.hash.match(/^#task\/[^/]+\/draft\/([^/]+)$/)?.[1])
  const [id, setId] = useState(() => (drafts.find(d => d.id === linkedId)
    ?? drafts.find(d => d.status === 'draft') ?? drafts[0]).id)
  useEffect(() => {
    if (linkedId) review.current?.scrollIntoView({ block: 'start' })
  }, [linkedId])
  const item = drafts.find(d => d.id === id) ?? drafts[0]
  const [edit, setEdit] = useState<Content>()
  const [saved, setSaved] = useState(false)
  const value = edit ?? item.content
  const valid = value.title.trim() && value.steps.length && value.steps.every(s => s.action.trim() && s.expected.trim())
  const pending = drafts.filter(d => d.status === 'draft').length
  function close() {
    setEdit(undefined)
    setDirty(false)
  }
  return <section className="deliveryItem draftReview" ref={review}>
    <header><h3>用例复核</h3><span>待确认 {pending}/{drafts.length}</span></header>
    {linkedId && !drafts.some(d => d.id === linkedId) &&
      <p className="changeWarning" role="status">未找到链接中的草稿，请重新选择。</p>}
    <select aria-label="选择用例草稿" value={item.id} disabled={!!edit}
      onChange={e => { setId(e.target.value); setSaved(false) }}>
      {drafts.map((d, i) => <option value={d.id} key={d.id}>
        {i + 1}. {labels[d.status]} · {d.original ? '修订' : '新增'} · {d.content.title}
      </option>)}
    </select>
    <p><strong>{item.point}</strong>{item.case_id && <small title={item.case_id}> · 用例 {item.case_id.slice(0, 8)}
      {item.revision && ' v' + item.revision}</small>}</p>
    <p className="evidence">依据：{item.source}</p>
    {item.outdated && <p className="changeWarning">历史修订，当前用例已变化。请重新核对需求。</p>}
    {!edit && !!item.issues?.length && <ul className="changeWarning">{item.issues.map(issue => <li key={issue}>{issue}</li>)}</ul>}
    {!edit && item.grouped && <button disabled={disabled} onClick={() => {
      setEdit(item.grouped)
      setSaved(false)
      setDirty(true)
    }}>预览合并回读步骤</button>}
    {!!item.history?.length && <details>
      <summary>对比初始草稿 · 已保存 {item.history.length} 次修改</summary>
      <Differences before={item.history[0]} after={value} />
    </details>}
    {edit && item.grouped && <Differences before={item.content} after={edit} />}
    {item.reason && <p>建议理由：{item.reason}</p>}
    {item.conflict && <CurrentCase key={item.id} item={item} designs={designs} />}
    {item.original && <Differences before={item.original} after={value} />}
    {item.conflict && <Differences before={item.conflict} after={value} latest />}
    {edit ? <CaseFields value={edit} editing busy={disabled} onChange={setEdit} /> : <div className="casePreview">
      <h3>{value.title}</h3>
      <p>前置条件：{value.precondition || '无'}</p>
      <ol>{value.steps.map((step, i) => <li key={i}>{step.action}<p>预期：{step.expected}</p></li>)}</ol>
    </div>}
    {item.status === 'draft' ? <>
      <p className="muted">{edit ? '保存后会同步更新用例库中的待复核草稿。' :
        item.original ? '确认后会为历史用例新增修订，保留原版本。' : '确认后，这条用例会成为项目的已确认版本。'}</p>
      {saved && <p className="good" role="status">草稿已保存，尚未确认。</p>}
      <footer>{edit ? <>
        <button disabled={disabled} onClick={close}>取消编辑</button>
        <button className="primary" disabled={disabled || !valid} onClick={async () => {
          if (await submit({ action: 'edit', target: item.id, content: edit })) {
            close()
            setSaved(true)
          }
        }}>保存草稿</button>
      </> : <>
        <button disabled={disabled} onClick={() => void submit({ action: 'reject', target: item.id })}>拒绝草稿</button>
        <button disabled={disabled} onClick={() => {
          setEdit(item.content)
          setSaved(false)
          setDirty(true)
        }}>编辑草稿</button>
        <button className="primary" disabled={disabled || !!item.conflict}
          onClick={() => void submit({ action: 'confirm', target: item.id })}>
          {item.original ? '确认修订' : '确认入库'}</button>
      </>}</footer>
    </> : <p className={item.status === 'confirmed' ? 'good' : 'muted'}>{labels[item.status]}</p>}
    {item.status === 'confirmed' && item.design_id && <Published key={item.design_id} id={item.design_id} caseId={item.case_id} />}
  </section>
}
