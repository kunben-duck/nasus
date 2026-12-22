export type ProjectSkill = {
  id: string; name: string; description: string; version: string
  permissions: string[]; enabled: boolean; required: boolean
}

const permissions = new Map([
  ['project', '项目内资料'], ['code', '代码目录'], ['browser', '浏览器'],
  ['http', 'HTTP 接口'], ['review', '并行评审'],
])

export function permissionNames(keys: string[]) {
  return keys.map(key => permissions.get(key) ?? key).join('、') || '无需额外权限'
}

export function skillsPath(projectId: string) {
  return 'projects/' + encodeURIComponent(projectId) + '/skills'
}

export function skillChange(projectId: string, skill: ProjectSkill) {
  if (!projectId || !skill.id || !skill.version || skill.required !== false) return
  return {
    path: skillsPath(projectId) + '/' + encodeURIComponent(skill.id),
    body: { version: skill.version, enabled: !skill.enabled },
  }
}
