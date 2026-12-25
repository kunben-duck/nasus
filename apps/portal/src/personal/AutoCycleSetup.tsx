import { useCallback, useEffect, useRef, useState } from 'react'
import { api, errorText } from './api'
import type { ModelChoice } from './tasks'
import { noUiConsent, uiConsent, uiControllerChanged, uiRequest, type UiConsent } from './delegation'
import { cyclePath, uiImageGrant, type Candidate, type CaseRef, type Cycle } from './cycles'
import { blankTarget, buildOptions, initialScope, maxCases, selectedCases, startAddress } from './cycleConfig'
import { EnvironmentFields } from './CycleSetup'
import { LoginOption } from './LoginPanel'
import { BrowserEnvironment } from './BrowserEnvironment'
import { UiAgentOption } from './UiAgentOption'
import { PageNetworkNotice } from './BrowserOrigins'
import { loginBinding, loginReady, type LoginChoice } from './cycleLogin'
import './cycle-setup.css'

type Props = {
  projectId: string; controller?: ModelChoice; models?: ModelChoice[]; onCancel: () => void
} & (
  { onDone: (id: string) => void } |
  { cycle: Cycle; onSubmit: (note: string, cases: CaseRef[]) => Promise<void> }
)

function Scope({ candidates, selected, select, previous }: {
  candidates: Candidate[]; selected: Set<string>; select: (ids: Set<string>) => void; previous: number
}) {
  const [search, find] = useState('')
  const capacity = maxCases - previous
  const rows = candidates.filter(c => [c.number, c.content.title, c.requirement, c.point].join(' ')
    .toLowerCase().includes(search.trim().toLowerCase()))
  if (!capacity) return <p>已有 {previous} 条用例，本次将全部重跑。</p>
  if (!candidates.length) return previous ? <p>没有可追加的用例，本次将重跑原有 {previous} 条用例。</p>
    : <p className="csWarn">本项目暂无可执行用例，请先在用例库确认测试用例。</p>
  return <details className="csScope" open={!previous && candidates.length > capacity}>
    <summary>用例范围 · {previous ? '原有 ' + previous + ' 条，追加 ' : '已选 '}{selected.size} / {candidates.length} 条</summary>
    {candidates.length > capacity && <p className="cyWarn">本次最多可{previous ? '追加' : '选择'} {capacity} 条，请勾选需要验证的用例。</p>}
    <div className="csLine">
      <input type="search" aria-label="搜索已确认用例" placeholder="搜索编号、标题、需求或测试点"
        value={search} onChange={e => find(e.target.value)} />
      <button type="button" disabled={!rows.length || rows.filter(c => !selected.has(c.case_id)).length + selected.size > capacity}
        onClick={() => select(new Set([...selected, ...rows.map(c => c.case_id)]))}>{search ? '全选搜索结果' : '全选'}</button>
      <button type="button" disabled={!selected.size} onClick={() => select(new Set())}>清空选择</button>
    </div>
    <div className="csPlan">
      {!rows.length && <p>未找到匹配的用例。</p>}
      {rows.map(c => <div key={c.case_id}>
        <label className="csCheck"><input type="checkbox" checked={selected.has(c.case_id)}
          disabled={!selected.has(c.case_id) && selected.size >= capacity}
          onChange={e => {
            const next = new Set(selected)
            if (e.target.checked) next.add(c.case_id)
            else next.delete(c.case_id)
            select(next)
          }} />
          {c.number} · {c.content.title} <small>v{c.revision}</small>
        </label>
        <details className="csOriginal">
          <summary>查看用例 · {c.content.steps.length} 步</summary>
          <p>{c.requirement} · {c.point}</p>
          {c.content.precondition && <p>前置条件 · {c.content.precondition}</p>}
          <ol>{c.content.steps.map((s, i) => <li key={i}>{s.action} → {s.expected}</li>)}</ol>
        </details>
      </div>)}
    </div>
  </details>
}

