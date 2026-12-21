import { useEffect, useMemo, useState } from 'react'
import { caseStates, projectArtifacts, scriptDiff, type CaseRecord, type ScriptRecord } from './artifactProjection'
import type { OutputEvent } from './nodeOutput'
import './case-artifacts.css'

type Mode = 'cases' | 'scripts'
type Props = {
  events: OutputEvent[]; mode: Mode; onSelect: (activityId: string) => void
  replay: boolean; onMode: (mode: Mode) => void
}

function SaveScript({ script, number }: { script: ScriptRecord; number: string }) {
  const [notice, notify] = useState('')
  useEffect(() => {
    if (!notice) return
    const timer = window.setTimeout(() => notify(''), 3000)
    return () => window.clearTimeout(timer)
  }, [notice])
  async function copy() {
    try {
      await navigator.clipboard.writeText(script.after)
      notify('已复制')
    } catch {
      notify('无法复制，请下载文件')
    }
  }
  function download() {
    const a = document.createElement('a')
    const url = URL.createObjectURL(new Blob([script.after], { type: 'text/plain;charset=utf-8' }))
    a.href = url
    a.download = 'nasus-' + number.replace(/[^\p{L}\p{N}_-]/gu, '_').slice(0, 60) + '-v' + script.version + '.feature'
    a.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 30000)
  }
  return <>
    {notice && <small role="status">{notice}</small>}
    <button type="button" onClick={copy}><i aria-hidden="true">content_copy</i>复制脚本</button>
    <button type="button" onClick={download}><i aria-hidden="true">download</i>下载 .feature</button>
  </>
}

function ScriptLines({ item }: { item: ScriptRecord }) {
  const [full, showFull] = useState(false)
  const [limit, setLimit] = useState(500)
  const { rows, simplified } = useMemo(() => scriptDiff(item.before, item.after), [item.before, item.after])
  const removed = rows.filter(row => !row.current).length
  const added = rows.filter(row => !row.old).length
  const visible = full ? rows.filter(row => row.current) : rows
  return <>
    <div className="caBar">
      <div className="caMode" role="group" aria-label="脚本内容">
        <button type="button" aria-pressed={!full} onClick={() => showFull(false)}>逐行差异</button>
        <button type="button" aria-pressed={full} onClick={() => showFull(true)}>脚本全文</button>
      </div>
      {!full && <small>{!item.before ? '新建脚本' : !removed && !added ? '与原脚本一致' :
        simplified ? '大段变更按整块展示' : '原脚本 → 当前版本'}
        <span className="caAdded"> +{added}</span><span className="caRemoved"> −{removed}</span></small>}
    </div>
    <div className="caLines" key={String(full)} role="region" aria-label={full ? '脚本全文' : '脚本逐行差异'} tabIndex={0}>
      {visible.slice(0, limit).map(row => {
        const sign = full ? '' : !row.old ? '+' : !row.current ? '−' : ''
        return <div key={row.old ? 'old' + row.old : 'new' + row.current} className="caLine" data-change={sign}>
          <span>{!full && row.old}</span><span>{row.current}</span><span>{sign}</span><code>{row.text}</code>
        </div>
      })}
      {visible.length > limit && <button type="button" onClick={() => setLimit(limit + 500)}>加载更多行</button>}
    </div>
  </>
}

function CaseDetail({ item, script, onSelect, openScript }: {
  item: CaseRecord; script?: ScriptRecord; onSelect: Props['onSelect']; openScript: () => void
}) {
  return <section className="caDetail" aria-label="用例详情" tabIndex={0}>
    <div className="caActions">
      <small>{item.number} · v{item.version}</small>
      <button type="button" onClick={() => onSelect(item.activity)}>来源节点</button>
      {script && <button type="button" onClick={openScript}>查看脚本</button>}
    </div>
    <h3>{item.title}</h3>
    <small>测试点</small>
    <p>{item.point || '未标注'}</p>
    <small>前置条件</small>
    <p>{item.precondition || '无'}</p>
    <small>操作与预期 · {item.steps.length} 步</small>
    <ol>
      {item.steps.map((step, index) => <li key={index}>
        <div>{step.action}</div>
        <div className="caExpected"><strong>预期 </strong>{step.expected}</div>
      </li>)}
    </ol>
  </section>
}

