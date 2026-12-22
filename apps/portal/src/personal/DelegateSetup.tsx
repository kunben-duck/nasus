import { useCallback, useEffect, useRef, useState } from 'react'
import { api, errorText, pending, type Design, type Summary } from './api'
import type { RoleProps } from './tasks'
import { cyclePath } from './cycles'
import { changeAddress, fromDefaults, requestFor, type ProjectDefaults } from './delegation'
import { EnvironmentFields } from './CycleSetup'
import { ExploreOptions } from './ExploreOptions'
import { LoginOption } from './LoginPanel'
import { loginReady, type LoginChoice } from './cycleLogin'
import './cycle-setup.css'

export type DelegateProps = RoleProps & {
  designs: Summary[]; settings: () => void
  importDocument: () => void
}

type Setup = DelegateProps & {
  projectId: string; project: string; initialId: string; cancel: () => void; done: (id: string) => void
}

export function DelegateSetup(props: Setup) {
  const [defaults, load] = useState<ProjectDefaults>()
  const [error, fail] = useState('')
  const [refresh, retry] = useState(0)
  const path = cyclePath(props.projectId)
  useEffect(() => {
    let disposed = false
    api<ProjectDefaults>(path + '/delegate-defaults')
      .then(value => { if (!disposed) load(value) })
      .catch(e => { if (!disposed) fail(errorText(e)) })
    return () => { disposed = true }
  }, [path, refresh])

  if (!defaults) return <div className="cyEmpty">
    {error ? <>
      <p role="alert" className="cyWarn">{error}</p>
      <button onClick={() => { fail(''); retry(n => n + 1) }}>重新读取项目设置</button>
    </> : <p role="status">正在读取项目设置…</p>}
    <button onClick={props.cancel}>取消</button>
  </div>
  return <DelegateForm {...props} defaults={defaults} />
}

