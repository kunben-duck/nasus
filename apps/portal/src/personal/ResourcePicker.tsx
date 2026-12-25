import { useEffect, useRef, useState } from 'react'
import { errorText } from './api'
import { batchLimit } from './batchPlan'
import { fetchResources, MAX_RESOURCES, resourceKey, resourceLabels, type Resource, type ResourcePage } from './resources'
import './resources.css'

const categories = ['requirement', 'case', 'conversation', 'code', 'report'] as const
type Category = typeof categories[number]
const icons = {
  requirement: 'description', case: 'checklist', conversation: 'forum', code: 'account_tree',
  report: 'analytics', scope: 'description', draft: 'edit_note', import: 'upload_file',
}
const empty = {
  requirement: '项目中还没有需求。可在对话中附加需求文档。',
  case: '项目中还没有用例。可前往用例库导入历史用例。',
  conversation: '项目中还没有其他对话。',
  code: '还没有可引用的代码画像。请先在「代码与回归」中接入代码目录。',
  report: '还没有已完成的回归报告。',
}
const context = {
  requirement: '需求原文和澄清信息', case: '用例内容', conversation: '所选对话的近期消息',
  code: '代码统计和部分符号名', report: '变更摘要和部分推荐用例信息',
}
const pageSize = 30

export function ResourceChips({ items, remove }: { items: Resource[]; remove?: (item: Resource) => void }) {
  if (!items.length) return null
  return <div className="resourceChips" role="group" aria-label={remove ? '已选资料' : '本轮引用资料'}>
    {items.map(item => {
      const label = resourceLabels[item.kind] + ' · ' + item.title
      const title = item.revision ? label + ' · 版本 ' + item.revision : label
      const content = <><i aria-hidden="true">{icons[item.kind]}</i><span>{label}</span></>
      return remove
        ? <button key={resourceKey(item)} type="button" title={title} aria-label={'移除引用 ' + label}
          onClick={() => remove(item)}>{content}<i aria-hidden="true">close</i></button>
        : <span key={resourceKey(item)} title={title}>{content}</span>
    })}
  </div>
}

type Props = {
  projectId?: string; project: string; taskId?: string; initial: Resource[]
  requirementsOnly?: boolean
  choose: (items: Resource[]) => void; close: () => void
}

export function ResourcePicker({ projectId, project, taskId, initial, requirementsOnly, choose, close }: Props) {
  const limit = requirementsOnly ? batchLimit : MAX_RESOURCES
  const dialog = useRef<HTMLDialogElement>(null)
  const search = useRef<HTMLInputElement>(null)
  const [kind, setKind] = useState<Category>('requirement')
  const [query, setQuery] = useState('')
  const [offset, setOffset] = useState(0)
  const [selected, setSelected] = useState(initial)
  const [reload, setReload] = useState(0)
  const term = query.trim()
  const key = JSON.stringify([projectId, kind, term, offset, reload])
  const [result, setResult] = useState<{ key: string; data?: ResourcePage; error?: string }>()
  const page = result?.key === key ? result : undefined
  const items = page?.data?.items.filter(item => item.kind !== 'conversation' || item.id !== taskId) ?? []
  const total = page?.data?.total ?? 0

  useEffect(() => {
    dialog.current?.showModal()
    search.current?.focus()
  }, [])
  useEffect(() => {
    if (!projectId) return
    let disposed = false
    const timer = window.setTimeout(() => {
      fetchResources(projectId, kind, term, offset, pageSize)
        .then(data => { if (!disposed) setResult({ key, data }) })
        .catch(e => { if (!disposed) setResult({ key, error: errorText(e) }) })
    }, term ? 180 : 0)
    return () => { disposed = true; window.clearTimeout(timer) }
  }, [projectId, key, kind, term, offset])

  function remove(item: Resource) {
    setSelected(current => current.filter(r => resourceKey(r) !== resourceKey(item)))
  }

  function select(item: Resource) {
    setSelected(current => {
      const others = current.filter(r => resourceKey(r) !== resourceKey(item))
      return others.length < limit ? [...others, item] : current
    })
  }

  return <dialog ref={dialog} className="resourcePicker" aria-label="引用项目资料" onClose={close}>
    <header>
      <div><h2>引用项目资料</h2><small>{project}</small></div>
      <button type="button" className="icon" aria-label="取消选择" onClick={close}><i aria-hidden="true">close</i></button>
    </header>
    <div className="resourceKinds" role="group" aria-label="资料类型">
      {categories.filter(category => !requirementsOnly || category === 'requirement').map(category =>
        <button type="button" key={category} aria-pressed={category === kind}
        onClick={() => { setKind(category); setOffset(0) }}>{resourceLabels[category]}</button>)}
    </div>
    <div className="resourceQuery">
      <i aria-hidden="true">search</i>
      <input ref={search} type="search" aria-label="搜索项目资料" placeholder={'搜索' + resourceLabels[kind]}
        value={query} maxLength={300} onChange={e => { setQuery(e.target.value); setOffset(0) }} />
    </div>
    <div className="resourceResults" key={key}>
      {page?.error ? <div role="alert" className="error">{page.error}
        <button type="button" onClick={() => setReload(n => n + 1)}>重新读取</button></div>
        : projectId && !page ? <p role="status">正在读取项目资料…</p>
          : !items.length ? <p role="status">{term ? '未找到匹配的资料，请更换关键词。' : empty[kind]}</p>
            : items.map(item => {
              const previous = selected.find(r => resourceKey(r) === resourceKey(item))
              const changed = previous && previous.revision !== item.revision
              return <label key={resourceKey(item)}>
                <input type="checkbox" checked={!!previous && !changed}
                  disabled={(requirementsOnly && item.kind !== 'requirement') || (!previous && selected.length >= limit)}
                  onChange={e => e.target.checked ? select(item) : remove(item)} />
                <span><strong>{item.title}</strong>
                  <small>{[resourceLabels[item.kind], item.subtitle, changed && '版本已更新，勾选替换旧引用'].filter(Boolean).join(' · ')}</small>
                </span>
              </label>
            })}
    </div>
    {(offset > 0 || total > pageSize) && <div className="resourcePages">
      <button type="button" disabled={!offset} onClick={() => setOffset(offset - pageSize)}>上一页</button>
      <small>第 {offset / pageSize + 1} 页</small>
      <button type="button" disabled={offset + pageSize >= total} onClick={() => setOffset(offset + pageSize)}>下一页</button>
    </div>}
    <ResourceChips items={selected} remove={remove} />
    <small>{requirementsOnly ? '可多选需求进行批量测试。统一授权后才会将需求交给所选模型。'
      : '引用' + resourceLabels[kind] + '后，发送消息时会向所选模型提供' + context[kind] + '。'}</small>
    <footer>
      <small role="status">已选 {selected.length} / {limit}</small>
      <button type="button" onClick={close}>取消</button>
      <button type="button" className="primary" disabled={!initial.length && !selected.length}
        onClick={() => choose(selected)}>{selected.length ? '确认引用' : '清除引用'}</button>
    </footer>
  </dialog>
}
