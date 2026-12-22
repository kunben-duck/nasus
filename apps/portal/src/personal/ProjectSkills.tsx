import { useEffect, useRef, useState } from 'react'
import { api, errorText } from './api'
import { permissionNames, skillChange, type ProjectSkill } from './skills'
import { useProjectSkills } from './useProjectSkills'
import './project-skills.css'

type Props = { project: string; projectId?: string; close: () => void; create: () => void }

export function ProjectSkills({ project, projectId, close, create }: Props) {
  const dialog = useRef<HTMLDialogElement>(null)
  const catalog = useProjectSkills(projectId)
  const { skills, loading } = catalog
  const [saving, setSaving] = useState('')
  const [saveError, warn] = useState('')
  const [message, report] = useState('')
  const error = saveError || catalog.error
  useEffect(() => { dialog.current?.showModal() }, [])

  async function change(skill: ProjectSkill) {
    if (saving || error || !projectId) return
    const request = skillChange(projectId, skill)
    if (!request) return
    setSaving(skill.id)
    report('')
    try {
      const saved = await api<ProjectSkill>(request.path, request.body, undefined, 'PUT')
      if (saved.id !== skill.id || saved.enabled !== request.body.enabled || saved.version !== skill.version) {
        throw new Error('技能配置已变化。')
      }
      catalog.replace(saved)
      report(saved.name + (saved.enabled ? '已启用' : '已停用'))
    } catch (e) {
      warn(errorText(e) + ' 请刷新后核对技能状态。')
    } finally {
      setSaving('')
    }
  }

  return <dialog ref={dialog} className="skillDialog" aria-labelledby="skillTitle"
    onCancel={e => { if (saving) e.preventDefault() }} onClose={close}>
    <header>
      <div><h2 id="skillTitle">项目技能</h2><small>{project}</small></div>
      <button type="button" className="icon" aria-label="关闭项目技能" disabled={!!saving}
        onClick={() => dialog.current?.close()}><i aria-hidden="true">close</i></button>
    </header>
    {!projectId ? <>
      <p>请先新建项目或选择已有项目，再管理全程测试技能。</p>
      <button type="button" className="primary" onClick={create}>新建项目</button>
    </> : <>
      <p className="skillNote">启停只影响本项目新发起的全程测试。已授权的周期沿用原技能及版本。启用技能后，仍需在启动时核对并授权。</p>
      {loading && <p role="status">正在读取项目技能…</p>}
      {skills && <SkillCatalog skills={skills} saving={saving} disabled={!!error || !!saving} change={change} />}
      {error && <p className="error" role="alert">{error}</p>}
      <footer>
        <small role="status">{saving ? '正在保存…' : message}</small>
        <button type="button" aria-label="刷新项目技能" disabled={loading || !!saving}
          onClick={() => { warn(''); report(''); catalog.reload() }}>
          <i aria-hidden="true">refresh</i>刷新</button>
      </footer>
    </>}
  </dialog>
}

type CatalogProps = {
  skills: ProjectSkill[]; saving: string; disabled: boolean; change: (item: ProjectSkill) => void
}

export function SkillCatalog({ skills, saving, disabled, change }: CatalogProps) {
  if (!skills.length) return <p className="muted">本项目暂无可用技能。</p>
  return <div className="skillCatalog" role="region" aria-label="项目技能列表" tabIndex={0}>
    {[false, true].map(required => {
      const group = skills.filter(skill => skill.required === required)
      if (!group.length) return null
      return <section key={String(required)}>
        <h3>{required ? '核心技能' : '可选技能'} · 已启用 {group.filter(item => item.enabled).length}/{group.length}</h3>
        <ul>{group.map(skill => <li key={skill.id}>
          <div>
            <strong>{skill.name}</strong><small className="skillVersion">版本 {skill.version}</small>
            <p>{skill.description}</p>
            <small>所需权限 · {permissionNames(skill.permissions)}</small>
          </div>
          {required ? <span className="skillLocked"><i aria-hidden="true">lock</i>始终启用</span>
            : <button type="button" role="switch" aria-checked={skill.enabled} aria-label={skill.name}
              disabled={disabled} onClick={() => change(skill)}>
              {saving === skill.id ? '保存中' : skill.enabled ? '已启用' : '已停用'}<span aria-hidden="true" />
            </button>}
        </li>)}</ul>
      </section>
    })}
  </div>
}