function DelegateForm({ projectId, project, initialId, designs, models, config, roleError, reloadRoles,
  settings, importDocument, cancel, done, defaults }:
  Setup & { defaults: ProjectDefaults }) {
  const [selection, select] = useState(() => ({ id: initialId, revision: designs.find(d => d.id === initialId)?.revision }))
  const [data, set] = useState(() => fromDefaults(defaults))
  const [error, warn] = useState('')
  const [busy, block] = useState(false)
  const pendingRequest = useRef(false)
  const keys = useRef(new Map<string, string>())
  const design = designs.find(d => d.id === selection.id && d.revision === selection.revision)
  const { target, url, allow_writes, include_code, model_planning, remember } = data
  const active = models.find(m => m.active)
  const analyst = models.find(m => m.id === (config?.analyst ?? active?.id))
  const generator = models.find(m => m.id === (config?.generator ?? active?.id))
  const authenticated = loginReady(data.login, projectId, url)
  const ready = design && !pending(design.status) && url.trim() && config && analyst && generator && authenticated
  const changeLogin = useCallback((login: LoginChoice) => {
    set(previous => ({ ...previous, login, allow_writes: false, visual_assist: false }))
    warn('')
  }, [])
  const usingDefaults = defaults.url && defaults.url === url

  async function start() {
    if (!design || !ready || pendingRequest.current) return
    pendingRequest.current = true
    block(true)
    warn('')
    try {
      const body = requestFor(projectId, design, data)
      const fingerprint = JSON.stringify(body)
      const key = keys.current.get(fingerprint) ?? crypto.randomUUID()
      keys.current.set(fingerprint, key)
      const result = await api<{ id: string }>(cyclePath(projectId) + '/delegate', body, key)
      done(result.id)
    } catch (e) {
      warn(errorText(e) + (e instanceof TypeError ? ' 请求可能已送达。请先查看周期列表，原样再次提交会沿用相同请求标识。' : ''))
    } finally {
      pendingRequest.current = false
      block(false)
    }
  }

  return <fieldset className="cycleSetup delegateSetup" disabled={busy}>
    <div className="csHead">
      <div><h2>交给 nasus 全程测试</h2>
        <small>{project} · 需求评估、测试设计、执行、缺陷和报告将由 nasus 连续推进。</small></div>
      <button type="button" onClick={cancel}>取消</button>
    </div>
    <section className="csBlock">
      <div className="csLine">
        <label className="csGrow">测试需求<select aria-label="测试需求" value={design?.id ?? ''}
          onChange={e => {
            const id = e.target.value
            select({ id, revision: designs.find(d => d.id === id)?.revision })
            set({ ...data, allow_writes: false, visual_assist: false })
            warn('')
          }}>
          <option value="">请选择已保存的需求</option>
          {designs.map(d => <option value={d.id} key={d.id} disabled={pending(d.status)}>
            {d.title} · v{d.revision}
          </option>)}
        </select></label>
        <button type="button" onClick={importDocument}><i aria-hidden="true">upload_file</i>新增需求</button>
      </div>
      {design && <Requirement key={design.id + design.revision} design={design} />}
      {selection.id && !design && <p className="cyWarn">该需求版本已失效，请重新选择本项目的需求。</p>}
      {!designs.length && <p>本项目还没有可用需求。请先新增需求，粘贴正文或上传文件。</p>}
      <label>被测系统地址<input type="url" value={url} autoComplete="off" maxLength={2048}
        placeholder="https://qa.example.com/app#/orders" aria-required="true"
        onChange={e => { set(changeAddress(data, e.target.value)); warn('') }} /></label>
      <small>{usingDefaults && '已带入项目默认设置。'}请使用同源测试环境的最终入口，勿包含账号、密码或令牌。</small>
      <ExploreOptions options={data} change={options => set({ ...data, ...options })} />
      <LoginOption projectId={projectId} url={url} value={data.login} onChange={changeLogin} />
      <label className="csCheck"><input type="checkbox" checked={allow_writes} disabled={!authenticated}
        onChange={e => set({ ...data, allow_writes: e.target.checked })} />
        允许同源写入和删除，仅本次任务及其回归有效</label>
      <label className="csCheck"><input type="checkbox" checked={target.auto_bug}
        onChange={e => set({ ...data, target: { ...target, auto_bug: e.target.checked } })} />
        断言失败时自动创建本地缺陷单</label>
      <details>
        <summary>更多设置</summary>
        <EnvironmentFields target={target} set={target => set({ ...data, target })} automatic delegated />
        <label className="csCheck"><input type="checkbox" checked={include_code}
          onChange={e => set({ ...data, include_code: e.target.checked })} />
          引用本项目已授权的代码分析摘要，辅助评估变更影响</label>
        <label className="csCheck"><input type="checkbox" checked={model_planning}
          onChange={e => set({ ...data, model_planning: e.target.checked })} />
          本机无法完整解析页面操作时，允许分析模型辅助理解用例</label>
      </details>
      <label className="csCheck"><input type="checkbox" checked={remember}
        onChange={e => set({ ...data, remember: e.target.checked })} />
        保存为项目默认设置，写入和模型辅助选路需重新授权</label>
      {!remember && defaults.url && <p className="cyHint">启动本次任务时将清除此项目的默认设置。</p>}
      <div className="csPrivacy">
        <div className="cyLine">
          <strong>授权范围 · 仅此需求</strong>
          <button type="button" className="cyLink cyPush" onClick={settings}>
            <i aria-hidden="true">tune</i>模型设置</button>
        </div>
        {!config ? <p>{roleError ? <>{roleError} <button type="button" onClick={reloadRoles}>重新读取模型</button></> : '正在读取模型配置…'}</p>
          : analyst && generator
          ? <p>分析 · {analyst.name} · 用例生成 · {generator.name}</p>
          : <p className="csWarn">请先在模型设置中添加并启用支持 JSON 输出的模型。</p>}
        <p>将向所选外部模型发送需求、补充说明和相关已确认用例{include_code && '，含项目代码分析摘要'}。</p>
        <p>nasus 会核对验收条件的含义，发现偏差时会自主纠错，必要时回退到可核验的原文。业务信息缺失或规则冲突时会请你确认。</p>
        <p>测试准备阶段最多自动修正两轮。复核和修正可能产生额外模型费用。模型调用超时或结果未知时不会自动重发。</p>
        {data.visual_assist && <p>本次任务及其回归已允许模型根据控件布局辅助选路。</p>}
        <p>nasus 将自动纳入复核通过的用例（最多 50 条），使用隔离浏览器或按需求中明确的接口执行测试，并在本机保存证据与截图。最终准出由你签署。</p>
        {data.login !== 'off' && <p>{authenticated
          ? '授权后，nasus 会使用已确认的登录执行同源页面操作、接口用例和构建检查。'
          : '请先在上方完成统一认证。'}</p>}
        <p className={allow_writes ? 'csWarn' : ''}>{allow_writes
          ? '已允许修改和删除数据，补测或回归可能再次写入。请使用隔离数据。'
          : '只执行只读请求。涉及写入的步骤会受阻。'}</p>
        <p>{target.auto_regress ? '等待修复期间将轮询构建，发现新版本后自动回归。'
          : '未开启自动回归。可在更多设置中配置构建检查路径，也可在修复后手动发起回归。'}</p>
        {(target.parallel_review || model_planning) && <p>已开启额外模型调用
          {target.parallel_review && ' · 失败归因和回归覆盖'}{model_planning && ' · 浏览器用例理解'}</p>}
      </div>
      {error && <p className="csWarn" role="alert">{error}</p>}
      <div className="csTools">
        <button className="primary" type="button" disabled={!ready} onClick={() => void start()}>
          {busy ? '正在提交…' : '授权并开始全程测试'}</button>
      </div>
    </section>
  </fieldset>
}

function Requirement({ design }: { design: Summary }) {
  const [item, loaded] = useState<Design>()
  const [error, failed] = useState('')
  useEffect(() => {
    let disposed = false
    api<Design>('designs/' + encodeURIComponent(design.id)).then(value => {
      if (disposed) return
      if (value.project_id !== design.project_id || value.revision !== design.revision) failed('需求已更新，请刷新。')
      else loaded(value)
    }).catch(e => { if (!disposed) failed(errorText(e)) })
    return () => { disposed = true }
  }, [design.id, design.project_id, design.revision])
  return <details className="csOriginal">
    <summary>查看需求原文 · v{design.revision}</summary>
    <p>{error || item?.requirement || '读取中…'}</p>
    {item?.dialogue.filter(row => row.answer).map((row, i) =>
      <p key={i}>{row.questions.join(' ')} → {row.answer}</p>)}
  </details>
}
