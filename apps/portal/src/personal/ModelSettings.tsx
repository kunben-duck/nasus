import { useEffect, useRef, useState } from 'react'
import { api, errorText, type Model } from './api'
import { isLocalModel, modelSubmission, usesHttp } from './modelEndpoint'
import { UiCompatibility, UiSummary, type ProbeReport, type UiProfile } from './UiCompatibility'
import { useModelLogs } from './useModelLogs'
import { modelLabel, roleLabels, roles, type Capability, type ModelRoles, type RoleProps } from './tasks'

type Props = RoleProps & { saved: (value: ModelRoles) => void; refresh: () => Promise<void>; close: () => void }

function ModelFields() {
  const [local, setLocal] = useState(false)
  return <>
    <label>显示名称<input name="name" placeholder="例如：需求评审" maxLength={100} required /></label>
    <label>模型 URL<input name="url" type="url" placeholder="https://api.example.com/v1" required
      onChange={e => setLocal(isLocalModel(e.currentTarget.value))} /></label>
    <small role="status" className={local ? 'good' : 'muted'}>{local
      ? '本地模型 · 直连本机，不经过代理'
      : '本机支持 127.0.0.1、localhost 和 [::1]，可指定端口。例如 http://127.0.0.1:11434/v1'}</small>
    <label>模型名称<input name="model" required /></label>
    <label>API Key{local && '（可选）'}<input key={local ? 'local' : 'remote'} name="api_key"
      autoComplete="new-password" type="password" maxLength={2048} required={!local} /></label>
    <p className="muted">{local
      ? '服务无需认证时请留空，nasus 不会发送 API Key。'
      : '支持 OpenAI 兼容的基础地址或完整的 /chat/completions 地址。建议使用 HTTPS。HTTP 会明文传输 API Key 和请求内容。'}
      填写的密钥将在测试成功后存入系统凭据库。连接测试可能计费，网关明确拒绝 JSON 模式时会额外测试一次普通文本。</p>
  </>
}

