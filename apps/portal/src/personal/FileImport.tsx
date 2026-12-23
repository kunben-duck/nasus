import { useEffect, useRef, useState } from 'react'
import { api, errorText, type Content } from './api'
import { batchLimit, type RequirementRef } from './batchPlan'

type Columns = Record<string, number>
type Table = {
  sheet: string; sheets: string[]; headers: string[]; columns: Columns; sample: string[][]
  issue?: string; count: number; examples: (Content & { row: number; number: string })[]
}
export type DocumentSource = { id: string; name: string; text: string }
type Upload = { id: string; name: string } & (
  { kind: 'document'; text: string; warnings: string[] } | ({ kind: 'table' } & Table)
)
type Doc = Extract<Upload, { kind: 'document' }>
const fields = { number: '用例编号', reference: '关联需求', point: '测试点', title: '用例标题 *',
  precondition: '前置条件', step: '步骤序号', action: '操作步骤 *', expected: '预期结果 *' }

const titles = { attachment: '附加需求文档', requirement: '新增需求', cases: '导入历史用例' }

export function FileImport({ project, mode, close, onText, onSaved, onDelegate, onBatch }: {
  project: string; mode: keyof typeof titles; close: () => void
  onText: (doc: DocumentSource) => void; onSaved: (id: string, count?: number) => void
  onDelegate?: (id: string) => void
  onBatch: (pins: RequirementRef[], files: DocumentSource[], delegate: boolean) => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [source, setSource] = useState<Upload>()
  const [documents, setDocuments] = useState<Doc[]>([])
  const [pasted, setPasted] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const receipt = useRef(crypto.randomUUID())
  useEffect(() => { dialog.current?.showModal() }, [])
  const isTable = mode === 'cases'
  const accept = isTable ? '.xlsx,.csv' : '.txt,.md,.pdf,.docx'
  const doc = source?.kind === 'document' ? source : undefined
  const text = doc?.text ?? pasted

  async function perform(fn: () => Promise<void>) {
    setBusy(true)
    setError('')
    try { await fn() } catch (reason) { setError(errorText(reason)) } finally { setBusy(false) }
  }
  function upload(files: File[]) {
    void perform(async () => {
      const invalid = isTable ? '请选择 Excel (.xlsx) 或 CSV 用例表格。' : '请选择 DOCX、PDF、Markdown (.md) 或 TXT 需求文档。'
      if (files.length > batchLimit) throw new Error('每批最多选择 ' + batchLimit + ' 份需求文档。')
      for (const file of files) {
        if (!accept.split(',').some(ext => file.name.toLowerCase().endsWith(ext))) throw new Error(invalid)
        if (file.size > 6 * 1024 * 1024) throw new Error('仅支持 6 MB 以内的文件。')
      }
      const docs: Doc[] = []
      for (const file of files) {
        try {
          const data = await api<Upload>('files?name=' + encodeURIComponent(file.name), file)
          if (data.kind !== (isTable ? 'table' : 'document')) throw new Error(invalid)
          if (data.kind === 'document') docs.push(data)
          else setSource(data)
        } catch (e) {
          throw new Error(file.name + ' · ' + errorText(e))
        }
      }
      receipt.current = crypto.randomUUID()
      if (docs.length) editDocuments(docs)
    })
  }
  function editDocuments(docs: Doc[]) {
    receipt.current = crypto.randomUUID()
    setError('')
    setSource(docs.length === 1 ? docs[0] : undefined)
    setDocuments(docs.length > 1 ? docs : [])
  }
  const invalidBatch = busy || !project.trim() || documents.some(d => !d.text.trim() || d.text.length > 16000)
  function saveBatch(delegate: boolean) {
    void perform(async () => {
      const drafts = documents.map(d => ({ source_id: d.id, requirement: d.text.trim() }))
      const result = await api<{ requirements: RequirementRef[] }>('designs/batch',
        { project: project.trim(), documents: drafts }, receipt.current)
      onBatch(result.requirements, documents, delegate)
    })
  }
  const invalidText = busy || !text.trim() || text.length > 16000 || (mode === 'requirement' && !project.trim())
  function submitText(delegate = false) {
    if (mode === 'attachment' && doc) onText(doc)
    if (mode === 'requirement') void perform(async () => {
      const result = await api<{ id: string }>('designs',
        { project: project.trim(), requirement: text.trim(), source_id: doc?.id }, receipt.current)
      if (delegate && onDelegate) onDelegate(result.id)
      else onSaved(result.id)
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
      onSaved(result.id, source.count)
    })
  }
  return <dialog className="importDialog" ref={dialog} onClose={close} aria-label={titles[mode]}
    onCancel={e => { if (busy) e.preventDefault() }}>
    <header><h2>{titles[mode]}</h2><button className="icon" aria-label="关闭" disabled={busy} onClick={close}><i>close</i></button></header>
    {mode === 'attachment' && <p className="muted">文档在本机解析，可编辑正文后再附加到对话。发送时，正文和相关项目资料可能交给外部模型。</p>}
    {mode === 'requirement' && <p className="muted">粘贴正文或选择文档，保存到「{project}」的需求库。保存时不会调用模型。</p>}
    {isTable && <p className="muted">历史用例将保存到「{project}」，不会覆盖原用例或沿用原审核状态。首行须为表头，必填标题、操作步骤和预期结果。</p>}
    <label className="chooseFile">
      <i>upload_file</i>{source?.name || (isTable ? '选择用例表格' : documents.length ? '重新选择文档' : '选择需求文档（可多选）')}
      <input type="file" aria-label="选择文件" accept={accept} disabled={busy} multiple={!isTable}
        onChange={e => {
          if (e.target.files?.length) upload(Array.from(e.target.files))
          e.target.value = ''
        }} />
    </label>
    {!source && !documents.length && <p className="muted">{isTable ? 'Excel (.xlsx)、CSV'
      : 'Word (.docx)、文本型 PDF、Markdown (.md)、TXT · 每批最多 ' + batchLimit + ' 份'} · 每份最大 6 MB</p>}
    {!!documents.length && <>
      <p>将分别保存 {documents.length} 条需求到「{project}」。请检查每份正文。保存不会启动测试。</p>
      {documents.map((d, index) => <details key={d.id}>
        <summary>{d.name} · {d.text.length} / 16000
          {(!d.text.trim() || d.text.length > 16000) ? ' · 请修改正文' : d.warnings.length ? ' · 请核对解析提示' : ''}</summary>
        {d.warnings.map(w => <p className="error" key={w}>{w}</p>)}
        <textarea aria-label={d.name + ' 需求正文'} rows={6} value={d.text} disabled={busy}
          onChange={e => editDocuments(documents.map((item, i) => i === index ? { ...item, text: e.target.value } : item))} />
        <button disabled={busy} onClick={() => editDocuments(documents.filter(item => item.id !== d.id))}>移除文档</button>
      </details>)}
      <footer>
        <button className={onDelegate ? '' : 'primary'} disabled={invalidBatch}
          onClick={() => saveBatch(false)}>保存到需求库</button>
        {onDelegate && <button className="primary" disabled={invalidBatch}
          onClick={() => saveBatch(true)}>{mode === 'attachment' ? '保存并引用到对话' : '保存并准备批量测试'}</button>}
      </footer>
    </>}
    {!documents.length && (mode === 'requirement' || doc) && <>
      {doc?.warnings.map(w => <p key={w} className="error">{w}</p>)}
      <label>需求正文 · {text.length} / 16000
        <textarea aria-label="需求正文" placeholder="在这里输入或粘贴需求正文" rows={10} value={text} disabled={busy}
          onChange={e => {
            receipt.current = crypto.randomUUID()
            setError('')
            if (doc) setSource({ ...doc, text: e.target.value })
            else setPasted(e.target.value)
          }} />
      </label>
      <footer>
        {doc && mode === 'requirement' && <button disabled={busy} onClick={() => {
          receipt.current = crypto.randomUUID()
          setSource(undefined)
          setError('')
        }}>移除文档</button>}
        <button className={mode === 'requirement' && onDelegate ? '' : 'primary'} disabled={invalidText}
          onClick={() => submitText()}>{mode === 'attachment' ? '附加到对话' : '保存到需求库'}</button>
        {mode === 'requirement' && onDelegate && <button className="primary" disabled={invalidText}
          onClick={() => submitText(true)}>保存并交给 nasus 全程测试<i aria-hidden="true">arrow_forward</i></button>}
      </footer>
    </>}
    {source?.kind === 'table' && <>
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
