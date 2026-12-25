import { useCallback, useEffect, useRef, useState } from 'react'
import { api, errorText, pending, type Design, type Summary } from './api'
import { uiController, type RoleProps } from './tasks'
import { UiAgentOption } from './UiAgentOption'
import { cyclePath, uiImageGrant } from './cycles'
import { batchLimit, batchRequest, planError, planItem, priorities, type BatchRequirement, type RequirementRef } from './batchPlan'
import { changeAddress, fromDefaults, noUiConsent, requestFor, uiConsent, uiControllerChanged, withProjectSkills,
  type ChatOrigin, type ProjectDefaults } from './delegation'
import { useProjectSkills } from './useProjectSkills'
import { EnvironmentFields } from './CycleSetup'
import { LoginOption } from './LoginPanel'
import { PageNetworkNotice } from './BrowserOrigins'
import { loginReady, type LoginChoice } from './cycleLogin'
import './cycle-setup.css'

export type DelegateProps = RoleProps & {
  designs: Summary[]; settings: () => void
  importDocument: () => void
}

type Setup = Omit<DelegateProps, 'importDocument'> & {
  projectId: string; project: string; cancel: () => void; done: (id: string) => void
} & ({ chat: ChatOrigin; initialId?: never; batch?: never; importDocument?: never; reconcile: () => void }
  | { chat?: never; initialId: string; batch?: RequirementRef[]; importDocument: () => void; reconcile?: never })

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

