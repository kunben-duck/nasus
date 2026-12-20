import { useEffect, useRef, useState } from 'react'
import { api, errorText } from './api'
import { Compare } from './CodePanel'
import { localTime, modes, type Profile, type Root } from './code'
import type { Comparison } from './tasks'

function RangePicker({ root, choose }: { root: Root; choose: (scope: Comparison) => void }) {
  const [profile, setProfile] = useState<Profile>()
  const [error, setError] = useState('')
  useEffect(() => {
    let disposed = false
    api<Profile>('code/' + root.id).then(value => {
      if (!disposed) setProfile(value)
    }).catch(e => { if (!disposed) setError(errorText(e)) })
    return () => { disposed = true }
  }, [root.id])
  if (error) return <p className="error" role="alert">{error}</p>
  if (!profile) return <p role="status">正在读取可选版本…</p>
  return <Compare profile={profile} root={root} choose={({ root_id, mode, base, target, strategy }) =>
    choose({ root_id, kind: mode, base, target, direct: strategy === 'direct' })} />
}

export function TaskComparison({ project, initial, choose, close, showCode }: {
  project: string; initial?: Comparison; choose: (scope: Comparison) => void; close: () => void; showCode: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [roots, setRoots] = useState<Root[]>()
  const [id, setId] = useState(initial?.root_id)
  const [error, setError] = useState('')
  useEffect(() => {
    dialog.current?.showModal()
    let disposed = false
    api<Root[]>('code?project=' + encodeURIComponent(project)).then(all => {
      if (!disposed) setRoots(all.filter(r => r.active))
    }).catch(e => { if (!disposed) setError(errorText(e)) })
    return () => { disposed = true }
  }, [project])
  const root = roots?.find(r => r.id === id) ?? roots?.[0]
  const reports = root?.reports.filter(r => r.state === 'done') ?? []
  return <dialog ref={dialog} className="codePanel taskComparison" aria-label="比较范围" onClose={close}>
    <header><h2>比较范围 · {project}</h2>
      <button className="icon" aria-label="关闭" onClick={close}><i>close</i></button></header>
    {error ? <p role="alert" className="error">{error}</p> : !roots ? <p role="status">正在读取代码目录…</p>
      : !root ? <p>此项目还没有已授权的代码目录。</p> : <>
        <select aria-label="代码目录" value={root.id} onChange={e => setId(e.target.value)}>
          {roots.map(r => <option key={r.id} value={r.id}>{r.path}</option>)}
        </select>
        {!!reports.length && <section>
          <h3>复用历史报告</h3>
          <small>同一份报告可用于多个任务，不重新比较代码。</small>
          <select aria-label="选择历史报告" value="" onChange={e => choose({ root_id: root.id, report_id: e.target.value })}>
            <option disabled value="">选择已完成的报告</option>
            {reports.map(r => <option key={r.id} value={r.id}>{localTime(r.created)} · {modes[r.args.mode]} · {r.id.slice(0, 8)}</option>)}
          </select>
        </section>}
        {root.error ? <p className="error" role="alert">{root.error}</p> : root.current_id
          ? <RangePicker key={root.id} root={root} choose={choose} /> : <p>目录正在扫描，完成后请重新选择。</p>}
      </>}
    <footer><button onClick={showCode}><i aria-hidden="true">account_tree</i>前往代码与回归</button></footer>
  </dialog>
}
