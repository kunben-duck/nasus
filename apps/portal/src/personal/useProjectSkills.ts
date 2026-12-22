import { createContext, useContext, useEffect, useState } from 'react'
import { api, errorText } from './api'
import { skillsPath, type ProjectSkill } from './skills'

export const SkillManager = createContext<{ revision: number; open?: () => void }>({ revision: 0 })

// Load only while the manager or an authorization form is open. Closing the
// manager invalidates an open form's list without resetting its other fields.
export function useProjectSkills(projectId?: string) {
  const { revision, open } = useContext(SkillManager)
  const [attempt, setAttempt] = useState(0)
  const [state, setState] = useState<{ key: string; skills?: ProjectSkill[]; error?: string }>()
  const key = JSON.stringify([projectId, revision, attempt])
  useEffect(() => {
    if (!projectId) return
    let disposed = false
    api<ProjectSkill[]>(skillsPath(projectId))
      .then(skills => { if (!disposed) setState({ key, skills }) })
      .catch(e => { if (!disposed) setState({ key, error: errorText(e) }) })
    return () => { disposed = true }
  }, [projectId, key])

  function replace(saved: ProjectSkill) {
    setState(current => current?.key === key ? {
      key, skills: current.skills?.map(item => item.id === saved.id ? saved : item),
    } : current)
  }
  return {
    ...(state?.key === key ? state : {}), loading: !!projectId && state?.key !== key,
    reload: () => setAttempt(a => a + 1), replace, open,
  }
}