function DelegateForm({ projectId, project, initialId, batch, chat, reconcile, designs, models, config, roleError, reloadRoles,
  settings, importDocument, cancel, done, defaults }:
  Setup & { defaults: ProjectDefaults }) {
  const [selection, select] = useState(() => chat
    ? { id: chat.proposal.design_id, revision: chat.proposal.design_revision }
    : { id: initialId, revision: designs.find(d => d.id === initialId)?.revision })
  const [rows, plan] = useState(() => (chat?.proposal.requirements ?? batch)?.map(planItem))
  const [options, set] = useState(() => fromDefaults(defaults))
  const catalog = useProjectSkills(projectId)
  const { data, off, disabled } = withProjectSkills(options, catalog.skills)
  const [error, warn] = useState('')
  const [busy, block] = useState(false)
  const pendingRequest = useRef(false)
  const keys = useRef(new Map<string, string>())
  const design = designs.find(d => d.id === selection.id && d.revision === selection.revision)
  const members = rows?.map(r => designs.find(d => d.id === r.design_id && d.revision === r.design_revision &&
    d.project_id === projectId && d.mode !== 'imported' && d.mode !== 'delegated' && !pending(d.status)))
  const invalid = rows && planError(rows)
  const selected = rows ? !invalid && members?.every(Boolean) : design && !pending(design.status)
  const { target, url, allow_writes, include_code, model_planning, remember } = data
  const active = models.find(m => m.active)
  const analyst = models.find(m => m.id === (config?.analyst ?? active?.id))
  const generator = models.find(m => m.id === (config?.generator ?? active?.id))
  const controller = uiController(models, config)
  if (uiControllerChanged(options, controller?.id, models)) {
    set({ ...options, ...noUiConsent })
    warn('主控或视觉模型已变更，已取消本次 UI 执行授权。请核对后重新勾选。')
  }
  const authenticated = loginReady(data.login, projectId, url)
  const noExecutor = off.has('ui-automation') && off.has('api-testing')
  const ready = !catalog.loading && !catalog.error && !noExecutor && selected && url.trim() && config && analyst && generator && authenticated && (!data.ui_agent || controller)
  const changeLogin = useCallback((login: LoginChoice) => {
    set(previous => ({ ...previous, login, allow_writes: false, ...noUiConsent }))
    warn('')
  }, [])
  const usingDefaults = defaults.url && defaults.url === url

  async function start() {
    if (!ready || pendingRequest.current) return
    pendingRequest.current = true
    block(true)
    warn('')
    try {
      const body = rows ? batchRequest(projectId, designs, rows, data, chat) : requestFor(projectId, design!, data, chat)
      const fingerprint = JSON.stringify(body)
      const key = keys.current.get(fingerprint) ?? crypto.randomUUID()
      keys.current.set(fingerprint, key)
      const result = await api<{ id: string }>(cyclePath(projectId) + (rows ? '/batches' : '/delegate'), body, key)
      done(result.id)
    } catch (e) {
      reconcile?.()
      warn(errorText(e) + (e instanceof TypeError ? ' 请求可能已送达。请先查看周期列表，原样再次提交会沿用相同请求标识。' : ''))
    } finally {
      pendingRequest.current = false
      block(false)
    }
  }

  return <fieldset className="cycleSetup delegateSetup" disabled={busy}>
    <div className="csHead">
      <div><h2>{rows ? '批量全程测试' : '交给 nasus 全程测试'}</h2>
        <small>{project} · 需求评估、测试设计、执行、缺陷和报告将由 nasus 连续推进。</small></div>
      <button type="button" onClick={cancel}>取消</button>
    </div>
    <section className="csBlock">
      {rows && members ? <BatchFields rows={rows} members={members} choices={chat ? undefined : designs}
        update={next => { plan(next); set({ ...data, allow_writes: false, ...noUiConsent }); warn('') }} />
      : chat ? <strong>本轮需求 · {design?.title} · v{chat.proposal.design_revision}</strong> : <div className="csLine">
        <label className="csGrow">测试需求<select aria-label="测试需求" value={design?.id ?? ''}
          onChange={e => {
            const id = e.target.value
            select({ id, revision: designs.find(d => d.id === id)?.revision })
            set({ ...data, allow_writes: false, ...noUiConsent })
            warn('')
          }}>
          <option value="">请选择已保存的需求</option>
          {designs.map(d => <option value={d.id} key={d.id} disabled={pending(d.status)}>
            {d.title} · v{d.revision}
          </option>)}
        </select></label>
        <button type="button" onClick={importDocument}><i aria-hidden="true">upload_file</i>新增需求</button>
      </div>}
      {invalid && (rows.length < 2 ? <p className="cyHint">{invalid}</p> : <p className="csWarn" role="alert">{invalid}</p>)}
      {members?.some(item => !item) && <p className="csWarn" role="alert">选中的需求正在变更或版本已失效。
        {chat ? '请在新消息中重新引用可用需求。' : '请移除对应条目后重新选择。'}</p>}
      {!rows && design && <Requirement key={design.id + design.revision} design={design} />}
      {!rows && selection.id && !design && <p className="cyWarn">{chat
        ? '本轮需求版本已失效，请在新消息中引用最新需求重新发起。' : '该需求版本已失效，请重新选择本项目的需求。'}</p>}
      {!designs.length && <p>本项目还没有可用需求。请先新增需求，粘贴正文或上传文件。</p>}
      {rows && !chat && !designs.length && <button type="button" className="cyLink" onClick={importDocument}>
        <i aria-hidden="true">upload_file</i>新增需求
      </button>}
      <label>被测系统地址<input type="url" value={url} autoComplete="off" maxLength={2048}
        placeholder="https://qa.example.com/app#/orders" aria-required="true"
        onChange={e => { set(changeAddress(data, e.target.value)); warn('') }} /></label>
      <small>{usingDefaults && '已带入项目默认设置。'}请使用测试环境的最终入口，勿包含账号、密码或令牌。</small>
      <LoginOption projectId={projectId} url={url} value={data.login} onChange={changeLogin} />
      <label className="csCheck"><input type="checkbox" checked={allow_writes} disabled={!authenticated}
        onChange={e => set({ ...data, allow_writes: e.target.checked,
          prepare_sessions: e.target.checked && !off.has('ui-automation') })} />
        允许 Agent 执行写入和删除操作，仅{rows ? '本批次全部需求' : '本次任务'}及其回归有效</label>
      {allow_writes && !off.has('ui-automation') && <>
        <label className="csCheck"><input type="checkbox" checked={!!data.prepare_sessions}
          onChange={e => set({ ...data, prepare_sessions: e.target.checked })} />
          自动创建独立测试会话并准备前置数据</label>
        <p className="cyHint">{data.prepare_sessions
          ? '首问场景会核对独立空白页或新建会话。已有会话场景会先在新会话中发送一次“nasus 测试会话”。这些会话和消息可能保留在被测系统中，可能产生费用。'
          : '不新建测试会话，操作可能使用被测系统当前打开的会话。'}</p>
      </>}
      {!off.has('ui-automation') && <p className="cyHint">上传和发送消息需要写入授权。nasus 会按需求中的文件名生成测试文件，不读取你的本地文件。下载时会核对文件名和大小。</p>}
      {!off.has('ui-automation') && <UiAgentOption checked={data.ui_agent === true} model={controller?.name}
        vision={data.ui_vision === true} screenshot={data.ui_screenshot === true}
        models={models} controllerId={controller?.id} visualId={data.ui_visual_id}
        disabled={catalog.loading || !authenticated} onChange={(agent, vision, screenshot, visualId) => {
          set({ ...data, ...uiConsent(controller?.id, agent, vision, screenshot, visualId) })
          warn('')
        }} />}
      <label className="csCheck"><input type="checkbox" checked={target.auto_bug}
        onChange={e => set({ ...data, target: { ...target, auto_bug: e.target.checked } })} />
        断言失败时自动创建本地缺陷单</label>
      <details>
        <summary>更多设置</summary>
        <EnvironmentFields target={target} set={target => set({ ...data, target })} automatic delegated batch={!!rows}
          reviewDisabled={catalog.loading || off.has('parallel-review')} />
        <label className="csCheck"><input type="checkbox" checked={include_code} disabled={catalog.loading || off.has('code-analysis')}
          onChange={e => set({ ...data, include_code: e.target.checked })} />
          引用本项目已授权的代码分析摘要，辅助评估变更影响</label>
        <label className="csCheck"><input type="checkbox" checked={model_planning}
          onChange={e => set({ ...data, model_planning: e.target.checked })} />
          允许主控模型在已校验的方案中选择下一步设计动作、辅助理解浏览器用例，并为独立只读用例排序</label>
      </details>
      <label className="csCheck"><input type="checkbox" checked={remember}
        onChange={e => set({ ...data, remember: e.target.checked })} />
        保存为项目默认设置，下次预填环境与测试选项，写入、模型驱动 UI 执行和图像发送权限需重新选择</label>
      {!off.has('ui-automation') && <p className="cyHint">{remember
        ? '通过验证后，记住本项目在该环境定位对话控件的方法。下次会重新核对页面，定位经验不含对话内容和会话标识。'
        : '本次任务不读取或更新项目的控件定位经验。'}</p>}
      {!remember && defaults.url && <p className="cyHint">启动本次任务时将清除此项目的默认设置。</p>}
      <div className="csPrivacy">
        <div className="cyLine">
          <strong>授权范围 · {rows ? '本批次 ' + rows.length + ' 份需求及其回归' : '仅此需求'}</strong>
          <button type="button" className="cyLink cyPush" onClick={catalog.open} aria-haspopup="dialog">管理技能</button>
          <button type="button" className="cyLink" onClick={settings}>
            <i aria-hidden="true">tune</i>模型设置</button>
        </div>
        {catalog.loading && <p role="status">正在核对项目技能…</p>}
        {catalog.error && <p className="csWarn" role="alert">项目技能读取失败。{catalog.error}
          <button type="button" className="cyLink" onClick={catalog.reload}>重新读取</button></p>}
        {!!disabled.length && <p className="csWarn">项目已停用 · {disabled.map(item => item.name).join('、')}</p>}
        {noExecutor && <p className="csWarn" role="alert">请在项目技能中启用浏览器自动化或接口测试。</p>}
        {!config ? <p>{roleError ? <>{roleError} <button type="button" onClick={reloadRoles}>重新读取模型</button></> : '正在读取模型配置…'}</p>
          : analyst && generator
          ? <p>分析 · {analyst.name} · 用例生成 · {generator.name}{model_planning && controller && ' · 主控规划 · ' + controller.name}</p>
          : <p className="csWarn">请先在模型设置中添加并启用支持 JSON 输出的模型。</p>}
        <p>将向所选外部模型发送需求和补充说明{!off.has('history-search') && '、相关已确认用例'}{include_code && '、项目代码分析摘要'}。模型调用可能计费。</p>
        <p>nasus 会根据需求原文和已确认的规则补全测试操作和预期。遇到业务信息缺失或需求冲突时会请你确认。
          分批并行设计、独立复核和自动纠错可能额外调用模型并产生费用。</p>
        {!off.has('ui-automation') && <p>设计阶段，nasus 可先只读查看授权入口，将与需求匹配的可见控件名称和角色发送给所选模型，辅助推导操作。探索时不点击、不填写、不提交。</p>}
        {rows && <>
          <p>本批次统一使用上述环境和权限。模型调用可能按需求分别计费。每份需求单独生成报告、分别签署准出。</p>
          <p>{allow_writes || data.login !== 'off' ? '使用登录或允许写入时，各需求依次执行。'
            : '匿名只读时，nasus 可同时推进两份独立需求。'}
            {!allow_writes && !off.has('history-search') && '遇到相同场景，可复用本批已复核的用例设计，各需求分别执行并留存证据。'}</p>
        </>}
        <p>nasus 会按验收条件分批设计测试，合并测试点后纳入复核通过的用例。测试按本轮授权使用隔离浏览器或需求中明确的接口，在本机保存证据和截图。最终准出由你签署。</p>
        {!off.has('ui-automation') && <PageNetworkNotice />}
        {!off.has('ui-automation') && !allow_writes && data.login === 'off' &&
          <p>仅指定注册、帮助、文档或关于入口的导航目标时，nasus 可逐条检查可见同源链接的跳转。</p>}
        {data.login !== 'off' && <p>{authenticated
          ? '授权后，nasus 会在原站复用已确认的登录执行页面操作、接口用例和构建检查。'
          : '请先在上方完成统一认证。'}</p>}
        <p className={allow_writes ? 'csWarn' : ''}>{allow_writes
          ? '已允许修改和删除数据。其他场景受限时，独立且通过复核的写入仍会执行。补测或回归可能再次写入，请使用隔离数据。'
          : 'Agent 仅执行只读操作。涉及写入的步骤会受阻。'}</p>
        <p>{target.auto_regress ? '等待修复期间将轮询构建，发现新版本后自动回归。'
          : '未开启自动回归。可在更多设置中配置构建检查路径，也可在修复后手动发起回归。'}</p>
        {(target.parallel_review || model_planning || data.ui_agent) && <p>已开启额外模型调用
          {data.ui_agent && ' · 模型驱动 UI 执行 · ' + uiImageGrant(data, models)}
          {target.parallel_review && ' · 失败归因和回归覆盖'}{model_planning && ' · 辅助设计决策、浏览器用例理解和只读用例排序'}</p>}
      </div>
      {error && <p className="csWarn" role="alert">{error}</p>}
      <div className="csTools">
        <button className="primary" type="button" disabled={!ready} onClick={() => void start()}>
          {busy ? '正在提交…' : rows ? '统一授权并开始批量测试' : '授权并开始全程测试'}</button>
      </div>
    </section>
  </fieldset>
}