export function AutoCycleSetup(props: Props) {
  const cycle = 'cycle' in props ? props.cycle : undefined
  const base = cyclePath(props.projectId)
  const [candidates, loaded] = useState<Candidate[]>()
  const [failure, failed] = useState('')
  const [reload, retry] = useState(0)
  const [selected, select] = useState(new Set<string>())
  const [target, set] = useState(blankTarget)
  const [url, enter] = useState('')
  const [writes, allow] = useState(cycle?.allow_writes ?? false)
  const [consent, permit] = useState<UiConsent>(noUiConsent)
  const agent = (cycle ?? consent).ui_agent === true
  const vision = (cycle ?? consent).ui_vision === true
  const screenshot = (cycle ?? consent).ui_screenshot === true
  const [planning, plan] = useState(cycle?.model_planning ?? false)
  const [note, explain] = useState('')
  const [error, warn] = useState('')
  const [login, choice] = useState<LoginChoice>('off')
  const changeLogin = useCallback((value: LoginChoice) => {
    choice(value)
    allow(false)
    permit(noUiConsent)
    warn('')
  }, [])
  if (uiControllerChanged(consent, props.controller?.id, props.models)) {
    permit(noUiConsent)
    warn('主控或视觉模型已变更，已取消本次 UI 执行授权。请核对后重新勾选。')
  }
  const [busy, block] = useState(false)
  const pending = useRef(false)
  const keys = useRef(new Map<string, string>())
  // The parent refreshes the cycle while the user edits the selection.
  const [existing] = useState(() => new Set(cycle?.cases.map(c => c.case_id)))
  const total = existing.size + selected.size
  const authenticated = loginReady(login, props.projectId, url)
  const ready = candidates && total > 0 && (cycle ? note.trim() : url.trim() && authenticated && (!agent || props.controller))

  useEffect(() => {
    let disposed = false
    api<Candidate[]>(base + '/cases').then(value => {
      if (disposed) return
      const available = value.filter(c => !existing.has(c.case_id))
      loaded(available)
      select(initialScope(available, !!existing.size))
    }).catch(err => { if (!disposed) failed(errorText(err)) })
    return () => { disposed = true }
  }, [base, reload, existing])

  async function submit() {
    if (!ready || pending.current) return
    pending.current = true
    block(true)
    warn('')
    try {
      const cases = selectedCases(candidates, selected, existing.size)
      if ('onSubmit' in props) await props.onSubmit(note.trim(), cases)
      else {
        const { build_path, build_field } = buildOptions(target)
        const body = {
          url: startAddress(url), cases, authorized: true, browser_authorized: true,
          ...loginBinding(login, props.projectId, url),
          allow_writes: writes, auto_bug: target.auto_bug, model_planning: planning,
          ...uiRequest(consent),
          parallel_review: target.parallel_review, auto_regress: target.auto_regress,
          ...(target.title.trim() && { title: target.title.trim() }),
          ...(target.environment.trim() && { environment: target.environment.trim() }),
          ...(target.build.trim() && { build: target.build.trim() }),
          ...(build_path && { build_path, build_field }),
        }
        const input = JSON.stringify(body)
        const key = keys.current.get(input) ?? crypto.randomUUID()
        keys.current.set(input, key)
        const result = await api<{ id: string }>(base + '/auto', body, key)
        props.onDone(result.id)
      }
    } catch (err) {
      warn(errorText(err) + (err instanceof TypeError ? ' 请求可能已送达，请先核对周期列表。原计划再次提交会使用相同的请求标识。' : ''))
    } finally {
      pending.current = false
      block(false)
    }
  }

  return <fieldset className="cycleSetup" disabled={busy}>
    <div className="csHead">
      <div><h2>{cycle ? '自主 UI 补测' : '自主 UI 测试'}</h2>
        <small>nasus 根据已确认用例识别页面元素、操作浏览器并核对预期结果。</small></div>
      <button type="button" onClick={props.onCancel}>取消</button>
    </div>
    <section className="csBlock">
      {cycle ? <>
        <strong>{cycle.title}</strong>
        <p>{cycle.origin}{cycle.entry_path} · 构建 {cycle.build}</p>
        <label>补测说明<textarea rows={2} value={note} maxLength={1000}
          placeholder="说明本次补充的场景或重新验证的原因" onChange={e => explain(e.target.value)} /></label>
        <small>保留原有环境、构建和权限，重跑原有用例及本次追加用例。</small>
        <BrowserEnvironment />
      </> : <>
        <label>被测系统地址<input type="url" value={url} autoComplete="off" spellCheck={false}
          placeholder="https://qa.example.com/app" aria-required="true"
          onChange={e => {
            enter(e.target.value)
            changeLogin(login === 'off' ? 'off' : 'required')
          }} /></label>
        <small>可带页面路径或 #/ 路由。请勿包含账号、密码或令牌。</small>
        <LoginOption projectId={props.projectId} url={url} value={login} onChange={changeLogin} />
      </>}
      {failure ? <p className="csWarn" role="alert">{failure}
        <button type="button" onClick={() => { failed(''); retry(reload + 1) }}>重新读取用例</button></p>
        : !candidates ? <p role="status">正在读取已确认用例…</p>
        : <Scope candidates={candidates} previous={existing.size} selected={selected} select={select} />}
      {!cycle && <>
        <label className="csCheck"><input type="checkbox" checked={target.auto_bug}
          onChange={e => set({ ...target, auto_bug: e.target.checked })} />断言失败时自动创建本地缺陷单</label>
        <label className="csCheck"><input type="checkbox" checked={writes} disabled={!authenticated} onChange={e => allow(e.target.checked)} />
          允许 Agent 在当前测试环境执行写入或删除操作</label>
        <UiAgentOption checked={agent} vision={vision} screenshot={screenshot} model={props.controller?.name}
          models={props.models} controllerId={props.controller?.id} visualId={consent.ui_visual_id}
          disabled={!authenticated} onChange={(next, diagram, crop, visualId) => {
            permit(uiConsent(props.controller?.id, next, diagram, crop, visualId))
            warn('')
          }} />
        <details>
          <summary>更多设置</summary>
          <EnvironmentFields target={target} set={set} automatic />
          <label className="csCheck"><input type="checkbox" checked={planning} onChange={e => plan(e.target.checked)} />
            允许分析模型辅助理解用例。仅本地无法解析时发送已确认的用例内容，不发送网页或截图，可能产生费用。</label>
        </details>
      </>}
      <div className="csPrivacy">
        <strong>授权范围 · {total} 条用例</strong>
        <p>请确认有权测试该系统。开始后，nasus 将{cycle?.login_required || login !== 'off' ? '复用专用浏览器中的登录' : '启动隔离浏览器'}，并在本机保存操作和截图。请使用隔离的测试数据。</p>
        <PageNetworkNotice />
        {writes ? <p className="csWarn">已允许写入或删除测试数据。{(cycle ?? target).auto_regress && '自动回归时可能再次写入。'}</p>
          : <p>Agent 仅执行只读操作。无法确定结果的用例会标为未验证。</p>}
        {(cycle ?? target).auto_regress && <p>将轮询构建版本，并在发现新版本时自动回归。</p>}
        {agent && <p>已授权模型驱动 UI 执行，可能多次调用模型并计费。{uiImageGrant(cycle ?? consent, props.models)}。</p>}
        {planning && <p>允许向分析模型发送本地无法解析的已确认用例，可能产生费用。</p>}
        {(cycle ?? target).parallel_review && <p>已开启并行复核，将发送匿名执行摘要，可能产生费用。</p>}
      </div>
      {error && <p role="alert" className="csWarn">{error}</p>}
      <div className="csTools">
        <button className="primary" type="button" disabled={!ready} onClick={() => void submit()}>
          {busy ? '正在提交…' : cycle ? '授权并开始补测' : '授权并开始测试'}</button>
      </div>
    </section>
  </fieldset>
}
