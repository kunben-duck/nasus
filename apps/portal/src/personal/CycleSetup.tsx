import { useEffect, useRef, useState } from 'react'
import { api, errorText } from './api'
import {
  cyclePath, uiLabels, uiStepText,
  type Binding, type Candidate, type Cycle, type HttpStep, type Start, type UIStep,
} from './cycles'
import './cycle-setup.css'

type Draft = { item: Candidate; ui: boolean; steps: InputStep[]; browser: UIStep[] }
type InputStep = { method: HttpStep['method']; path: string; status: string; field: string; expected: string; body: string }
type Create = { projectId: string; onDone: (id: string) => void; onCancel: () => void }
type Supplement = {
  projectId: string; cycle: Cycle; onSubmit: (note: string, cases: Binding[], browser_authorized: boolean) => Promise<void>; onCancel: () => void
}
const methods: HttpStep['method'][] = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE']
const blank: InputStep = { method: 'GET', path: '', status: '200', field: '', expected: '', body: '' }
function newDraft(item: Candidate): Draft {
  return { item, ui: false, steps: [blank], browser: [
    { method: 'UI', action: 'open' }, { method: 'UI', action: 'expect_visible' },
  ] }
}
const nameOf = (item: Candidate) => item.number + ' · ' + item.content.title

