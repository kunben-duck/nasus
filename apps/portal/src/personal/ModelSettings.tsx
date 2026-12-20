import { useEffect, useRef, useState } from 'react'
import { api, errorText, type Model } from './api'

export function ModelSettings({ models, refresh, close }: {
  models: Model[]; refresh: () => Promise<void>; close: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [adding, setAdding] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => { dialog.current?.showModal() }, [])

  async function save(path: string, data: object) {
    setError('')
    setBusy(true)
    try {
      await api(path, data)
      await refresh()
      setAdding(false)
    } catch (reason) {
      setError(errorText(reason))
    } finally {
      setBusy(false)
    }
  }

  return <dialog ref={dialog} onClose={close} aria-label="模型设置" onCancel={e => { if (busy) e.preventDefault() }}>
    <header>
      <h2>{adding ? '添加外部模型' : '模型设置'}</h2>
      <button className="icon" aria-label="关闭" disabled={busy} onClick={close}><i>close</i></button>
    </header>
    {adding ? <form autoComplete="off" onSubmit={e => {
      e.preventDefault()
      void save('models', Object.fromEntries(new FormData(e.currentTarget)))
    }}>
      <label>显示名称<input name="name" placeholder="例如：需求评审" maxLength={100} required /></label>
      <label>外部模型 URL<input name="url" type="url" placeholder="https://api.example.com/v1" required /></label>
      <label>模型名称<input name="model" required /></label>
      <label>API Key<input name="api_key" autoComplete="new-password" type="password" required /></label>
      <p className="muted">支持 OpenAI 兼容的 HTTPS 接口。将发送一次 JSON 测试请求，成功后密钥保存在系统凭据库。</p>
      <footer>
        <button type="button" disabled={busy} onClick={() => { setAdding(false); setError('') }}>返回</button>
        <button className="primary" disabled={busy}>{busy ? '正在测试…' : '测试并保存'}</button>
      </footer>
    </form> : <>
      <p className="muted">仅在测试连接或发起生成时访问外部模型。未配置时也能保存需求和编辑已有用例。</p>
      {!models.length && <p>尚未配置外部模型</p>}
      {models.map(m => <div className="modelRow" key={m.id}>
        <div><strong>{m.name}</strong><small>{m.model} · {m.url}</small></div>
        {m.active ? <span className="good">已启用</span> : <button disabled={busy}
          onClick={() => void save('models/' + m.id + '/activate', {})}>启用</button>}
      </div>)}
      <footer><button className="primary" disabled={busy} onClick={() => setAdding(true)}><i>add</i>添加模型</button></footer>
    </>}
    {error && <p className="error" role="alert">{error}</p>}
  </dialog>
}