function BatchFields({ rows, members, choices, update }: {
  rows: BatchRequirement[]; members: (Summary | undefined)[]
  choices?: Summary[]; update: (items: BatchRequirement[]) => void
}) {
  function change(index: number, edit: Partial<BatchRequirement>) {
    update(rows.map((row, i) => i === index ? { ...row, ...edit } : row))
  }
  function remove(index: number) {
    update(rows.filter((_, i) => i !== index).map(row => ({
      ...row, depends_on: row.depends_on.filter(id => id !== rows[index].design_id),
    })))
  }
  const available = choices?.filter(d => !pending(d.status) && !rows.some(row => row.design_id === d.id))
  return <div className="csBatch">
    <strong>测试需求 · {rows.length} 份</strong>
    <p className="cyHint">默认单独推进，某项受阻不影响其他独立需求。主 Agent 优先安排高优先级需求。设置前置需求后，将等待其最新报告通过，无需等待人工签署。</p>
    {rows.map((row, index) => {
      const design = members[index]
      return <div className="csBatchItem" key={row.design_id + ':' + index}>
        <div className="cyLine">
          <strong>{index + 1}. {design?.title ?? '需求已失效或正在变更'} · v{row.design_revision}</strong>
          <select aria-label={'需求 ' + (index + 1) + ' 优先级'} value={row.priority}
            onChange={e => change(index, { priority: e.target.value as BatchRequirement['priority'] })}>
            {Object.entries(priorities).map(([key, label]) => <option key={key} value={key}>{label}优先级</option>)}
          </select>
          {choices && <button type="button" className="cyLink" aria-label={'移除需求 ' + (index + 1)}
            onClick={() => remove(index)}>移除</button>}
        </div>
        {design && <Requirement design={design} />}
        {rows.length > 1 && <details>
          <summary>前置需求 · {row.depends_on.length ? row.depends_on.map(id => rows.findIndex(r => r.design_id === id) + 1).join('、') : '无'}</summary>
          {rows.map((other, i) => {
            if (index === i) return null
            const id = other.design_id
            return <label key={i} className="csCheck">
              <input type="checkbox" checked={row.depends_on.includes(id)}
                onChange={e => change(index, { depends_on: e.target.checked ? [...row.depends_on, id] : row.depends_on.filter(d => d !== id) })} />
              {i + 1}. {members[i]?.title ?? '需求已失效或正在变更'}
            </label>
          })}
        </details>}
      </div>
    })}
    {available && <label>添加需求 · 最多 {batchLimit} 份
      <select value="" disabled={!available.length || rows.length >= batchLimit} onChange={e => {
        const d = available.find(d => d.id === e.target.value)
        if (d) update([...rows, planItem({ design_id: d.id, design_revision: d.revision })])
      }}>
        <option value="">{available.length ? '从项目中选择已保存的需求' : '暂无其他可用需求'}</option>
        {available.map(d => <option value={d.id} key={d.id}>{d.title} · v{d.revision}</option>)}
      </select>
    </label>}
  </div>
}

function Requirement({ design }: { design: Summary }) {
  const [opened, expand] = useState(false)
  const [item, loaded] = useState<Design>()
  const [error, failed] = useState('')
  useEffect(() => {
    if (!opened) return
    let disposed = false
    api<Design>('designs/' + encodeURIComponent(design.id)).then(value => {
      if (disposed) return
      if (value.project_id !== design.project_id || value.revision !== design.revision) failed('需求已更新，请刷新。')
      else loaded(value)
    }).catch(e => { if (!disposed) failed(errorText(e)) })
    return () => { disposed = true }
  }, [design.id, design.project_id, design.revision, opened])
  return <details className="csOriginal" onToggle={event => { if (event.currentTarget.open) expand(true) }}>
    <summary>查看需求原文 · v{design.revision}</summary>
    <p>{error || item?.requirement || '读取中…'}</p>
    {item?.dialogue.filter(row => row.answer).map((row, i) =>
      <p key={i}>{row.questions.join(' ')} → {row.answer}</p>)}
  </details>
}
