import { useEffect, useRef, useState } from 'react'
import { api, errorText, type Content } from './api'

type Columns = Record<string, number>
type Table = {
  sheet: string; sheets: string[]; headers: string[]; columns: Columns; sample: string[][]
  issue?: string; count: number; examples: (Content & { row: number; number: string })[]
}
export type DocumentSource = { id: string; name: string; text: string }
type Upload = { id: string; name: string } & (
  { kind: 'document'; text: string; warnings: string[] } | ({ kind: 'table' } & Table)
)
const fields = { number: '用例编号', reference: '关联需求', point: '测试点', title: '用例标题 *',
  precondition: '前置条件', step: '步骤序号', action: '操作步骤 *', expected: '预期结果 *' }

export function FileImport({ project, forTask, close, onText, onCases }: {
  project: string; forTask?: boolean; close: () => void; onText: (doc: DocumentSource) => void; onCases: (id: string) => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [source, setSource] = useState<Upload>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const receipt = useRef(crypto.randomUUID())
  useEffect(() => { dialog.current?.showModal() }, [])

  async function perform(fn: () => Promise<void>) {
    setBusy(true)
    setError('')
    try { await fn() } catch (reason) { setError(errorText(reason)) } finally { setBusy(false) }
  }
  function upload(file: File) {
    setSource(undefined)
    receipt.current = crypto.randomUUID()
    void perform(async () => {
      if (file.size > 6 * 1024 * 1024) throw new Error('仅支持 6 MB 以内的文件。')
      setSource(await api<Upload>('files?name=' + encodeURIComponent(file.name), file))
    })
  }
  function remap(sheet: string, columns?: Columns) {
    if (source?.kind !== 'table') return
    receipt.current = crypto.randomUUID()
    void perform(async () => {
      const data = await api<Table>('files/' + source.id + '/preview', { sheet, columns })
      setSource({ ...source, ...data, issue: data.issue })
    })
  }
  function commit() {
    if (source?.kind !== 'table') return
    void perform(async () => {
      const result = await api<{ id: string }>('files/' + source.id + '/import',
        { sheet: source.sheet, columns: source.columns, project }, receipt.current)
      onCases(result.id)
    })
  }
  return <dialog className="importDialog" ref={dialog} onClose={close} aria-label="导入文件"
    onCancel={e => { if (busy) e.preventDefault() }}>
    <header><h2>导入文件</h2><button className="icon" aria-label="关闭" disabled={busy} onClick={close}><i>close</i></button></header>
    <p className="muted">{forTask
      ? '文档在本机解析，可编辑正文后再发送。发送时，正文和相关项目证据可能交给外部模型。确认导入 Excel 或 CSV 会直接保存到本项目的历史用例，不会启动任务。'
      : '文件仅在本机解析和保存。生成时只发送你采用的需求正文。'}单个文件不超过 6 MB。</p>
    <label className="chooseFile">
      <i>upload_file</i>{source?.name || '选择需求文档或历史用例'}
      <input type="file" aria-label="选择文件" accept=".txt,.md,.pdf,.docx,.xlsx,.csv" disabled={busy}
        onChange={e => {
          const file = e.target.files?.[0]
          if (file) upload(file)
          e.target.value = ''
        }} />
    </label>
    {!source && <p className="muted">需求：Word (.docx)、文本型 PDF、Markdown、TXT<br />
      用例：Excel (.xlsx)、CSV。首行是表头，必填标题、步骤与预期。</p>}
    {source?.kind === 'document' && <>
      {source.warnings.map(w => <p key={w} className="error">{w}</p>)}
      <label>预览并编辑正文 · {source.text.length} / 16000
        <textarea aria-label="需求正文" rows={10} value={source.text}
          onChange={e => setSource({ ...source, text: e.target.value })} />
      </label>
      <footer><button className="primary" disabled={!source.text.trim() || source.text.length > 16000}
        onClick={() => onText(source)}>使用这份需求</button></footer>
    </>}
    {source?.kind === 'table' && <>
      <p>历史用例将保存到「{project}」，不会覆盖原用例或沿用原审核状态。</p>
      {source.sheets.length > 1 && <label>工作表 <select value={source.sheet} disabled={busy}
        onChange={e => remap(e.target.value)}>{source.sheets.map(s => <option key={s}>{s}</option>)}</select></label>}
      <div className="tableScroll"><table>
        <thead><tr>{source.headers.map((h, i) => <th key={i}>{h}</th>)}</tr></thead>
        <tbody>{source.sample.map((row, i) => <tr key={i}>{row.map((c, j) => <td key={j}>{c}</td>)}</tr>)}</tbody>
      </table></div>
      <fieldset className="mapping" disabled={busy}>
        {Object.entries(fields).map(([k, title]) => <label key={k}>{title}
          <select value={source.columns[k] ?? ''} onChange={e => {
            const next = { ...source.columns }
            if (e.target.value === '') delete next[k]
            else next[k] = Number(e.target.value)
            remap(source.sheet, next)
          }}>
            <option value="">未映射</option>
            {source.headers.map((h, i) => <option key={i} value={i}>{i + 1} · {h}</option>)}
          </select>
        </label>)}
      </fieldset>
      {source.issue && <p className="error">{source.issue}</p>}
      {source.examples.map(c => <details key={c.row}>
        <summary>{c.number} {c.title} · {c.steps.length} 步</summary>
        <ol>{c.steps.map((s, i) => <li key={i}>{s.action} → {s.expected}</li>)}</ol>
      </details>)}
      <footer><button className="primary" disabled={!source.count || busy || !project.trim() || !!error} onClick={commit}>
        导入 {source.count} 条用例</button></footer>
    </>}
    {busy && <p role="status">正在处理…</p>}
    {error && <p className="error" role="alert">{error}</p>}
  </dialog>
}
