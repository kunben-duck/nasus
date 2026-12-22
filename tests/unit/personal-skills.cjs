const { test } = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')
const { createRequire } = require('node:module')
const { permissionNames, skillChange, skillsPath } = require('../../apps/portal/src/personal/skills.ts')
const { fromDefaults, withProjectSkills, requestFor } = require('../../apps/portal/src/personal/delegation.ts')

const project = '项目 A/1'
const core = { id: 'test-report', name: '测试报告', description: '汇总证据', version: '1.0.0',
  enabled: true, required: true, permissions: ['project'] }
const optional = { ...core, id: 'code-analysis', name: '代码影响分析', description: '参考代码画像',
  enabled: false, required: false, permissions: ['code'] }

test('skill preferences pin the project, id and version and only toggle optional skills', () => {
  const base = 'projects/' + encodeURIComponent(project) + '/skills'
  assert.equal(skillsPath(project), base)
  assert.deepEqual(skillChange(project, optional), {
    path: base + '/code-analysis', body: { enabled: true, version: '1.0.0' },
  })
  assert.deepEqual(skillChange(project, { ...optional, id: 'a/b', enabled: true }), {
    path: base + '/a%2Fb', body: { enabled: false, version: '1.0.0' },
  })
  for (const skill of [core, { ...optional, required: undefined }, { ...optional, version: '' }]) {
    assert.equal(skillChange(project, skill), undefined)
  }
  assert.equal(skillChange('', optional), undefined)
  assert.equal(permissionNames(['project', 'browser', 'http', 'review', 'other']),
    '项目内资料、浏览器、HTTP 接口、并行评审、other')
})

test('disabled skills suppress incompatible saved defaults only for the new authorization', () => {
  const original = fromDefaults({ url: 'https://qa.example.org/', include_code: true,
    parallel_review: true, model_planning: true })
  const design = { project_id: project, id: 'd1', revision: 1, mode: 'auto' }
  const disabled = [optional, { ...optional, id: 'parallel-review' }]
  const { data, off } = withProjectSkills(original, [core, ...disabled])
  const request = requestFor(project, design, data)
  assert(!request.include_code && !request.parallel_review && request.model_planning && !request.allow_writes)
  assert.deepEqual([...off], ['code-analysis', 'parallel-review'])
  assert(original.include_code && original.target.parallel_review)
  assert.deepEqual(withProjectSkills(original, [core]).data, original)
})

test('skill manager and run plans render scoped controls, dependencies and historical adjustments', async t => {
  const root = path.resolve(__dirname, '../../apps/portal')
  const portal = createRequire(path.join(root, 'package.json'))
  const { createElement: element } = portal('react')
  const { renderToStaticMarkup: render } = portal('react-dom/server')
  const server = await portal('vite').createServer({
    root, configFile: false, server: { middlewareMode: true, hmr: false, ws: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  })
  t.after(() => server.close())
  global.document = { querySelector: () => ({ content: '' }) }
  t.after(() => { delete global.document })
  const { SkillCatalog, ProjectSkills } = await server.ssrLoadModule('/src/personal/ProjectSkills.tsx')
  const { MasterPlan } = await server.ssrLoadModule('/src/personal/MasterPlan.tsx')
  const { EnvironmentFields } = await server.ssrLoadModule('/src/personal/CycleSetup.tsx')
  const catalog = render(element(SkillCatalog, { skills: [core, optional] }))
  assert.match(catalog, /可选技能 · 已启用 0\/1.*版本 1.0.0.*参考代码画像.*代码目录/s)
  assert.match(catalog, /role="switch" aria-checked="false" aria-label="代码影响分析"/)
  assert.match(catalog, /核心技能 · 已启用 1\/1.*始终启用/s)
  assert.equal(catalog.match(/role="switch"/g).length, 1)
  assert.match(render(element(SkillCatalog, { skills: [] })), /暂无可用技能/)
  assert.match(render(element(ProjectSkills, { project })), /请先新建项目/)
  const env = { target: fromDefaults({}).target }
  assert.match(render(element(EnvironmentFields, { ...env, reviewDisabled: true })), /disabled=""\/>启用并行复核/)
  assert.doesNotMatch(render(element(EnvironmentFields, env)), /disabled=""\/>启用并行复核/)

  const first = { id: 'a', title: '分析范围', skill: 'requirement-analysis', skill_name: '需求分析',
    version: '1.0.0', status: 'done', depends_on: [], reason: '确定测试范围' }
  const second = { ...first, id: 'b', title: '检查配送', skill: 'ui-automation', skill_name: '浏览器自动化',
    status: 'blocked', depends_on: ['a'], reason: '需补充预期', case_id: 'case' }
  const plan = { revision: 2, goal: '验证下单', source: 'model', strategy: '独立只读用例分批执行',
    tasks: [first, second], changes: [{ revision: 1, reason: '生成计划' }, { revision: 2, reason: '调整执行顺序' }] }
  const old = { id: 'r1', build: 'v1', kind: 'initial', plan }
  const latest = { id: 'r2', build: 'v2', kind: 'regression',
    plan: { ...plan, source: 'local', tasks: [], changes: [], revision: 0 } }
  const cycle = { runs: [old, latest], cases: [{ case_id: 'case', number: 'TC-8' }] }
  const show = run => render(element(MasterPlan, { cycle, run }))
  const historical = show(old)
  assert.match(historical, /主控计划.*历史轮次 · 第 2 版.*已结束 1\/2.*调整 1 次/s)
  assert.match(historical, /受阻 · 检查配送.*构建 v1.*主控模型辅助排序.*验证下单.*独立只读用例分批执行/s)
  assert.match(historical, /调整执行顺序.*浏览器自动化 · 版本 1.0.0.*用例 TC-8.*需补充预期.*依赖 · 1. 分析范围/s)
  assert.doesNotMatch(historical, /<details[^>]* open|构建 v2|回归|测试通过/)
  assert.match(show(latest), /暂无子任务.*回归 · 构建 v2 · 本机规划/s)
  assert.doesNotMatch(show(latest), /第 0 版|历史轮次|调整执行顺序|检查配送/)
  for (const status of ['done', 'failed', 'unverified']) {
    const tasks = [{ ...first, status: 'skipped' }, { ...second, status }]
    const summary = show({ ...latest, plan: { ...plan, tasks } }).split('</summary>')[0]
    assert.match(summary, /已结束 2\/2 · 跳过 1/)
    assert.doesNotMatch(summary, /已跳过 · 分析范围/)
    if (status !== 'done') assert.match(summary, /(?:失败|未验证) · 检查配送/)
    else assert.doesNotMatch(summary, /mpHighlight/)
  }
  assert.equal(show({ ...old, plan: undefined }), '')
  assert.equal(show(undefined), '')
})