// The service validates requests too. Catch common credential mistakes before local export.
function checkSecrets(value: string) {
  if (/bearer\s+|(?:sk-|ghp_|github_pat_)[\w-]{6,}|-----BEGIN .*PRIVATE KEY|(?:password|token|authorization|api[_ -]?key|secret|密码|密钥)["']?\s*[:=：]|https?:\/\/[^/\s]+@/i.test(value)) {
    throw new Error('请移除测试步骤中的凭据。')
  }
}

function checkPath(path: string) {
  if (!path.startsWith('/') || path.startsWith('//') || /[\s#\\]/.test(path) ||
    /\/\.{1,2}(?:\/|\?|$)/.test(path) || path.length > 2048) {
    throw new Error('请填写以单个 / 开头的路径，不能包含域名、空白、片段或相对目录。')
  }
  let decoded: string
  try { decoded = decodeURIComponent(path) }
  catch { throw new Error('请检查路径中的百分号编码。') }
  checkSecrets(decoded)
}

function jsonValue(value: string, label: string) {
  try {
    return JSON.parse(value, (_, v) => {
      if (typeof v === 'number' && !Number.isFinite(v)) throw new Error()
      return v
    })
  } catch {
    throw new Error(label + '需要有效的 JSON，文本请加英文双引号。')
  }
}

function compile(row: InputStep, readonly: boolean): HttpStep {
  const path = row.path.trim(), field = row.field.trim()
  checkPath(path)
  if (!methods.includes(row.method) || (readonly && row.method !== 'GET')) throw new Error('当前周期未授权此请求方式。')
  if (!/^[2-5]\d\d$/.test(row.status)) throw new Error('预期状态码应为 200 至 599 的整数。')
  const status = Number(row.status)
  if (status >= 500 || (status >= 300 && status < 400) || [401, 403, 407, 408, 421, 425, 429].includes(status)) {
    throw new Error('重定向、鉴权、限流和服务不可用等响应记为未验证，不能作为本次预期状态码。')
  }
  const step: HttpStep = { method: row.method, path, status }
  if (row.body.trim()) {
    checkSecrets(row.body)
    if (row.method === 'GET') throw new Error('GET 不能包含请求体。')
    const body = jsonValue(row.body, '请求体')
    if (body === null || typeof body !== 'object' || Array.isArray(body)) throw new Error('请求体请填写 JSON 对象。')
    step.body = body
  }
  if (field) {
    if (!/^[\p{L}\p{N}_-]+(?:\.[\p{L}\p{N}_-]+)*$/u.test(field)) throw new Error('请使用点分字段名，如 data.items.0.id。')
    checkSecrets(field + '=' + row.expected)
    step.field = field
    step.expected = jsonValue(row.expected, '预期值')
  } else if (row.expected.trim()) throw new Error('已填写预期值，请同时填写 JSON 字段。')
  for (const value of [step.body, step.expected]) {
    if (value !== undefined && new TextEncoder().encode(JSON.stringify(value)).length > 65536) {
      throw new Error('请求体和预期值各自不能超过 64 KiB。')
    }
  }
  return step
}

const values = {
  fill: '输入内容', select: '选项值', expect_text: '包含文本', expect_value: '预期值',
}
function acceptsValue(action: UIStep['action']): action is keyof typeof values {
  return Object.hasOwn(values, action)
}
function usesPath(action: UIStep['action']) {
  return action === 'open' || action === 'expect_url'
}

function compileUI(row: UIStep): UIStep {
  const { action, path = '', selector = '', value = '' } = row
  if (!Object.hasOwn(uiLabels, action)) throw new Error('操作类型无效。')
  const step: UIStep = { method: 'UI', action }
  if (usesPath(action)) {
    if (selector) throw new Error('页面路径步骤不能包含选择器。')
    checkPath(path.trim())
    if (action === 'expect_url' && path.includes('?')) throw new Error('预期路径仅核对路径部分，请移除查询参数。')
    step.path = path.trim()
  } else {
    if (path) throw new Error('元素操作不能包含页面路径。')
    if (!selector.trim() || selector.length > 300) throw new Error('请填写 300 个字符以内的 CSS 选择器。')
    if (selector.includes('>>') || /^[\w-]+\s*=/.test(selector.trim()) || /\p{Cc}/u.test(selector)) {
      throw new Error('请使用单一 CSS 选择器。')
    }
    checkSecrets(selector)
    if (/password|passcode|one-time-code|密码|验证码/i.test(selector)) {
      throw new Error('请勿操作密码、验证码等敏感字段。')
    }
    step.selector = selector.trim()
  }
  if (acceptsValue(action)) {
    if (value.length > 500 || (!value.trim() && (action === 'select' || action === 'expect_text'))) {
      throw new Error('请核对' + values[action] + '，最多 500 个字符。')
    }
    checkSecrets(value)
    step.value = value
  } else if (value) throw new Error('该操作不支持输入内容。')
  return step
}

function bindings(drafts: Draft[], readonly: boolean): Binding[] {
  return drafts.map(({ item, ui, steps, browser }) => {
    if (ui && (browser.length < 2 || browser.length > 24 ||
        browser[0].action !== 'open' || !browser.at(-1)?.action.startsWith('expect_'))) {
      throw new Error(item.number + ' 需配置 2 至 24 步，以打开页面开始，以断言结束。')
    }
    return {
      case_id: item.case_id, revision: item.revision, design_revision: item.design_revision,
      steps: (ui ? browser : steps).map((row, index) => {
        try { return row.method === 'UI' ? compileUI(row) : compile(row, readonly) }
        catch (err) { throw new Error(item.number + ' 第 ' + (index + 1) + ' 步，' + errorText(err)) }
      }),
    }
  })
}

function toInput(step: HttpStep): InputStep {
  return { method: step.method, path: step.path, status: String(step.status),
    body: step.body == null ? '' : JSON.stringify(step.body, null, 2), field: step.field ?? '',
    expected: !step.field && step.expected === null ? '' : JSON.stringify(step.expected) ?? '' }
}

function toDraft(item: Candidate, steps: Binding['steps']) {
  const error = new Error(item.number + ' 的步骤格式无效。每条用例只能选择一种执行方式。')
  if (!Array.isArray(steps) || !steps.length || !steps[0]) throw error
  const draft = newDraft(item)
  draft.ui = steps[0].method === 'UI'
  if (draft.ui) {
    if (steps.length > 24) throw error
    draft.browser = steps.map(step => {
      if (step?.method !== 'UI' || typeof step.action !== 'string' ||
        (acceptsValue(step.action) && step.value === undefined) ||
        Object.entries(step).some(([k, v]) =>
          !['method', 'action', 'path', 'selector', 'value'].includes(k) || typeof v !== 'string')) throw error
      return step
    })
  } else {
    if (steps.length > 12) throw error
    draft.steps = steps.map(step => {
      if (!step || step.method === 'UI' || typeof step.path !== 'string' || typeof step.status !== 'number' ||
        (step.field !== undefined && typeof step.field !== 'string')) throw error
      return toInput(step)
    })
  }
  return draft
}

// Import only bindings. Authorization, host and automation options never come from a pasted plan.
function parseBindings(raw: string, available: Candidate[], remaining: number, readonly: boolean): Draft[] {
  const records: Binding[] = jsonValue(raw, '用例绑定')
  if (!Array.isArray(records) || !records.length || records.length > remaining) throw new Error('请检查导入数量，周期最多包含 50 条用例。')
  const candidates = new Map(available.map(item => [item.case_id, item]))
  const drafts = records.map(record => {
    const item = candidates.get(record?.case_id)
    if (!item || item.revision !== record.revision || item.design_revision !== record.design_revision) {
      throw new Error('导入内容含重复、版本已变化或不属于当前项目的用例。')
    }
    candidates.delete(item.case_id)
    return toDraft(item, record.steps)
  })
  bindings(drafts, readonly)
  return drafts
}

function StepEditor({ rows, change, readonly }: {
  rows: InputStep[]; change: (rows: InputStep[]) => void; readonly: boolean
}) {
  return <>
    {rows.map((row, i) => {
      function update(fields: Partial<InputStep>) {
        change(rows.map((r, index) => index === i ? { ...row, ...fields } : r))
      }
      return <fieldset className="csStep" key={i}>
        <legend>请求 {i + 1}</legend>
        <div className="csLine">
          <label>方法<select value={row.method} onChange={e => update({ method: e.target.value as HttpStep['method'],
            body: e.target.value === 'GET' ? '' : row.body })}>
            {methods.filter(m => !readonly || m === 'GET').map(m => <option key={m}>{m}</option>)}
          </select></label>
          <label className="csGrow">接口路径<input placeholder="/articles/123" value={row.path} maxLength={2048}
            onChange={e => update({ path: e.target.value })} /></label>
          <label>预期状态码<input className="csStatus" value={row.status} inputMode="numeric" maxLength={3}
            onChange={e => update({ status: e.target.value })} /></label>
        </div>
        {row.method !== 'GET' && <label>请求体 · 可选 JSON 对象<textarea spellCheck={false} rows={3}
          value={row.body} placeholder='{"title":"测试文章"}' onChange={e => update({ body: e.target.value })} /></label>}
        <div className="csLine">
          <label className="csGrow">JSON 字段 · 可选<input value={row.field} placeholder="data.title" maxLength={160}
            onChange={e => update({ field: e.target.value })} /></label>
          <label className="csGrow">预期值 · JSON<input value={row.expected} placeholder='"测试文章"、true、80 或 null'
            onChange={e => update({ expected: e.target.value })} /></label>
        </div>
        <div className="csTools">
          {i > 0 && <button type="button" onClick={() => {
            const next = rows.slice()
            next.splice(i, 1)
            next.splice(i - 1, 0, row)
            change(next)
          }}>上移</button>}
          <button type="button" disabled={rows.length >= 12}
            onClick={() => change([...rows.slice(0, i + 1), { ...row }, ...rows.slice(i + 1)])}>复制此步</button>
          {rows.length > 1 && <button type="button" onClick={() => change(rows.filter((_, j) => i !== j))}>删除此步</button>}
        </div>
      </fieldset>
    })}
    <button type="button" className="csAdd" disabled={rows.length >= 12} onClick={() => change([...rows, blank])}>
      <i aria-hidden="true">add</i>添加请求 · {rows.length}/12</button>
  </>
}

function BrowserEditor({ rows, change }: { rows: UIStep[]; change: (steps: UIStep[]) => void }) {
  function move(i: number, offset: number) {
    const next = rows.slice()
    const [item] = next.splice(i, 1)
    next.splice(i + offset, 0, item)
    change(next)
  }
  function insert(i: number, step: UIStep) {
    change([...rows.slice(0, i), step, ...rows.slice(i)])
  }
  const full = rows.length >= 24
  const last = rows.at(-1)?.action.startsWith('expect_')
  const actions = Object.keys(uiLabels) as UIStep['action'][]
  return <div className="csBrowserEditor">
    <p>每条用例使用独立的 Chromium 环境。先打开页面，再操作元素，最后用断言核对结果。</p>
    <small>CSS 选择器请指向唯一元素，如 <code>#save</code> 或 <code>[data-test="result"]</code>。请使用隔离测试数据，不要输入凭据。</small>
    {rows.map((row, i) => {
      const { action } = row
      const assertion = action.startsWith('expect_')
      function update(fields: Partial<UIStep>) {
        change(rows.map((r, index) => index === i ? { ...r, ...fields } : r))
      }
      return <fieldset className="csStep csBrowserStep" data-check={assertion} key={i}>
        <legend>{i + 1} · {assertion ? '断言' : '操作'}</legend>
        <div className="csLine">
          <label>操作<select aria-label="操作" value={action} onChange={e => {
            const next = e.target.value as UIStep['action']
            update({ action: next, selector: usesPath(next) ? '' : row.selector,
              path: usesPath(next) ? row.path : '', value: '' })
          }}>
            <optgroup label="页面操作">{actions.filter(a => !a.startsWith('expect_')).map(a =>
              <option key={a} value={a}>{uiLabels[a]}</option>)}</optgroup>
            <optgroup label="结果断言">{actions.filter(a => a.startsWith('expect_')).map(a =>
              <option key={a} value={a}>{uiLabels[a]}</option>)}</optgroup>
          </select></label>
          {usesPath(action)
            ? <label className="csGrow">{action === 'open' ? '页面路径' : '预期路径'}
              <input maxLength={2048} value={row.path ?? ''} placeholder={action === 'open' ? '/articles' : '/articles/42'}
                onChange={e => update({ path: e.target.value })} spellCheck={false} /></label>
            : <label className="csGrow">CSS 选择器<input maxLength={300} value={row.selector ?? ''} placeholder="#title"
              onChange={e => update({ selector: e.target.value })} spellCheck={false} /></label>}
          {acceptsValue(action) && <label className="csGrow">{values[action]}
            <input value={row.value ?? ''} maxLength={500} autoComplete="off"
              placeholder={action === 'select' ? '选项的 value' : action === 'expect_text' ? '例如 已保存'
                : action === 'fill' ? '留空将清除内容' : '留空检查空值'}
              onChange={e => update({ value: e.target.value })} /></label>}
        </div>
        <div className="csTools">
          {i > 0 && <button type="button" onClick={() => move(i, -1)}>上移</button>}
          {i < rows.length - 1 && <button type="button" onClick={() => move(i, 1)}>下移</button>}
          <button type="button" disabled={full} onClick={() => insert(i + 1, { ...row })}>复制此步</button>
          {rows.length > 1 && <button type="button" onClick={() => change(rows.filter((_, j) => i !== j))}>删除此步</button>}
        </div>
      </fieldset>
    })}
    <div className="csBrowserAdd">
      <button type="button" className="csAdd" disabled={full}
        onClick={() => insert(last ? rows.length - 1 : rows.length, { method: 'UI', action: 'click' })}>
        <i aria-hidden="true">add</i>添加操作</button>
      <button type="button" className="csAdd" disabled={full}
        onClick={() => insert(rows.length, { method: 'UI', action: 'expect_visible' })}>
        <i aria-hidden="true">add</i>添加断言</button>
      <small>{rows.length} / 24 步</small>
    </div>
    {rows[0].action !== 'open' || !last
      ? <p className="csWarn">第一步需打开页面，最后一步需设置断言。</p>
      : <small>新增操作会插在最后一条断言之前，可上下移动调整顺序。</small>}
  </div>
}

function BindCases({ candidates, drafts, change, cycle }: {
  candidates: Candidate[]; drafts: Draft[]; change: (items: Draft[]) => void; cycle?: Cycle
}) {
  const [query, search] = useState('')
  const [picked, pick] = useState('')
  const [raw, paste] = useState('')
  const [error, warn] = useState('')
  const current = drafts.find(d => d.item.case_id === picked) ?? drafts[0]
  const used = new Set([...drafts.map(d => d.item.case_id), ...(cycle?.cases ?? []).map(item => item.case_id)])
  const available = candidates.filter(item => !used.has(item.case_id))
  const needle = query.trim().toLowerCase()
  const filtered = available.filter(item => !needle || [nameOf(item), item.point, item.requirement]
    .some(value => value.toLowerCase().includes(needle)))
  const readonly = cycle?.allow_writes === false
  const sources = [...drafts, ...(cycle?.cases ?? []).map(item => toDraft(item, item.steps))]
    .filter(d => d !== current)
  function add(items: Draft[]) {
    change([...drafts, ...items])
    pick(items[0].item.case_id)
  }
  function edit(fields: Partial<Omit<Draft, 'item'>>) {
    change(drafts.map(d => d === current ? { ...d, ...fields } : d))
  }
  function copy(source: Draft) {
    if (!current) return
    const configured = source.ui ? current.browser.some(s => s.path || s.selector || s.value)
      : current.steps.some(s => s.path || s.body || s.expected || s.field)
    if (configured && !window.confirm('替换当前用例已有的' + (source.ui ? '浏览器步骤' : '请求配置') + '？')) return
    if (source.ui) edit({ ui: true, browser: source.browser.map(row => ({ ...row })) })
    else edit({ ui: false, steps: source.steps.map(row => ({ ...row })) })
  }
  function transfer(importing: boolean) {
    warn('')
    try {
      if (importing) {
        add(parseBindings(raw, available, 50 - used.size, readonly))
        paste('')
      } else {
        const data = JSON.stringify(bindings(drafts, readonly), null, 2)
        const link = document.createElement('a')
        const url = URL.createObjectURL(new Blob([data], { type: 'application/json' }))
        link.href = url
        link.download = 'nasus-bindings.json'
        link.click()
        window.setTimeout(() => URL.revokeObjectURL(url), 30000)
      }
    } catch (err) { warn(errorText(err)) }
  }
  return <section className="csBlock">
    <h3>{cycle ? '追加用例 · 可选' : '用例与执行步骤'} <small>已选 {used.size} / 50</small></h3>
    {!available.length ? <p className="muted">{used.size ? '本项目已确认的用例均已加入。' : '项目暂无已确认的用例，请先到用例库确认。'}</p>
      : used.size < 50 && <div className="csLine">
        <input type="search" aria-label="搜索可选用例" placeholder="搜索编号、标题或需求"
          value={query} onChange={e => search(e.target.value)} />
        <select className="csGrow" aria-label="添加已确认用例" value="" onChange={e => {
          const item = filtered.find(item => item.case_id === e.target.value)
          if (item) add([newDraft(item)])
        }}>
          <option value="" disabled>{filtered.length ? '＋ 添加已确认用例（' + filtered.length + '）' : '未找到匹配用例'}</option>
          {filtered.map(item => <option key={item.case_id} value={item.case_id}>{nameOf(item)}</option>)}
        </select>
      </div>}
    {!!current && <>
      <div className="csLine">
        <select className="csGrow" value={current.item.case_id} aria-label="切换已选用例" onChange={e => pick(e.target.value)}>
          {drafts.map(d => <option key={d.item.case_id} value={d.item.case_id}>
            {d.ui ? '浏览器' : 'HTTP'} · {nameOf(d.item)}</option>)}
        </select>
        <button type="button" onClick={() => change(drafts.filter(d => d !== current))}>移出用例</button>
      </div>
      <details className="csOriginal">
        <summary>查看原文 · 用例 v{current.item.revision} · 需求 v{current.item.design_revision}</summary>
        <p>{current.item.requirement}</p>
        <strong>{current.item.point}</strong>
        <p>{current.item.content.precondition || '无前置条件'}</p>
        <ol>{current.item.content.steps.map((step, i) => <li key={i}>{step.action} → {step.expected}</li>)}</ol>
      </details>
      <div className="csMode">
        <div role="group" aria-label="当前用例执行方式">
          <button type="button" aria-pressed={!current.ui} onClick={() => edit({ ui: false })}>
            <i aria-hidden="true">api</i>HTTP 接口</button>
          <button type="button" aria-pressed={current.ui} onClick={() => edit({ ui: true })}>
            <i aria-hidden="true">web</i>浏览器 UI</button>
        </div>
        {!!sources.length && <select aria-label="从其他用例复制请求或浏览器步骤" value="" onChange={e => {
          const source = sources.find(d => d.item.case_id === e.target.value)
          if (source) copy(source)
        }}>
          <option disabled value="">从其他用例复制步骤…</option>
          {sources.map(s => <option key={s.item.case_id} value={s.item.case_id}>
            {s.ui ? '浏览器' : 'HTTP'} · {nameOf(s.item)}</option>)}
        </select>}
      </div>
      {current.ui
        ? <BrowserEditor rows={current.browser} change={browser => edit({ browser })} />
        : <>
          <p className="muted">按顺序执行。可在写入后添加 GET 回读。留空 JSON 字段只核对状态码，数组可用 items.0.id。</p>
          <StepEditor rows={current.steps} change={steps => edit({ steps })} readonly={readonly} />
        </>}
    </>}
    <details>
      <summary>批量导入或导出绑定</summary>
      <p>每条用例仅导出当前选中的执行方式。包含用例标识、版本和步骤配置，浏览器输入内容也会保存。请勿填写密钥，并妥善保管测试数据。</p>
      <textarea rows={3} aria-label="粘贴绑定 JSON" value={raw} maxLength={2000000} spellCheck={false}
        placeholder="粘贴本项目导出的 nasus-bindings.json 数组" onChange={e => paste(e.target.value)} />
      <div className="csTools">
        <button type="button" disabled={!raw.trim() || used.size >= 50} onClick={() => transfer(true)}>追加绑定</button>
        <button type="button" disabled={!drafts.length} onClick={() => transfer(false)}>导出本次绑定</button>
      </div>
      {error && <p className="csWarn" role="alert">{error}</p>}
    </details>
  </section>
}

type Target = Pick<Start, 'title' | 'environment' | 'build' | 'origin' | 'auto_bug' | 'auto_regress' | 'parallel_review'>
  & { build_path: string; build_field: string }

function checkTarget(data: Target): Target {
  const origin = data.origin.trim().replace(/\/$/, '')
  const title = data.title.trim(), build = data.build.trim(), environment = data.environment.trim()
  const build_path = data.build_path.trim(), build_field = data.build_field.trim()
  if (!title || !environment || !build) throw new Error('请填写周期名称、环境和当前构建版本。')
  if (!/^https?:\/\/[^/?#@\\\s]+$/i.test(origin) || !URL.canParse(origin)) {
    throw new Error('目标地址仅包含 HTTP 或 HTTPS 协议、主机及可选端口，请把路径填在请求步骤里。')
  }
  const host = new URL(origin).hostname.toLowerCase()
  if (host === 'localhost' || (host === '127.0.0.1' && !/127\.0\.0\.1:\d+$/.test(origin))) {
    throw new Error('本机服务请使用 127.0.0.1 并指定端口。')
  }
  if (build_path) {
    checkPath(build_path)
    checkSecrets(build_field + '=')
    if (!build_field) throw new Error('请指定返回构建版本的 JSON 字段。')
  }
  if (data.auto_regress && !build_path) throw new Error('自动回归需要填写构建检查路径。')
  return { ...data, title, environment, build, origin, build_path, build_field }
}

function Environment({ target, set }: { target: Target; set: (target: Target) => void }) {
  return <section className="csBlock">
    <h3>测试环境</h3>
    <div className="csLine">
      <label className="csGrow">周期名称<input value={target.title} maxLength={120} placeholder="文章发布验收"
        onChange={e => set({ ...target, title: e.target.value })} /></label>
      <label className="csGrow">环境<input value={target.environment} maxLength={80} placeholder="QA-01"
        onChange={e => set({ ...target, environment: e.target.value })} /></label>
      <label className="csGrow">当前构建版本<input value={target.build} maxLength={120} placeholder="b141"
        onChange={e => set({ ...target, build: e.target.value })} /></label>
    </div>
    <label>目标地址<input value={target.origin} maxLength={500} placeholder="https://qa.example.org"
      onChange={e => set({ ...target, origin: e.target.value })} /></label>
    <small>仅填写协议、主机和端口。不要在地址、路径、请求体或预期值中填写密钥。</small>
    <div className="csLine">
      <label className="csGrow">构建检查路径 · 可选<input value={target.build_path} maxLength={500} placeholder="/version"
        onChange={e => set({ ...target, build_path: e.target.value, auto_regress: !!e.target.value.trim() && target.auto_regress })} /></label>
      <label className="csGrow">构建版本字段<input value={target.build_field} maxLength={120}
        disabled={!target.build_path.trim()} onChange={e => set({ ...target, build_field: e.target.value })} /></label>
    </div>
    <small>{target.build_path.trim() ? '执行前后读取该接口的 JSON 字段，核对实际构建版本。' : '不填时以手动填写的构建版本为准，自动回归不可用。'}</small>
    <label className="csCheck"><input type="checkbox" checked={target.auto_regress} disabled={!target.build_path.trim()}
      onChange={e => set({ ...target, auto_regress: e.target.checked })} />
      等待修复时轮询构建版本，发现新版本后自动回归</label>
    <label className="csCheck"><input type="checkbox" checked={target.auto_bug} onChange={e => set({ ...target, auto_bug: e.target.checked })} />
      断言失败时在本项目自动创建本地缺陷单</label>
    <label className="csCheck"><input type="checkbox" checked={target.parallel_review} onChange={e => set({ ...target, parallel_review: e.target.checked })} />
      启用并行复核（失败归因与回归覆盖）。每轮向分析模型发送两次匿名执行摘要，可能产生费用。</label>
  </section>
}

function VerifyPlan({ target, plan, cycle, submit, edit, busy }: {
  target: Target; plan: (Candidate & Binding)[]; cycle?: Cycle
  submit: (writes: boolean, browser: boolean) => void; edit: () => void; busy: boolean
}) {
  const [authorized, authorize] = useState(false)
  const [allowWrite, allow] = useState(false)
  const steps = plan.flatMap(row => row.steps)
  const [browserConsent, consent] = useState(false)
  const ui = steps.filter(s => s.method === 'UI').length
  const writes = steps.filter(s => s.method !== 'UI' && s.method !== 'GET').length
  const requireWrites = writes > 0 || (!!ui && !!cycle?.allow_writes)
  const permitWrites = requireWrites || (!!ui && !cycle)
  const ready = authorized && (!ui || browserConsent) && (!requireWrites || allowWrite)
  return <section className="csBlock">
    <h3>核对执行计划 · {target.title}</h3>
    <strong>{target.environment} · {target.build} · {target.origin}</strong>
    {target.build_path && <p>构建检查 GET {target.build_path} · 字段 {target.build_field}</p>}
    <p>{plan.length} 条用例 · {steps.length - ui} 个接口请求（含 {writes} 个写入） · {ui} 个浏览器步骤</p>
    <div className="csPlan">
      {plan.map(item => <div key={item.case_id}>
        <strong>{nameOf(item)} · v{item.revision}</strong>
        {item.steps.map((step, i) => step.method === 'UI'
          ? <div key={i}><code>{i + 1}. {uiStepText(step)}</code></div>
          : <div key={i}>
          <code className={step.method === 'GET' ? '' : 'csWarn'}>{i + 1}. {step.method} {step.path}</code>
          <small> → HTTP {step.status}{step.field ? ' · ' + step.field + ' = ' + JSON.stringify(step.expected) : ' · 只核对状态码'}</small>
          {step.body && <pre>{JSON.stringify(step.body, null, 2)}</pre>}
        </div>)}
      </div>)}
    </div>
    <p>{target.auto_bug ? '自动提本地缺陷单' : '人工确认提单'} · {target.auto_regress ? '新构建自动回归' : '手动启动回归'} · {target.parallel_review ? '并行模型复核，可能计费' : '未开启模型复核'}</p>
    {target.origin.toLowerCase().startsWith('http:') && <p className="csWarn">此目标使用明文 HTTP，测试数据可能被读取。</p>}
    {cycle && <p>本次会按既有授权重新运行全部原用例和新增用例。</p>}
    {!!ui && <div className="csPrivacy">
      <strong>浏览器操作与实时画面</strong>
      <p>仅访问目标同源页面。画面会在本机保存以供回放，可能包含页面上的个人信息。请使用隔离的测试数据。</p>
      <p>{cycle?.allow_writes || allowWrite
        ? '允许浏览器向同源服务发送写入或删除请求。'
        : '只允许同源 GET、HEAD 和 OPTIONS 请求。页面提交被拦截时，相关步骤会记为未验证。'}</p>
      <label className="csCheck"><input type="checkbox" checked={browserConsent} onChange={e => consent(e.target.checked)} />
        我允许 nasus 启动隔离浏览器执行以上操作，在本机保存步骤与截图。</label>
    </div>}
    {permitWrites && <label className="csCheck csWarn"><input type="checkbox" checked={allowWrite} onChange={e => allow(e.target.checked)} />
      我允许在该测试环境写入或删除数据{!!ui && '，包括浏览器发送的同源写请求'}{target.auto_regress && '，包括自动回归时再次写入'}，并已核对测试数据范围。{!requireWrites && '（可选）'}</label>}
    <label className="csCheck"><input type="checkbox" checked={authorized} onChange={e => authorize(e.target.checked)} />
      我有权测试此目标，授权 nasus 按以上计划发送请求{target.auto_regress ? '、轮询构建并自动回归' : ''}。</label>
    <div className="csTools">
      <button type="button" onClick={edit}>返回修改</button>
      <button className="primary" type="button" disabled={busy || !ready} onClick={() => submit(permitWrites && allowWrite, !!ui && browserConsent)}>
        {busy ? '正在提交…' : cycle ? '启动全量补测' : '启动测试周期'}</button>
    </div>
  </section>
}

function Setup(props: Create | Supplement) {
  const cycle = 'cycle' in props ? props.cycle : undefined
  const base = cyclePath(props.projectId)
  const [candidates, loaded] = useState<Candidate[]>()
  const [failure, failed] = useState('')
  const [reload, retry] = useState(0)
  const [target, set] = useState<Target>(cycle ?? { title: '', environment: '', origin: '', build: '', build_path: '',
    build_field: 'build', auto_regress: false, auto_bug: false, parallel_review: false })
  const [note, explain] = useState('')
  const [drafts, change] = useState<Draft[]>([])
  const [plan, review] = useState<Binding[]>()
  const [error, warn] = useState('')
  const [busy, block] = useState(false)
  const command = useRef<{ input: string; key: string } | null>(null)
  const top = useRef<HTMLHeadingElement>(null)

  useEffect(() => {
    let disposed = false
    api<Candidate[]>(base + '/cases').then(value => { if (!disposed) loaded(value) })
      .catch(err => { if (!disposed) failed(errorText(err)) })
    return () => { disposed = true }
  }, [base, reload])
  useEffect(() => { top.current?.scrollIntoView({ block: 'start' }) }, [plan])

  function check() {
    warn('')
    try {
      if (cycle && !note.trim()) throw new Error('请填写补测说明。')
      if (!cycle && !drafts.length) throw new Error('请添加至少一条已确认用例。')
      const cases = bindings(drafts, cycle?.allow_writes === false)
      const info = cycle ?? checkTarget(target)
      set(info)
      review(cases)
    } catch (err) { warn(errorText(err)) }
  }
  async function submit(allow_writes: boolean, browser_authorized: boolean) {
    if (!plan || busy) return
    block(true)
    warn('')
    try {
      if ('onSubmit' in props) await props.onSubmit(note.trim(), plan, browser_authorized)
      else {
        const body: Start = { ...target, cases: plan, allow_writes, authorized: true,
          ...(browser_authorized && { browser_authorized }) }
        const input = JSON.stringify(body)
        if (command.current?.input !== input) command.current = { input, key: crypto.randomUUID() }
        const result = await api<{ id: string }>(base, body, command.current.key)
        props.onDone(result.id)
      }
    } catch (err) {
      warn(errorText(err) + (err instanceof TypeError ? ' 请求可能已送达，原计划再次提交会使用相同的请求标识。' : ''))
    } finally { block(false) }
  }
  return <fieldset className="cycleSetup" disabled={busy}>
    <div className="csHead">
      <h2 ref={top}>{cycle ? '补充测试' : '新建测试周期'}</h2>
      <button type="button" onClick={props.onCancel}>取消</button>
    </div>
    {plan ? <VerifyPlan target={target} cycle={cycle}
      plan={[...(cycle?.cases ?? []), ...plan.map((item, i) => ({ ...drafts[i].item, ...item }))]}
      busy={busy} submit={submit} edit={() => { review(undefined); warn('') }} /> : <>
      {cycle ? <section className="csBlock">
        <h3>{cycle.title} · {cycle.environment} · {cycle.build}</h3>
        <small>{cycle.origin} · {cycle.cases.length} 条原用例 · {cycle.allow_writes ? '允许写入' : '只读'}</small>
        <label>补测说明<textarea rows={2} value={note} maxLength={1000} placeholder="说明本次补充的场景或重新验证的原因"
          onChange={e => explain(e.target.value)} /></label>
        <small>可直接重跑原用例，或追加已确认的用例。保留已有环境、构建和权限。</small>
      </section> : <Environment target={target} set={set} />}
      {failure && <div role="alert" className="csWarn">{failure}
        <button type="button" onClick={() => { failed(''); retry(reload + 1) }}>重新读取用例</button></div>}
      {candidates ? <BindCases candidates={candidates} drafts={drafts} change={change} cycle={cycle} />
        : !failure && <p role="status">读取已确认用例…</p>}
      <div className="csTools">
        <button type="button" className="primary" onClick={check}>核对执行计划<i aria-hidden="true">arrow_forward</i></button>
      </div>
    </>}
    {error && <p role="alert" className="csWarn">{error}</p>}
  </fieldset>
}

export function CycleSetup(props: Create) {
  return <Setup key={props.projectId} {...props} />
}

export function SupplementSetup(props: Supplement) {
  return <Setup key={props.projectId + ':' + props.cycle.id + ':' + props.cycle.revision} {...props} />
}
