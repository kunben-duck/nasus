import { useEffect, useRef, useState } from 'react'
import { api, errorText } from './api'

export function ProjectDialog({ close, created }: { close: () => void; created: (name: string) => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => { dialog.current?.showModal() }, [])

  async function create() {
    if (busy || !name.trim()) return
    setBusy(true)
    try {
      const project = await api<{ name: string }>('projects', { name: name.trim() })
      created(project.name)
    } catch (e) { setBusy(false); setError(errorText(e)) }
  }

  return <dialog ref={dialog} aria-label="新建项目" className="projectDialog"
    onClose={close} onCancel={e => { if (busy) e.preventDefault() }}>
    <form onSubmit={e => { e.preventDefault(); void create() }}>
      <h2>新建项目</h2>
      <label>项目名称<input maxLength={80} value={name} disabled={busy} onChange={e => setName(e.target.value)} /></label>
      <p className="muted">每个项目独立保存对话和资料。填写已有名称可切换至该项目。</p>
      {error && <p role="alert" className="error">{error}</p>}
      <footer>
        <button type="button" disabled={busy} onClick={close}>取消</button>
        <button className="primary" disabled={!name.trim() || busy}>进入项目</button>
      </footer>
    </form>
  </dialog>
}