export function ModelSettings({ models, config, saved, roleError, reloadRoles, refresh, close }: Props) {
  const openLogs = useModelLogs()
  const dialog = useRef<HTMLDialogElement>(null)
  const [adding, setAdding] = useState(false)
  const [busy, setBusy] = useState(false)
  const [testing, setTesting] = useState('')
  const [probe, setProbe] = useState('')
  const [profiles, setProfiles] = useState<Record<string, UiProfile>>({})
  const [reports, setReports] = useState<Record<string, ProbeReport>>({})
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const active = models.find(m => m.active)
  useEffect(() => {
    dialog.current?.showModal()
    // Read only the local capability cache. Opening settings never runs an inference.
    let ignore = false
    api<Record<string, UiProfile>>('models/ui-compatibility').then(data => {
      if (!ignore) setProfiles(current => ({ ...data, ...current }))
    }).catch(() => { /* Optional details must not block configuration. */ })
    return () => { ignore = true }
  }, [])

  async function perform(operation: () => Promise<void>) {
    if (busy) return
    setError('')
    setNotice('')
    setBusy(true)
    try {
      await operation()
    } catch (reason) {
      setError(errorText(reason))
    } finally {
      setTesting('')
      setBusy(false)
    }
  }

  function save(path: string, data: object) {
    return perform(async () => {
      await api(path, data)
      await refresh()
      setAdding(false)
    })
  }

  function saveModel(form: HTMLFormElement) {
    if (busy) return
    const data = modelSubmission(new FormData(form), message => window.confirm(message))
    if (data) void save('models', data)
  }

  function saveRoles(form: HTMLFormElement) {
    const data = new FormData(form)
    void perform(async () => {
      const next = await api<ModelRoles>('model-roles', {
        controller: data.get('controller') || null, analyst: data.get('analyst') || null,
        generator: data.get('generator') || null,
      }, crypto.randomUUID(), 'PUT')
      saved(next)
      await refresh()
      setNotice('模型角色已保存。')
    })
  }

  function checkUi(model: Model, image: boolean) {
    setTesting('ui/' + model.id)
    void perform(async () => {
      const result = await api<ProbeReport>('models/' + model.id + '/ui-compatibility', { confirm: true, image })
      setProfiles(current => ({ ...current, [model.id]: result.profile }))
      setReports(current => ({ ...current, [model.id]: result }))
    })
  }

  function testTools(model: Model) {
    if (!config || !window.confirm('测试「' + model.name + '」的工具调用能力需要调用模型两次，可能产生费用。继续吗？')) return
    setTesting(model.id)
    void perform(async () => {
      const result = await api<Capability>('models/' + model.id + '/capabilities', {})
      saved({ ...config, capabilities: { ...config.capabilities, [model.id]: result } })
    })
  }

  return <dialog className="modelSettings" ref={dialog} onClose={close} aria-label="模型设置" onCancel={e => { if (busy) e.preventDefault() }}>
    <header>
      <h2>{adding ? '添加模型' : '模型设置'}</h2>
      <button type="button" aria-haspopup="dialog" onClick={() => openLogs(adding ? { source: 'connect' } : {})}>模型日志</button>
      <button className="icon" aria-label="关闭" disabled={busy} onClick={close}><i>close</i></button>
    </header>
    {adding ? <form autoComplete="off" onSubmit={e => {
      e.preventDefault()
      saveModel(e.currentTarget)
    }}>
      <ModelFields />
      <footer>
        <button type="button" disabled={busy} onClick={() => { setAdding(false); setError('') }}>返回</button>
        <button className="primary" disabled={busy}>{busy ? '正在测试…' : '测试并保存'}</button>
      </footer>
    </form> : <>
      <p className="muted">启用的模型是全局默认。工具调用测试会调用模型两次，可能计费。未配置时仍能保存需求和编辑已有用例。</p>
      {!models.length && <p>尚未配置模型</p>}
      {models.map(m => {
        const capability = config?.capabilities[m.id]
        const label = modelLabel(m, models)
        return <section className="modelRow" key={m.id} aria-label={label}>
          <div><strong>{label}</strong><small>{label === m.name && m.model + ' · '}{m.url}</small>
            {isLocalModel(m.url) && <small className="good">本地模型 · 本机直连</small>}
            {usesHttp(m.url) && <small className="unsupported">HTTP 明文传输</small>}
            {capability ? <small role="status" className={capability.tools ? 'good' : 'unsupported'}>
              {capability.tools ? '支持工具调用' : '工具调用未通过'} · {capability.message}</small>
              : <small>工具调用未测试</small>}
            <UiSummary profile={profiles[m.id]} />
          </div>
          <div className="modelActions">
            {m.active ? <span className="good">已启用</span> : <button disabled={busy}
              onClick={() => void save('models/' + m.id + '/activate', {})}>启用</button>}
            <button disabled={busy || !config} onClick={() => testTools(m)}>
              {testing === m.id ? '测试中…' : '测试工具调用 · 2 次'}</button>
            <button disabled={busy} type="button" aria-expanded={probe === m.id}
              onClick={() => setProbe(probe === m.id ? '' : m.id)}>UI 兼容性自检</button>
          </div>
          {probe === m.id && <UiCompatibility modelId={m.id} disabled={busy} testing={testing === 'ui/' + m.id}
            report={reports[m.id]} check={image => checkUi(m, image)} />}
        </section>
      })}
      <footer><button disabled={busy} onClick={() => { setAdding(true); setError(''); setNotice('') }}>
        <i>add</i>添加模型</button></footer>
      {roleError && <div className="error" role="alert">{roleError}<button onClick={reloadRoles}>重新读取模型设置</button></div>}
      {config && <form className="roleSettings" onChange={() => setNotice('')} onSubmit={e => {
        e.preventDefault()
        saveRoles(e.currentTarget)
      }}>
        <h3>模型角色</h3>
        <p className="muted">主控模型和分析模型需通过工具调用测试。生成模型用于用例设计。修改设置只影响新对话，已有对话沿用原来的模型。</p>
        <fieldset disabled={busy}>
          {roles.map(role => <label key={role}>{roleLabels[role]}模型
            <select name={role} aria-label={roleLabels[role] + '模型'} defaultValue={config[role] ?? ''}>
              <option value="">跟随启用{active && ' · ' + modelLabel(active, models)}</option>
              {models.map(m => <option key={m.id} value={m.id}>{modelLabel(m, models, true)}</option>)}
            </select>
          </label>)}
        </fieldset>
        <footer>{notice && <span className="good" role="status">{notice}</span>}
          <button className="primary" disabled={busy}>保存模型角色</button></footer>
      </form>}
    </>}
    {error && <p className="error" role="alert">{error}</p>}
  </dialog>
}