export function CaseArtifacts({ events, mode, onSelect, replay, onMode }: Props) {
  const { cases, scripts, invalid } = useMemo(() => projectArtifacts(events), [events])
  const [query, search] = useState('')
  const [state, filter] = useState('')
  const [selection, select] = useState<{ id: string; version?: number }>({ id: '' })
  const needle = query.trim().toLowerCase()
  const matches = [...cases.values()].filter(item => (!state || state === item.state) &&
    (!needle || [item.number, item.title, item.point].some(s => s.toLowerCase().includes(needle))))
  const current = matches.find(item => item.id === selection.id) ?? matches[0]
  const id = scripts.has(selection.id) ? selection.id : scripts.keys().next().value
  const versions = id ? [...scripts.get(id)!.values()].sort((a, b) => b.version - a.version) : []
  const script = versions.find(item => item.id === selection.id && item.version === selection.version) ?? versions[0]
  const linked = script && cases.get(script.id)
  const empty = mode === 'cases' ? !cases.size : !scripts.size
  return <section className="caseArtifacts" aria-label={mode === 'cases' ? '动态用例表' : '候选脚本'}>
    {!!invalid && <small className="caWarning" role="status">已跳过 {invalid} 条无法读取的记录</small>}
    {empty ? <div className="nmEmpty">{replay ? '此回放位置' : '本次运行'}暂无{mode === 'cases' ? '用例记录' : '候选脚本'}</div>
      : mode === 'cases' ? <>
        <div className="caBar">
          <label><i aria-hidden="true">search</i>
            <input type="search" aria-label="搜索用例" placeholder="搜索编号、用例或测试点" value={query}
              onChange={e => search(e.target.value)} /></label>
          <select value={state} aria-label="筛选用例状态" onChange={e => filter(e.target.value)}>
            <option value="">全部状态</option>
            {Object.entries(caseStates).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
          <small role="status">{replay ? '回放' : '本次运行'} · {matches.length} / {cases.size} 条用例</small>
        </div>
        {!current ? <div className="nmEmpty">未找到匹配用例</div> : <div className="caGrid">
          <div className="caList" role="region" aria-label="用例列表" tabIndex={0}>
            <table>
              <thead><tr><th>编号 / 用例</th><th>测试点</th><th>状态</th></tr></thead>
              <tbody>{matches.map(item => <tr key={item.id} data-active={current.id === item.id}
                onClick={() => select({ id: item.id })}>
                <td><button type="button" aria-pressed={current.id === item.id}>
                  <small>{item.number} · v{item.version}</small><strong>{item.title}</strong>
                </button></td>
                <td>{item.point || '—'}</td>
                <td><span className="caStatus" data-state={item.state}>{caseStates[item.state]}</span></td>
              </tr>)}</tbody>
            </table>
          </div>
          <CaseDetail key={current.seq} item={current} script={scripts.get(current.id)?.get(current.version)}
            onSelect={onSelect} openScript={() => { select({ id: current.id }); onMode('scripts') }} />
        </div>}
      </> : <>
        <div className="caBar">
          <select className="caScriptSelect" aria-label="选择脚本" value={script.id}
            onChange={e => select({ id: e.target.value })}>
            {[...scripts].map(([key, list]) => <option value={key} key={key}>
              {cases.get(key)?.number || key.slice(0, 8)} · {cases.get(key)?.title || [...list.values()].at(-1)?.title}
            </option>)}
          </select>
          <select aria-label="选择脚本版本" value={selection.id === id && script.version === selection.version
            ? script.version : ''} onChange={e => select({ id: script.id, version: Number(e.target.value) || undefined })}>
            <option value="">最新 v{versions[0].version}</option>
            {versions.map(v => <option key={v.version} value={v.version}>v{v.version}</option>)}
          </select>
          <button type="button" onClick={() => onSelect(script.activity)}>来源节点</button>
        </div>
        <div className="caEditor">
          <div className="caActions">
            <small>{replay && '回放 · '}Gherkin · v{script.version} · 候选脚本 · 未执行</small>
            {linked?.state === 'rejected' ? <small className="caWarning">用例已拒绝，仅供回看</small>
              : <SaveScript key={script.seq} script={script} number={linked?.number || script.id} />}
          </div>
          <ScriptLines key={script.seq} item={script} />
        </div>
      </>}
  </section>
}
