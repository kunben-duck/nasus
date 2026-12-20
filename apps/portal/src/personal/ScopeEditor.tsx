import { useState } from 'react'
import type { Design, Scope } from './api'

export function ScopeEditor({ design, busy, model, submit, dirty, setDirty }: {
  design: Design; busy: boolean; model?: string; dirty: boolean; setDirty: (v: boolean) => void
  submit: (command: 'save_scope' | 'confirm_scope', points: Scope[]) => void
}) {
  const [points, setPoints] = useState(design.scope)
  const selected = points.filter(p => p.included)
  const covered = new Set(selected.flatMap(p => p.criteria))
  const invalid = points.some(p => !p.title.trim() || !p.criteria.length)
  function edit(i: number, changes: Partial<Scope>) {
    setPoints(points.map((p, index) => index === i ? { ...p, ...changes } : p))
    setDirty(true)
  }
  return <section className="scope">
    <header><h2>确认测试范围</h2><span>已选 {selected.length}/{points.length} · 覆盖 {covered.size}/{design.criteria.length} 条条件</span></header>
    <p className="muted">勾选要生成的测试点，可以修改标题及关联条件。每批最多生成 3 个测试点。</p>
    <fieldset disabled={busy}>
      {points.map((p, i) => <section key={i} className="scopePoint">
        <header>
          <input type="checkbox" aria-label={'选择测试点 ' + (i + 1)} checked={p.included}
            onChange={e => edit(i, { included: e.target.checked })} />
          <input aria-label={'测试点标题 ' + (i + 1)} value={p.title} maxLength={2000}
            onChange={e => edit(i, { title: e.target.value })} />
          <button className="icon" aria-label="删除测试点" disabled={points.length === 1}
            onClick={() => { setPoints(points.filter((_, n) => n !== i)); setDirty(true) }}><i>remove</i></button>
        </header>
        <details>
          <summary>关联条件：{p.criteria.join('、') || '请至少选择一项'}</summary>
          {design.criteria.map((text, j) => <label key={j}>
            <input type="checkbox" checked={p.criteria.includes(j + 1)} onChange={e =>
              edit(i, { criteria: e.target.checked ? [...p.criteria, j + 1] : p.criteria.filter(n => n !== j + 1) })} />
            {j + 1}. {text}</label>)}
        </details>
      </section>)}
      <button disabled={points.length >= 24} onClick={() => {
        setPoints([...points, { title: '', criteria: [], included: true }])
        setDirty(true)
      }}><i>add</i>新增测试点</button>
    </fieldset>
    {covered.size < design.criteria.length && <p className="error">本次不覆盖：{design.criteria.filter((_, i) => !covered.has(i + 1)).join('；')}</p>}
    <footer>
      <button disabled={invalid || busy || !dirty} onClick={() => submit('save_scope', points)}>保存范围草稿</button>
      <button className="primary" disabled={invalid || busy || !selected.length} onClick={() => submit('confirm_scope', points)}>
        确认并生成用例 · {model}</button>
    </footer>
  </section>
}
