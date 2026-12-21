import { useEffect, useState } from 'react'
import { api, errorText, type Content, type Design, type TestCase, type Version } from './api'

function fields(version: Version): Content {
  const { title, precondition, steps } = version
  return { title, precondition, steps }
}

export function CaseFields({ value, editing, busy, onChange }: {
  value: Content; editing: boolean; busy: boolean; onChange: (value: Content) => void
}) {
  return <fieldset disabled={busy} className={editing ? 'editing' : ''}>
    <label>用例标题<input aria-label="用例标题" readOnly={!editing} value={value.title} maxLength={2000}
      onChange={e => onChange({ ...value, title: e.target.value })} /></label>
    <label>前置条件<textarea rows={2} readOnly={!editing} value={value.precondition} maxLength={2000}
      onChange={e => onChange({ ...value, precondition: e.target.value })} /></label>
    <div className="step headings"><span>#</span><span>操作步骤</span><span>预期结果</span></div>
    {value.steps.map((step, i) => <div key={i} className="step">
      <span>{i + 1}</span>
      {(['action', 'expected'] as const).map(key => <textarea key={key} rows={3}
        aria-label={`第 ${i + 1} 步${key === 'action' ? '操作' : '预期'}`}
        value={step[key]} readOnly={!editing} maxLength={2000}
        onChange={e => onChange({ ...value, steps: value.steps.map((s, n) =>
          n === i ? { ...s, [key]: e.target.value } : s) })} />)}
      {editing && <button className="icon" aria-label="移除步骤" disabled={value.steps.length === 1}
        onClick={() => onChange({ ...value, steps: value.steps.filter((_, n) => n !== i) })}><i>remove</i></button>}
    </div>)}
    {editing && <button disabled={value.steps.length >= 16} onClick={() => onChange({
      ...value, steps: [...value.steps, { action: '', expected: '' }],
    })}><i>add</i>添加步骤</button>}
  </fieldset>
}

function Revision({ item, designId, refresh, setEditing, mode, partial }: {
  item: TestCase; designId: string; refresh: () => Promise<void>; setEditing: (value: boolean) => void
  mode: Design['mode']; partial: boolean
}) {
  const newest = item.versions.at(-1)!
  const [revision, setRevision] = useState<number>()
  const current = item.versions.find(v => v.revision === revision) ?? newest
  const [draft, setDraft] = useState<Content>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const historical = current !== newest
  const value = draft ?? fields(current)
  const canSave = value.title.trim() && value.steps.every(s => s.action.trim() && s.expected.trim())

  async function save(confirm: boolean) {
    setBusy(true)
    setError('')
    try {
      await api('designs/' + designId + '/cases/' + item.id + '/revisions', {
        revision: current.revision, content: value, confirm,
      })
      await refresh()
      setRevision(undefined)
      setDraft(undefined)
      setEditing(false)
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  return <article className="caseEditor">
    <header>
      <select aria-label="查看用例修订" value={current.revision} disabled={busy || !!draft}
        onChange={e => setRevision(Number(e.target.value))}>
        {item.versions.map(v => <option key={v.revision} value={v.revision}>
          v{v.revision} · {v.revision === 1 ? (mode === 'imported' ? '导入原稿' : mode === 'delegated' ? 'nasus 自动纳入' : 'nasus 原稿') : v.confirmed ? '个人确认' : '已编辑'}
        </option>)}
      </select>
      {draft ? <span>未保存</span> : historical ? <span>历史版本 · 只读</span>
        : current.confirmed ? <span className="good">已确认</span> : <span>待复核</span>}
    </header>
    <small>{item.number}{item.source_row && ' · 表格第 ' + item.source_row + ' 行'}{item.requirement_ref && ' · ' + item.requirement_ref}</small>
    <CaseFields value={value} editing={!!draft} busy={busy} onChange={setDraft} />
    {error && <p className="error" role="alert">{error}</p>}
    {!partial && (!historical || draft) && <footer>
      {draft ? <>
        <button disabled={busy} onClick={() => { setDraft(undefined); setRevision(undefined); setEditing(false) }}>取消</button>
        <button disabled={busy || !canSave} onClick={() => void save(false)}>保存修改</button>
      </> : <button disabled={busy} onClick={() => {
        setRevision(current.revision)
        setDraft(fields(current))
        setEditing(true)
      }}><i>edit</i>编辑</button>}
      {(draft || !current.confirmed) && <button className="primary" disabled={busy || !canSave}
        onClick={() => void save(true)}><i>check</i>{draft ? '保存并确认' : '确认用例'}</button>}
    </footer>}
  </article>
}

export function Cases({ design, refresh, editing, setEditing }: {
  design: Design; refresh: () => Promise<void>; editing: boolean; setEditing: (value: boolean) => void
}) {
  const all = design.points.flatMap(p => p.cases)
  const [selected, setSelected] = useState(() => location.hash.split('/case/')[1] || all[0].id)
  const count = all.filter(c => c.versions.at(-1)?.confirmed).length
  const item = all.find(c => c.id === selected) ?? all[0]
  useEffect(() => {
    if (!editing) return
    function preventLoss(e: BeforeUnloadEvent) { e.preventDefault() }
    window.addEventListener('beforeunload', preventLoss)
    return () => window.removeEventListener('beforeunload', preventLoss)
  }, [editing])
  return <section className="results">
    <header><h2>测试用例</h2><span>{design.points.length} 个测试点 · 已确认 {count}/{all.length}</span></header>
    <div className="caseLayout">
      <nav aria-label="测试点与用例">{design.points.map(point => <section key={point.id}>
        <h3 title={point.criteria.map(i => design.criteria[i - 1]).join(' / ')}>{point.title}</h3>
        {point.cases.map(c => {
          const v = c.versions.at(-1)!
          return <button key={c.id} aria-pressed={c === item} disabled={editing && c !== item} onClick={() => setSelected(c.id)}>
            <i className={v.confirmed ? 'good' : ''}>{v.confirmed ? 'check_circle' : 'description'}</i>{v.title}
          </button>
        })}
      </section>)}</nav>
      <Revision key={item.id} item={item} designId={design.id} refresh={refresh} setEditing={setEditing}
        mode={design.mode} partial={!['ready', 'confirmed'].includes(design.status)} />
    </div>
  </section>
}
