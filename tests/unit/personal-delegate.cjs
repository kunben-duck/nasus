const { test } = require('node:test')
const assert = require('node:assert/strict')
const {
  fromDefaults, changeAddress, requestFor, uiConsent, uiControllerChanged, uiRequest, position, latestActivities, stages, designChecks, withProjectSkills,
  clarificationHistory, collectReplies, selectReply, designContinuation, preparationStatus, sourceLines,
  scenarioRows, hasCoverageGap, diagnosticHistory,
} = require('../../apps/portal/src/personal/delegation.ts')
const { supportsBrowser, reportCoverage, evidenceRun, uiGrantLabel, uiImageGrant, uiAgentOffNotice } = require('../../apps/portal/src/personal/cycles.ts')
const { fieldNotice } = require('../../apps/portal/src/personal/nodeOutput.ts')

const design = { id: 'd1', project_id: 'p1', revision: 2, mode: 'auto', status: 'draft' }
const url = 'https://qa.example.org/app#/orders'

test('delegation sends one saved requirement revision with explicit authorization and no preselected cases', () => {
  const settings = fromDefaults({ url: ' ' + url + ' ' })
  assert.deepEqual(requestFor('p1', design, settings), {
    design_id: 'd1', design_revision: 2, url, authorized: true, browser_authorized: true,
    auto_bug: true, auto_regress: false, parallel_review: false, allow_writes: false,
    remember: true, model_planning: false, include_code: false,
  })
  for (const invalid of [{ id: '' }, { revision: 0 }, { project_id: 'p2' }, { mode: 'imported' }, { mode: 'delegated' }]) {
    assert.throws(() => requestFor('p1', { ...design, ...invalid }, settings), /项目/)
  }
  for (const address of ['', 'ftp://qa.example.org', 'https://x:y@qa.example.org', url + '?token=secret']) {
    assert.throws(() => requestFor('p1', design, { ...settings, url: address }))
  }
})

test('the project template never reauthorizes writes and cannot provide an old build or title', () => {
  const settings = fromDefaults({
    url, environment: ' QA ', build_path: '/version', build_field: 'release', auto_regress: true,
    auto_bug: false, include_code: true, parallel_review: true, model_planning: true,
    allow_writes: true, title: 'old', build: 'old', authorized: true, browser_authorized: true,
  })
  assert.equal(settings.allow_writes, false)
  assert.equal(settings.target.title, '')
  assert.equal(settings.target.build, '')
  assert(!('authorized' in settings) && !('browser_authorized' in settings))
  const result = requestFor('p1', design, { ...settings, remember: false })
  assert(!result.remember && !result.auto_bug && !result.allow_writes)
  assert(result.include_code && result.model_planning && result.parallel_review && result.auto_regress)
  assert.equal(result.environment, 'QA')
  assert.equal(result.build_field, 'release')
  assert.equal(result.build_path, '/version')
  assert.equal(result.build, undefined)
})

test('changing the target drops write permission and requires a new build probe', () => {
  const settings = fromDefaults({ url, environment: 'QA', build_path: '/version', build_field: 'release', auto_regress: true })
  settings.allow_writes = true
  settings.target.build = 'qa-12'
  const updated = changeAddress(settings, 'http://localhost:3333')
  const body = requestFor('p1', design, updated)
  assert.equal(body.url, 'http://localhost:3333')
  assert(!body.allow_writes && !body.auto_regress)
  assert(!body.build && !body.build_path && !body.build_field && !body.environment)
  updated.target.auto_regress = true
  assert.throws(() => requestFor('p1', design, updated), /构建检查路径/)
})

test('P26 UI permission is explicit per target, independent of model planning or any chat proposal', () => {
  const inherited = fromDefaults({ url, ui_agent: true, model_planning: true })
  const chat = { task_id: 'task', turn_id: 'turn', proposal: { design_id: design.id, design_revision: 2, ui_agent: true } }
  const send = options => requestFor('p1', design, options, chat)
  assert.equal(send(inherited).ui_agent, undefined)
  assert.equal(send({ ...inherited, ui_agent: 'true' }).ui_agent, undefined)
  const enabled = { ...inherited, ...uiConsent('c', true, false), model_planning: false }
  const request = send(enabled)
  assert.equal(request.ui_agent, true)
  assert.equal(request.ui_controller_id, 'c')
  assert.equal(request.model_planning, false)
  assert.equal(request.allow_writes, false)
  assert.equal(send(changeAddress(enabled, 'https://new.example.org')).ui_agent, undefined)
  const skill = { id: 'ui-automation', enabled: false }
  assert.equal(send(withProjectSkills(enabled, [skill]).data).ui_agent, undefined)
})

test('P26 new UI execution shows the selected controller and explains disclosure before opting in', async t => {
  const { uiController } = require('../../apps/portal/src/personal/tasks.ts')
  const models = [{ id: 'a', name: '分析' }, { id: 'c', name: '主控' }, { id: 'd', name: '启用', active: true }]
  assert.equal(uiController(models, { controller: 'c', analyst: 'a' }).name, '主控')
  assert.equal(uiController(models, { analyst: 'a' }).name, '启用')
  assert.equal(uiController(models.slice(0, 2), { analyst: 'a' }).name, '分析')
  const render = await componentRenderer(t, 'UiAgentOption')
  assert.match(render({ checked: false }), /disabled=.*请先在模型设置中配置主控模型/s)
  const html = render({ checked: false, model: '选择的模型' })
  assert.doesNotMatch(html, /checked=|disabled=/)
  assert.match(html, /aria-describedby=.*选择的模型.*每条用例每轮最多调用 32 次模型，可能计费/s)
  assert.match(html, /脱敏的可见控件短标签、角色、页面状态、已授权的目标控件名/)
  assert.match(html, /默认不发送图像。不会发送原始网页、完整截图、网址、输入值、对话内容或预期正文/)
})

test('P26 UI decision evidence is distinct from action success and never renders untrusted raw values', async t => {
  const render = await componentRenderer(t, 'UiDecisions')
  assert.equal(render({}), '')
  assert.equal(render({ rows: [] }), '')
  const choice = { step: 2, goal: 'agent', candidates: 5, action: 'expand', outcome: 'changed', prior: true, tokens: 10 }
  const html = render({ rows: [choice, { ...choice, action: 'agent', outcome: 'selected', prior: false, tokens: 20 }] })
  assert.match(html, /UI 主控模型 · 2 次决策 · 1 次有项目经验可参考/)
  assert.match(html, /操作和断言结果请查看步骤证据.*2 次用量记录，共 30 Token/s)
  assert.match(html, /第 2 步 · 打开 Agent 选择 · 观察到 5 个控件.*展开菜单.*页面变化，重新决策.*已核对目标/s)
  const stale = render({ rows: [{ step: 'raw', goal: 'raw', candidates: 'raw', action: 'constructor', outcome: 'raw', tokens: 'raw' }] })
  assert.doesNotMatch(stale, /raw|constructor|Token/)
  assert.match(stale, /未识别/)
})

test('P30 image diagrams must be selected separately from UI control on this target', async t => {
  const defaults = fromDefaults({ url, ui_agent: true, ui_vision: true, ui_controller_id: 'old' })
  const chat = { task_id: 'task', turn_id: 'turn', proposal: { design_id: design.id, design_revision: 2, ui_vision: true } }
  const send = settings => requestFor('p1', design, settings, chat)
  const selected = { ...defaults, ...uiConsent('c', true, true) }
  assert.equal(uiControllerChanged(selected, 'c'), false)
  assert.equal(uiControllerChanged(selected, 'different'), true)
  assert.equal(uiControllerChanged(selected, undefined), true)
  assert.equal(uiControllerChanged(defaults, 'different'), false)
  assert.equal(send(selected).ui_vision, true)
  assert.equal(send(selected).ui_controller_id, 'c')
  assert.equal(send(defaults).ui_controller_id, undefined)
  assert.equal(send(changeAddress(selected, 'https://new.example.org')).ui_controller_id, undefined)
  assert.throws(() => send({ ...defaults, ui_agent: true, ui_vision: true }), /主控模型/)
  assert.deepEqual(uiRequest(uiConsent('c', true, true)), { ui_agent: true, ui_vision: true, ui_controller_id: 'c' })
  assert.deepEqual(uiRequest(uiConsent('c', false, true)), {})
  assert.deepEqual(uiRequest(uiConsent(undefined, true, true)), {})
  for (const settings of [defaults, { ...defaults, ...uiConsent('c', true, false) }, { ...selected, ui_vision: 'true' },
    { ...selected, ui_agent: false }, changeAddress(selected, 'https://new.example.org'),
    withProjectSkills(selected, [{ id: 'ui-automation', enabled: false }]).data]) {
    assert.equal(send(settings).ui_vision, undefined)
  }
  const render = await componentRenderer(t, 'UiAgentOption')
  const model = '选择的模型'
  assert.doesNotMatch(render({ checked: false, vision: true, model }), /示意图/)
  const html = render({ checked: true, vision: false, model })
  assert.equal(html.match(/checked=/g).length, 1)
  assert.match(html, /核验新会话时，允许向同一主控模型发送脱敏 PNG 示意图/)
  assert.match(html, /默认在本机比对操作前后的截图，仅发送画面变化摘要.*支持图片输入.*调用次数上限不变/s)
  assert.equal(render({ checked: true, vision: true, model }).match(/checked=/g).length, 2)
})

test('P30 UI traces identify local and image-assisted checks with fixed evidence labels', async t => {
  const render = await componentRenderer(t, 'UiDecisions')
  const row = { step: 1, goal: 'verify_new', action: 'visual', candidates: 0, outcome: 'observed', prior: false }
  const html = render({ rows: [
    { ...row, vision: 'local', evidence: ['empty_editor', 'welcome'] },
    { ...row, action: 'proceed', vision: 'image', evidence: ['visual_changed', 'pending_id'] },
    { ...row, goal: 'verify_identity', action: 'recheck', evidence: ['bound_id', 'raw-flag'] },
    { ...row, vision: 'raw-image', evidence: 'raw-unknown' },
  ] })
  assert.match(html, /确认新会话.*复核画面变化.*本机画面对比.*唯一空输入框、进入欢迎页/s)
  assert.match(html, /继续首问.*脱敏示意图.*画面已变化、首问后核验标识/s)
  assert.match(html, /核验首问会话.*复查当前页面.*首问后已核实新标识/s)
  assert.doesNotMatch(html, /raw-/)
})

test('P35 screenshot consent is distinct from diagram and cached or chat settings', async t => {
  const id = 'ui-controller'
  const defaults = fromDefaults({ url, ui_agent: true, ui_screenshot: true, ui_controller_id: id })
  const chat = { task_id: 't', turn_id: 'r', proposal: { design_id: design.id, design_revision: 2, ui_screenshot: true } }
  const send = settings => requestFor('p1', design, settings, chat)
  const selected = { ...defaults, ...uiConsent(id, true, false, true) }
  assert.deepEqual(uiRequest(selected), { ui_agent: true, ui_controller_id: id, ui_screenshot: true })
  assert.equal(send(selected).ui_screenshot, true)
  assert.equal(send(selected).ui_vision, undefined)
  assert.equal(send(selected).allow_writes, false)
  assert.throws(() => send({ ...selected, ui_vision: true }), /只能选择一种/)
  assert.throws(() => send({ ...selected, ui_controller_id: undefined }), /主控模型/)
  for (const settings of [defaults, { ...selected, ui_screenshot: 'true' },
    { ...selected, ...uiConsent(id, true, true) }, { ...selected, ...uiConsent(id, false, false) },
    { ...selected, ...uiConsent(id, true, false) }, changeAddress(selected, 'https://other.example.org'),
    withProjectSkills(selected, [{ id: 'ui-automation', enabled: false }]).data]) {
    assert.equal(send(settings).ui_screenshot, undefined)
  }
  const render = await componentRenderer(t, 'UiAgentOption')
  const model = '已选主控'
  assert.doesNotMatch(render({ checked: false, screenshot: true, model }), /裁剪截图/)
  const form = render({ checked: true, screenshot: true, vision: false, model })
  assert.equal(form.match(/checked=/g).length, 2)
  assert.match(form, /页面结构和本机证据不足时，允许向所选模型发送经遮罩的控件裁剪截图/)
  assert.match(form, /仅用于识别新建会话入口、输入框、发送控件和核验新会话/)
  assert.match(form, /不上传原始 DOM.*遮挡正文、提问、输入值和登录信息，控件文字仍可能可见/)
  assert.match(form, /沿用主控模型「已选主控」/)
})

test('P48 conditional screenshots pin the chosen recipient without upgrading older or inherited consent', () => {
  const legacy = { ui_agent: true, ui_controller_id: 'c', ui_screenshot: true }
  const defaults = fromDefaults({ url, ...legacy, ui_visual_id: 'saved' })
  const proposal = { design_id: design.id, design_revision: design.revision, ...legacy, ui_visual_id: 'from-chat' }
  const send = settings => requestFor('p1', design, settings, { task_id: 'task', turn_id: 'turn', proposal })
  const controller = { ...defaults, ...uiConsent('c', true, false, true, '') }
  const separate = { ...defaults, ...uiConsent('c', true, false, true, 'vision') }
  assert.deepEqual(uiRequest(legacy), legacy)
  assert.deepEqual(uiRequest(controller), { ...legacy, ui_visual_id: '' })
  assert.deepEqual(uiRequest(separate), { ...legacy, ui_visual_id: 'vision' })
  assert.equal(send(controller).ui_visual_id, '')
  assert.equal(send(separate).ui_visual_id, 'vision')
  assert.equal(uiControllerChanged(controller, 'c', []), false)
  assert.equal(uiControllerChanged(separate, 'c', [{ id: 'vision' }]), false)
  assert.equal(uiControllerChanged(separate, 'c', [{ id: 'replacement' }]), true)
  assert.equal(uiControllerChanged(separate, 'other', [{ id: 'vision' }]), true)
  assert.match(uiGrantLabel(legacy), /仅用于核验新会话/)
  assert.match(uiGrantLabel(controller), /证据不足时.*向主控模型/)
  assert.match(uiGrantLabel(separate), /证据不足时.*向独立视觉模型/)
  assert.match(uiImageGrant(separate, [{ id: 'vision', name: '图像模型' }]), /独立视觉模型「图像模型」/)
  for (const settings of [defaults, changeAddress(separate, 'https://different.example.org'),
    withProjectSkills(separate, [{ id: 'ui-automation', enabled: false }]).data,
    { ...separate, ...uiConsent('c', false, false) }, { ...separate, ...uiConsent('c', true, false) },
    { ...separate, ...uiConsent('c', true, true) }]) {
    assert.equal(send(settings).ui_screenshot, undefined)
    assert.equal(send(settings).ui_visual_id, undefined)
  }
  for (const visual of [true, null, ['vision'], ' ', 'x'.repeat(101)])
    assert.throws(() => send({ ...separate, ui_visual_id: visual }), /视觉模型/)
  assert.throws(() => send({ ...controller, ui_screenshot: false }), /视觉模型/)
  assert.throws(() => send({ ...separate, ui_vision: true }), /只能选择一种/)
})

test('P48 model picker appears only for explicitly authorized crops and hides model endpoints', async t => {
  const render = await componentRenderer(t, 'UiAgentOption')
  const models = [{ id: 'c', name: '主控甲' }, { id: 'vis', name: '视觉乙', url: 'private-host' }]
  const props = { checked: true, vision: false, model: models[0].name, controllerId: 'c', models }
  assert.doesNotMatch(render(props), /<select|视觉乙/)
  assert.doesNotMatch(render({ ...props, vision: true }), /<select|视觉乙/)
  const enabled = { ...props, screenshot: true, visualId: '' }
  assert.match(render(enabled), /<option value="" selected="">沿用主控模型「主控甲」/)
  const selected = render({ ...enabled, visualId: 'vis', disabled: true })
  assert.match(selected, /<select aria-label="视觉模型" disabled=.*value="vis" selected="">视觉乙/s)
  assert.doesNotMatch(selected, /private-host|value="c"/)
})

test('P48 same-name models have distinct labels in settings, image choices and the approval summary', async t => {
  const models = ['00112233aaaa', '89abcdef0123', '89abcdef5678'].map(id =>
    ({ id, name: '测试模型', model: 'vl', url: 'https://private-host/' + id }))
  const [controller, visual] = models
  const render = await componentRenderer(t, 'UiAgentOption')
  const html = render({ checked: true, screenshot: true, vision: false, model: controller.name, models,
    controllerId: controller.id, visualId: visual.id })
  assert.match(html, /允许主控模型「测试模型 · 00112233 · vl」/)
  assert.match(html, /沿用主控模型「测试模型 · 00112233 · vl」/)
  assert.match(html, /selected="">测试模型 · 89abcdef0123 · vl/)
  assert.match(html, /测试模型 · 89abcdef5678 · vl/)
  assert.doesNotMatch(html, /private-host/)
  const grant = uiConsent(controller.id, true, false, true, visual.id)
  assert.match(uiImageGrant(grant, models), /独立视觉模型「测试模型 · 89abcdef0123 · vl」/)
  assert.match(uiImageGrant({ ...grant, ui_visual_id: '' }, models), /向主控模型「测试模型 · 00112233 · vl」/)
  global.document = { querySelector: () => ({ content: '' }) }
  t.after(() => { delete global.document })
  const settings = await componentRenderer(t, 'ModelSettings')
  const panel = settings({ models, config: { capabilities: {} } })
  assert.match(panel, /<strong>测试模型 · 89abcdef0123 · vl<\/strong>/)
  assert.match(panel, /<option value="89abcdef5678">测试模型 · 89abcdef5678 · vl/)
})

test('P48 execution trace shows safe observation counts, routing and evidence reasons only', async t => {
  const render = await componentRenderer(t, 'UiDecisions')
  const row = { step: 2, goal: 'submit', action: 'submit', candidates: 2, outcome: 'selected', prior: false }
  assert.doesNotMatch(render({ rows: [row] }), /独立视觉模型|DOM 结构信息/)
  const html = render({ rows: [
    { ...row, dom_nodes: 5, vision_reason: 'ambiguous_dom', vision: 'screenshot', model_role: 'visual' },
    { ...row, dom_nodes: 0, vision_reason: 'insufficient_dom' },
    { ...row, goal: 'verify_new', vision_reason: 'uncertain_reset', vision: 'local' },
    { ...row, dom_nodes: 'raw-node', vision_reason: 'private-page', model_role: 'private-model' },
  ] })
  assert.match(html, /5 个控件有 DOM 结构信息.*多个候选控件.*脱敏控件截图.*独立视觉模型/s)
  assert.match(html, /0 个控件有 DOM 结构信息.*页面结构证据不足.*本机未能确认会话重置.*本机画面对比/s)
  assert.doesNotMatch(html, /raw-node|private-/)
  assert.match(html, /UI 模型 · 4 次决策 · 其中 1 次使用独立视觉模型/)
})

test('P36 grant labels keep old cycles distinct from observed evidence', async t => {
  assert.match(uiAgentOffNotice, /未开启模型驱动 UI 执行.*重试或回归不会自动开启.*新建周期/)
  assert.match(uiGrantLabel({ model_planning: true }), /未开启模型驱动 UI 执行.*重试不会自动开启/)
  assert.match(uiGrantLabel({ ui_agent: true }), /未授权发送图像/)
  assert.match(uiGrantLabel({ ui_agent: true, ui_vision: true }), /允许发送脱敏示意图/)
  assert.doesNotMatch(uiGrantLabel({ ui_agent: true, ui_vision: true }), /截图/)
  assert.match(uiGrantLabel({ ui_agent: true, ui_screenshot: true }), /允许发送裁剪截图/)
  const render = await componentRenderer(t, 'UiDecisions')
  const row = { step: 1, goal: 'verify_new', action: 'observe', candidates: 1, outcome: 'observed', prior: false }
  const html = render({ rows: [
    { ...row, goal: 'uncover', action: 'dismiss', outcome: 'applied' },
    { ...row, vision: 'screenshot', evidence: ['stale_id', 'composer_reset', 'title_absent', 'waiting_id', 'replanned'],
      diagnostic: '等待会话更新，已调整观察顺序。' },
    { ...row, action: 'proceed', vision: 'local', evidence: ['fresh_id', 'ready'] },
  ] })
  assert.match(html, /排除新会话遮挡.*关闭引导.*已执行/s)
  assert.match(html, /观察页面.*脱敏控件截图.*旧标识尚未更新、输入区域已重建、首问前无标题元素、等待新标识、已重新规划/s)
  assert.match(html, /等待会话更新，已调整观察顺序。.*继续首问.*本机画面对比.*新会话标识已出现、空白页已确认/s)
})

test('P37–P42 show the state decision, title evidence and typed provider diagnosis in context', async t => {
  const render = await componentRenderer(t, 'UiDecisions')
  const row = { step: 1, goal: 'verify_new', action: 'survey', outcome: 'observed', candidates: 4, prior: false }
  const html = render({ rows: [
    row,
    { ...row, action: 'error', outcome: 'adapted', error_code: 'format_rejected', diagnostic: 'HTTP 400 · 格式参数被拒绝。' },
    { ...row, action: 'confirm_fresh', outcome: 'selected', json_mode: false, output_limit: 1024,
      evidence: ['new_invitation', 'model_confirmed', 'surveyed'], tokens: 512 },
    { ...row, step: 5, goal: 'locate_title', action: 'locate_title', outcome: 'selected',
      evidence: ['dynamic_title', 'title_checked'] },
  ] })
  assert.match(html, /补查页面结构.*调整模型请求.*format_rejected.*HTTP 400/s)
  assert.match(html, /确认重置后继续首问.*主区域出现提问引导、模型已确认独立切换、已复查页面结构/s)
  assert.match(html, /本机严格校验 JSON.*1024 Token.*本次 512 Token/s)
  assert.match(html, /第 5 步 · 核对当前会话标题来源.*发现变化的标题候选、已核实当前会话标题来源/s)
})

test('P24 never submits retired origin grants from templates or old form state', () => {
  const legacy = { browser_origins: ['https://old.example.org'], browserServices: 'https://old.example.org' }
  const settings = fromDefaults({ url, ...legacy })
  const request = data => requestFor('p1', design, data)
  const stale = { ...settings, ...legacy }
  const simple = request(fromDefaults({ url }))
  assert.deepEqual(request(stale), simple)
  assert.deepEqual(request(withProjectSkills(stale, [{ id: 'ui-automation', enabled: false }]).data), simple)
  assert(!request(stale).allow_writes)
  assert(!('browser_origins' in request(changeAddress(stale, 'https://new.example.org'))))
  assert.throws(() => request({ ...stale, url: 'https://account@test.example.org' }))
})

test('P23 retained browser evidence follows the original activity after successive origin grants', () => {
  const runs = [
    { id: 'initial' },
    { id: 'retry1', network_source_run: 'initial', retained_case_ids: ['a'] },
    { id: 'retry2', network_source_run: 'retry1', retained_case_ids: ['a', 'b'] },
  ]
  assert.equal(evidenceRun(runs, runs[2], 'a'), 'initial')
  assert.equal(evidenceRun(runs, runs[2], 'b'), 'retry1')
  assert.equal(evidenceRun(runs, runs[2], 'c'), 'retry2')
})

test('workflow retains the blocked stage and reserves completion for an actual release', () => {
  for (const [stage, status, label] of [
    ['analysis', 'blocked', '需求评估'], ['planning', 'paused', '测试设计'],
    ['generation', 'running', '测试设计'], ['review', 'blocked', '用例复核'],
    ['admission', 'running', '用例复核'], ['execution', 'running', '测试执行'],
    ['execution', 'waiting_fix', '缺陷与报告'], ['execution', 'returned', '缺陷与报告'],
    ['execution', 'awaiting_signoff', '人工准出'],
  ]) assert.equal(stages[position(stage, status)], label)
  assert.equal(position('execution', 'released'), stages.length)
  assert(position('execution', 'stale') < stages.length)
})

test('clarifications pair only matching recent questions with the ordered answers, including repeated answers', () => {
  const answers = ['保留原值', '返回 200', '保留原值']
  const legacy = answers.map(answer => ({ answer }))
  assert.deepEqual(clarificationHistory({ answers }), legacy)
  const record = { stage: 'review', questions: ['字段如何处理？'], answer: '保留原值' }
  assert.deepEqual(clarificationHistory({ answers, clarifications: [record] }), [
    ...legacy.slice(0, 2), { ...record, stage: '用例复核' },
  ])
  assert.deepEqual(clarificationHistory({ answers, clarifications: [{ ...record, answer: '不匹配' }] }), legacy)
})

test('only an explicit server decision permits continuing a blocked design without a new answer', () => {
  const delegation = { stage: 'review', questions: ['请确认返回字段。'], can_continue: true }
  const cycle = { status: 'blocked', delegation }
  assert.deepEqual(designContinuation(cycle), { action: 'continue_design' })
  for (const status of ['queued', 'running', 'paused', 'stale', 'waiting_login', 'awaiting_signoff', 'released']) {
    assert.equal(designContinuation({ ...cycle, status }), undefined)
  }
  assert.equal(designContinuation({ ...cycle, delegation: { ...delegation, stage: 'execution' } }), undefined)
  for (const can_continue of [false, undefined, 'true']) {
    assert.equal(designContinuation({ ...cycle, delegation: { ...delegation, can_continue } }), undefined)
  }
  assert.deepEqual(designContinuation({ ...cycle, delegation: { stage: 'review', questions: [] } }), { action: 'retry' })
})

test('evidence locations count code points and restart line numbers at each answer', () => {
  const requirement = '📦\n配送到家'
  const answers = ['武汉\n广州', '👋\n上海']
  const lines = sourceLines({ requirement, answers })
  const brief = [...[requirement, ...answers].join('\n')]
  assert.equal(lines[brief.indexOf('配')], 2)
  assert.equal(lines[brief.indexOf('武')], 1)
  assert.equal(lines[brief.indexOf('广')], 2)
  assert.equal(lines[brief.indexOf('👋')], 1)
  assert.equal(lines[brief.indexOf('上')], 2)
})

async function componentRenderer(t, name) {
  const path = require('node:path')
  const root = path.resolve(__dirname, '../../apps/portal')
  const portal = require('node:module').createRequire(path.join(root, 'package.json'))
  const { createElement } = portal('react')
  const { renderToStaticMarkup } = portal('react-dom/server')
  const server = await portal('vite').createServer({
    root, configFile: false, server: { middlewareMode: true, hmr: false, ws: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  })
  t.after(() => server.close())
  const component = await server.ssrLoadModule('/src/personal/' + name + '.tsx')
  return props => renderToStaticMarkup(createElement(component[name], props))
}

async function progressRenderer(t) {
  const render = await componentRenderer(t, 'DelegateProgress')
  return cycle => render({ cycle, disabled: false })
}

test('P24 preserves P23 mixed network diagnostics and offers a normal retry with no new origin grants', async t => {
  const render = await componentRenderer(t, 'BrowserOrigins')
  const origin = 'https://api.example.org'
  const denied = { step: 1, origin, resource_type: 'fetch', method: 'POST', severity: 'blocked', phase: 'prepare', grantable: true }
  const other = { ...denied, grantable: false, resource_type: 'other', method: 'GET', phase: 'open' }
  const image = { ...denied, origin: 'https://images.example.org', method: 'GET', resource_type: 'image', severity: 'warning', phase: 'open' }
  const cases = [{ case_id: 'a', number: 'TC-01' }, { case_id: 'b', number: 'TC-02' }]
  const cycle = {
    status: 'blocked', revision: 3, cases, allow_writes: true, origin: 'https://app.example.org',
    runs: [{ id: 'run1', results: cases.map(item => ({ ...item, status: 'unverified', network: [denied, other, image] })) }],
    pending_origins: [origin], origin_confirm_repeat: true, can_authorize_origins: true,
    browser_origins: ['https://static.example.org'],
  }
  const html = render({ cycle })
  assert.match(html, /旧版额外服务授权记录 · https:\/\/static.example.org（仅供查阅）/)
  assert.match(html, /第 1 步 · 准备会话 · POST · 接口 · Fetch · TC-01、TC-02/)
  assert.match(html, /第 1 步 · 打开页面 · GET · 其他资源 · TC-01、TC-02/)
  assert.match(html, /已跳过非关键资源 · https:\/\/images.example.org · 第 1 步 · 打开页面 · GET · 图片/)
  assert.match(html, /旧版浏览器请求曾受阻.*无需补充服务授权.*重试当前构建.*重新执行全部已纳入用例.*可能重复写入/s)
  assert.doesNotMatch(html, /不可追加授权|补充浏览器访问授权|<input|<textarea|href=/)
  const readOnly = render({ cycle: { ...cycle, allow_writes: false } })
  assert.match(readOnly, /重试当前构建/)
  assert.doesNotMatch(readOnly, /可能重复写入/)
  for (const change of [{ status: 'released' }, { stale_reason: '需求已变更' }, { signature: {} }]) {
    assert.doesNotMatch(render({ cycle: { ...cycle, ...change } }), /重试当前构建|补充浏览器访问授权|<textarea/)
  }
  const discovery = render({ cycle: { ...cycle, runs: [{ results: [], exploration_network: [other] }] } })
  assert.match(discovery, /可在本周期继续测试准备.*GET · 其他资源/s)
  assert.doesNotMatch(discovery, /重试当前构建|可能重复写入/)
  const original = { ...cases[0], status: 'unverified', steps: [
    { method: 'UI', actual: '页面请求超出授权的测试环境，已阻止访问。' },
  ] }
  const legacy = render({ cycle: { ...cycle, runs: [{ results: [original] }] } })
  assert.match(legacy, /重试当前构建.*旧版未记录请求来源 · TC-01/s)
  const fresh = { cases, runs: [...cycle.runs, { results: [] }] }
  assert.equal(render({ cycle: fresh }), '')
})

test('P24 autonomous setup explains native page requests independently of the write grant', async t => {
  global.document = { querySelector: () => ({ content: '' }) }
  t.after(() => { delete global.document })
  const render = await componentRenderer(t, 'AutoCycleSetup')
  const html = render({ projectId: 'test' })
  assert.match(html, /允许 Agent 在当前测试环境执行写入或删除操作/)
  assert.match(html, /页面发起的请求由浏览器按原生规则处理.*即使 Agent 只读，页面也可能自动提交数据/s)
  assert.doesNotMatch(html, /额外服务来源|仅允许 GET|仅限只读请求/)
})

test('P14 shows independent design batches and retries, retaining every batch and its original condition IDs', async t => {
  const render = await componentRenderer(t, 'PlanningBatches')
  assert.equal(render({ batches: [] }), '')
  const batches = Array.from({ length: 60 }, (_, i) => ({
    id: 'b' + i, status: 'completed', attempts: 1, criteria: ['AC-' + (i + 1)], points: 3, activity_id: 'job' + i,
  }))
  batches[0].attempts = 2
  batches[0].criteria = ['AC-001', 'AC-002', 'AC-004']
  batches[1].status = 'running'
  Object.assign(batches[2], { status: 'retrying', issue: '纠正格式' })
  batches[3].status = 'fallback'
  Object.assign(batches[4], { status: 'blocked', issue: '模型响应未知' })
  Object.assign(batches[5], { status: 'pending', activity_id: undefined })
  const panel = render({ batches, planning: true })
  assert.match(panel, /已处理 56\/60 批 · 设计中 1 · 局部纠错中 1 · 转入原文推导 1 · 受阻 1/)
  assert.match(panel, /重试后完成.*3 个测试点.*已尝试 2 次.*纠正格式.*模型响应未知/s)
  assert.match(panel, /仅看未处理完的批次.*AC-001、AC-002、AC-004.*查看 AC-60 节点输出/s)
  assert.doesNotMatch(panel, /查看 AC-6 节点输出|授权重试|提交并继续/)
  const history = render({ batches: batches.slice(0, 1), planning: false })
  assert.doesNotMatch(history, /<details[^>]* open|仅看未处理完/)
  assert.match(history, /已处理 1\/1 批.*查看 AC-001 至 AC-004 节点输出/s)
})

test('P14 keeps the scope editor open for additional points above the old outline limit', async t => {
  const render = await componentRenderer(t, 'ScopeEditor')
  const scope = Array.from({ length: 25 }, (_, i) => ({ title: '测试' + i, criteria: [1], included: true }))
  const panel = render({ design: { scope, criteria: ['查询记录'] }, busy: false, dirty: false })
  assert.match(panel, /已选 25\/25/)
  assert.match(panel, /<button type="button"><i>add<\/i>新增测试点/)
})

const pending = [
  { id: 'Q-001', question: '保存成功以什么为准？', kind: 'conflict', reason: '请求成功与更新成功并不等价。',
    options: ['请求成功', '更新成功'], multiple: false, recommendation: '更新成功', criteria: ['AC-003'] },
  { id: 'Q-002', question: '哪些范围需要覆盖？', kind: 'missing', reason: '缺少验收范围。',
    options: ['新建', '已有会话'], multiple: true, recommendation: '', criteria: [] },
  { id: 'Q-003', question: '标题上限为多少？', kind: 'missing', reason: '缺少标题长度上限。',
    options: [], multiple: false, recommendation: '', criteria: [] },
]

test('P13 sends only explicit answers to the current question IDs, independently of input order', () => {
  const drafts = new Map([['old', { selected: [], text: '上一轮内容' }]])
  assert.deepEqual(collectReplies(pending, drafts), pending.map(({ id }) => ({ id, answer: '' })))
  drafts.set('Q-003', { selected: [], text: ' 50 个字符 ' })
  const multi = pending[1]
  let choices = selectReply({ selected: [], text: '不含临时会话' }, multi, '已有会话')
  choices = selectReply(choices, multi, '新建')
  drafts.set(multi.id, choices)
  drafts.set('Q-001', selectReply({ selected: [], text: '' }, pending[0], pending[0].recommendation))
  assert.deepEqual(collectReplies(pending, drafts), [
    { id: 'Q-001', answer: '更新成功' }, { id: 'Q-002', answer: '新建\n已有会话\n不含临时会话' },
    { id: 'Q-003', answer: '50 个字符' },
  ])
  drafts.set(multi.id, selectReply(choices, multi, '新建'))
  drafts.set('Q-001', selectReply(drafts.get('Q-001'), pending[0], '请求成功'))
  assert.deepEqual(collectReplies([multi, pending[0]], drafts), [
    { id: 'Q-002', answer: '已有会话\n不含临时会话' }, { id: 'Q-001', answer: '请求成功' },
  ])
})

test('P13 asks only unresolved questions, preserves decisions and surfaces coverage gaps after two rounds', async t => {
  const panel = await progressRenderer(t)
  const history = [
    { id: 'Q-100', question: '是否隐藏号码？', answer: '本轮排除隐藏能力' },
    { id: 'Q-200', question: '使用哪种语言？', answer: '中文' },
  ]
  const combined = history.map(r => r.answer).join('\n')
  const record = { stage: 'planning', questions: history.map(r => r.question), answer: combined, replies: history }
  const rule = { stage: 'planning', round: 1, criteria: [] }
  const data = {
    stage: 'analysis', design_revision: 1, requirement: '自动更新标题', criteria: [], risks: [], points: [],
    acceptance: [{ id: 'AC-003', status: 'conflict', statement: '标题需更新', reason: '更新成功的定义不清楚。', evidence: [] }],
    pending_decisions: pending, questions: pending.map(r => r.question), clarification_rounds: 1,
    answers: [combined], clarifications: [record], decisions: [
      { ...rule, ...history[0], source: 'user', status: 'excluded', reused_count: 2 },
      { ...rule, ...history[1], source: 'history', status: 'resolved' },
      { ...rule, ...history[1], source: 'automatic', status: 'superseded', answer: '英文', reused_count: 5 },
    ],
  }
  const cycle = { status: 'blocked', revision: 4, cases: [], delegation: data }
  assert.equal(preparationStatus(cycle), '待核对需求冲突')
  assert.equal(designContinuation({ ...cycle, delegation: { ...data, can_continue: true } }), undefined)
  assert.deepEqual(clarificationHistory(data)[0].replies, history)
  const markup = panel(cycle)
  assert.match(markup, /业务决策 · 已解决 1 项 · 已排除 1 项 · 复用历史澄清 3 次/)
  assert.match(markup, /你的回答 · 测试设计 · 第 1 轮 · 已复用 2 次/)
  assert.match(markup, /已被替代.*英文.*查看澄清记录.*Q-100 · 是否隐藏号码？.*你的回答 · 本轮排除隐藏能力.*Q-200.*你的回答 · 中文/s)
  const form = markup.slice(markup.indexOf('<fieldset'))
  assert.match(form, /第 2 轮澄清.*已回答 0 \/ 3.*Q-001.*需求冲突.*AC-003.*保存成功以什么为准？.*请求成功与更新成功并不等价。/s)
  assert.match(form, /查看关联的验收条件和原文证据.*标题需更新.*nasus 建议 · 更新成功.*采用建议.*多选.*自定义补充/s)
  assert.equal(form.match(/type="radio"/g).length, 2)
  assert.equal(form.match(/type="checkbox"/g).length, 2)
  assert.equal(form.match(/<textarea/g).length, 3)
  assert.doesNotMatch(form, /checked=|Q-100|Q-200|继续测试准备|从断点继续设计|按已有信息继续/)
  assert.match(form, /disabled="">提交并继续/)
  const deferred = { ...data, clarification_rounds: 2, deferred_questions: ['缺少标题长度上限'] }
  assert.equal(preparationStatus({ ...cycle, delegation: deferred }), '待核对规则')
  const followUp = panel({ ...cycle, delegation: deferred })
  assert.match(followUp, /存在覆盖缺口，不能准出.*补充待核对规则/s)
  assert.doesNotMatch(followUp, /第 3 轮澄清/)
  const partial = panel({ ...cycle, status: 'running', delegation: { ...deferred, stage: 'execution' } })
  assert.match(partial, /查看未覆盖的规则.*缺少标题长度上限/s)
  assert.doesNotMatch(partial, /提交并继续|textarea/)
})

test('P14 lets the server reclassify an old technical question without requesting another answer', async t => {
  const panel = await progressRenderer(t)
  const question = '第 15 条验收条件缺少可执行步骤，请明确操作与预期。'
  const delegation = {
    stage: 'planning', requirement: '仅上传文件时保留已有标题', answers: ['保留已有会话'],
    questions: [question], pending_decisions: [{ ...pending[2], id: 'Q-011', question, criteria: ['AC-015'] }],
    issue: '已核对之前的回答，仍无法确定以下规则。', points: [], criteria: [], risks: [],
    can_recheck: true, can_redesign: true, deferred_questions: [question],
  }
  const cycle = { status: 'blocked', revision: 5, allow_writes: true, cases: [], delegation }
  assert.equal(preparationStatus(cycle), '可重新推导测试设计')
  assert.deepEqual(designContinuation(cycle), { action: 'continue_design' })
  const result = panel(cycle)
  assert.match(result, /保留已有会话.*推导操作与预期.*模型调用可能计费.*允许写入.*重新推导测试设计/s)
  assert.doesNotMatch(result, /提交并继续|textarea|仍无法确定|请明确操作与预期|查看未覆盖的规则/)
  for (const changes of [{ can_recheck: false }, { can_redesign: undefined }, { can_redesign: 'true' },
    { response_unknown: true }, { requires_new_cycle: true }]) {
    const altered = { ...cycle, delegation: { ...delegation, ...changes } }
    assert.equal(designContinuation(altered), undefined)
    assert.doesNotMatch(panel(altered), /重新推导测试设计/)
  }
  assert.doesNotMatch(panel({ ...cycle, status: 'running' }), /重新推导测试设计/)
})

test('P14 distinguishes inferred steps and unsupported scenarios from actual results and business questions', async t => {
  const panel = await progressRenderer(t)
  const requirement = '显示订单\n上传附件'
  const original = (id, quote, start) => ({
    id, statement: quote, status: 'verified',
    evidence: [{ quote, source: '需求原文', start, end: start + quote.length }],
  })
  const delegation = {
    stage: 'execution', requirement, design_revision: 1, criteria: ['显示订单'], risks: [], points: [],
    answers: [], questions: [], acceptance: [original('AC-016', '显示订单', 0)],
    strategies: [
      { id: 'AC-015', source: 'model', status: 'unsupported', reason: '当前环境无法模拟上传' },
      { id: 'AC-016', source: 'local', status: 'designed', reason: '已识别查询控件',
        action: '点击“查询”', expected: '显示订单' },
    ],
    deferred_questions: ['AC-015 无法上传'],
    deferred_criteria: [{ card: original('AC-015', '上传附件', 5), rule: '上传附件' }],
  }
  const cycle = { status: 'blocked', cases: [], revision: 1, delegation }
  const partial = panel(cycle)
  assert.equal(preparationStatus(cycle), '覆盖不完整')
  assert.match(partial, /自主测试设计 · 已补全 1 项 · 受限 1 项/)
  assert.match(partial, /AC-015.*执行能力受限.*模型推导.*无法模拟上传.*需求原文 · 第 2 行.*上传附件/s)
  assert.match(partial, /AC-016.*已补全设计.*本机规则.*操作.*点击“查询”.*预期.*显示订单.*需求原文 · 第 1 行/s)
  assert.match(partial, /1 项验收条件未纳入本轮执行.*不能准出.*查看未覆盖的场景和原因.*AC-015 无法上传/s)
  assert.doesNotMatch(partial, /已执行可独立核验|待补充需求|业务信息缺失|提交并继续|textarea/)
  const limited = { ...cycle, delegation: { ...delegation, stage: 'planning', issue: '暂不支持该执行操作。' } }
  assert.equal(preparationStatus(limited), '测试设计受限')
  assert.deepEqual(designContinuation(limited), { action: 'retry' })
  const blocked = panel(limited)
  assert.match(blocked, /当前没有可独立执行的场景.*暂不支持该执行操作.*从断点继续设计/s)
  assert.doesNotMatch(blocked, /textarea|提交并继续|补充待核对规则/)
  const mixed = panel({ ...cycle, delegation: { ...limited.delegation, issue: '', pending_decisions: [pending[0]],
    questions: [pending[0].question], strategies: [...delegation.strategies,
      { id: 'AC-003', source: 'model', status: 'pending', reason: '保存判定不一致' }] } })
  assert.match(mixed, /待核对 1 项.*第 1 轮澄清.*已回答 0 \/ 1.*Q-001.*需求冲突/s)
  assert.equal(mixed.match(/<textarea/g).length, 1)
  assert.doesNotMatch(mixed, /继续测试准备|从断点继续设计/)
})

test('P15 keeps corrected implementations and node history separate from business rules and actual results', async t => {
  const render = await componentRenderer(t, 'DelegateProgress')
  const rule = '查询后应显示订单号'
  const id = 'AC-005'
  const card = { id, statement: rule, status: 'verified', evidence: [] }
  const fault = { attempt: 1, activity_id: 'n1', code: 'control', reason: '第 1 步控件未匹配', suggestion: '重新定位查询控件' }
  const strategy = { ...fault, id, history: [fault], attempts: 1, source: 'model', status: 'retrying' }
  const delegation = { stage: 'planning', requirement: rule, design_revision: 1, criteria: [rule], risks: [], points: [],
    answers: [], questions: [], acceptance: [card], strategies: [strategy] }
  const cycle = { status: 'running', cases: [], revision: 1, delegation }
  const panel = () => render({ cycle, disabled: false, inspect() {} })
  const retrying = panel()
  assert.match(retrying, /自主纠错中 1 项.*业务规则.*查询后应显示订单号.*第 1 步控件未匹配.*建议 · 重新定位查询控件/s)
  assert.equal(retrying.match(/第 1 步控件未匹配/g).length, 1)
  assert.doesNotMatch(retrying, /待核对|执行通过|提交并继续|textarea|继续测试准备|从断点继续设计/)
  Object.assign(strategy, { status: 'designed', attempts: 2, activity_id: 'n2', action: '点击查询按钮',
    expected: '显示订单号', reason: '已核对控件', suggestion: '' })
  const scene = { id, rule, status: 'ready', depends_on: ['AC-001'], code: 'ready', reason: '已核对依赖。' }
  delegation.scenarios = [scene]
  const corrected = panel()
  assert.match(corrected, /场景依赖与执行策略.*已尝试 2 次.*查看 AC-005 策略节点输出.*业务规则.*前置场景.*AC-001.*测试操作.*点击查询按钮.*预期结果.*显示订单号/s)
  assert.match(corrected, /自主纠错记录 · 1 条.*第 1 次 · 第 1 步控件未匹配.*查看 AC-005 第 1 次推导的节点输出.*调整方向 · 重新定位查询控件/s)
  assert.doesNotMatch(corrected, /执行通过|提交并继续|textarea/)
  delegation.stage = 'execution'
  Object.assign(scene, { execution_status: 'blocked', activity_id: 'n3', execution_reason: '前置场景 AC-001 断言失败，未执行后续操作。' })
  assert.match(panel(), /执行受阻.*查看 AC-005 策略节点输出.*查看 AC-005 执行节点输出.*本轮执行 · 前置场景 AC-001 断言失败/s)
  scene.execution_status = 'passed'
  assert.match(panel(), /执行通过/)
  assert.doesNotMatch(panel(), /前置场景 AC-001 断言失败/)
})

test('P15 isolates dependencies by AC id, preserves the surviving steps and retains the signoff warning', async t => {
  const render = await progressRenderer(t)
  const all = Array.from({ length: 50 }, (_, i) => ({
    id: 'AC-' + String(i + 1).padStart(3, '0'), statement: '业务规则 ' + (i + 1), status: 'verified', evidence: [],
  }))
  const scenes = all.map(({ id, statement }) => ({ id, rule: statement, status: 'ready', code: 'ready', depends_on: [], reason: '' }))
  Object.assign(scenes[0], { status: 'blocked', reason: 'AC-001 · 不支持上传文件', code: 'unsupported' })
  Object.assign(scenes[1], { status: 'dependent', depends_on: ['AC-001'], reason: '上传未完成，无法回读', code: 'dependency_blocked' })
  scenes[2].execution_status = 'failed'
  scenes[49].execution_status = 'running'
  const partial = all.slice(2)
  const delegation = { stage: 'execution', requirement: '核对订单', design_revision: 1, criteria: partial.map(c => c.statement),
    answers: [], questions: [], risks: [], points: [], acceptance: partial, scenarios: scenes,
    coverage: [{ criterion: '业务规则 50', checks: [{ case_id: 'c1', step: 1 }] }],
    strategies: [{ id: 'AC-050', status: 'designed', source: 'local', reason: '已核对' },
      { id: 'AC-001', status: 'unsupported', source: 'model', reason: '不支持上传文件' }],
    deferred_criteria: [all[1], all[0]].map(card => ({ card, rule: card.statement })),
  }
  const cycle = { status: 'blocked', revision: 2, delegation,
    cases: [{ case_id: 'c1', number: 'TC-050', content: { steps: [{ action: '点击刷新', expected: '显示订单' }] } }] }
  const rows = scenarioRows(delegation)
  assert.equal(rows.length, 50)
  assert.equal(rows[0].card, all[0])
  assert.equal(rows[1].strategy, undefined)
  assert.equal(rows.at(-1).strategy, delegation.strategies[0])
  assert.deepEqual(rows.filter(r => r.attention).map(r => r.id), ['AC-001', 'AC-002', 'AC-003'])
  assert(hasCoverageGap(delegation))
  assert.equal(preparationStatus(cycle), '覆盖不完整')
  delegation.deferred_questions = [scenes[0].reason]
  const markup = render(cycle)
  assert.match(markup, /场景依赖与执行策略 · 共 50 项 · 已隔离 1 项 · 前置受限 1 项 · 执行异常 1 项/)
  assert.match(markup, /仅看异常和待处理场景 · 3.*AC-001.*不支持上传文件.*AC-002.*前置场景受限.*AC-001.*上传未完成，无法回读.*执行失败/s)
  assert.equal(markup.match(/不支持上传文件/g).length, 1)
  assert.match(markup, /AC-050.*执行中.*测试操作与预期 · 1 步.*TC-050.*点击刷新.*显示订单/s)
  assert.match(markup, /2 项验收条件未纳入本轮执行，存在覆盖缺口，不能准出/)
  assert.doesNotMatch(markup, /提交并继续|textarea|授权重试|查看未覆盖的场景和原因/)
})

test('P16 lists every restricted AC ahead of surviving writes, including late execution limits', async t => {
  const render = await progressRenderer(t)
  const scenarios = Array.from({ length: 12 }, (_, i) => ({
    id: 'AC-' + String(i + 1).padStart(3, '0'), rule: '核对标题 ' + i,
    access: 'write', status: i ? 'blocked' : 'ready', depends_on: [], code: i ? 'unsupported' : 'ready',
    reason: i ? '无法核对条件 ' + i : '操作已复核', suggestion: i ? '检查格式 ' + i : '',
  }))
  const delegation = { stage: 'execution', requirement: '核对标题', design_revision: 1,
    criteria: [], answers: [], questions: [], risks: [], points: [], scenarios }
  const cycle = { status: 'blocked', revision: 2, delegation, cases: [] }
  const markup = render(cycle)
  assert.match(markup, /受限场景及原因 · 11 项.*AC-002.*检查格式 1.*AC-012.*无法核对条件 11.*其余场景 · 1 项.*AC-001.*涉及写入/s)
  assert.equal(markup.match(/无法核对条件 /g).length, 11)
  Object.assign(scenarios[0], { execution_status: 'blocked', execution_reason: '缺少可观察的回复' })
  assert.match(render(cycle), /受限场景及原因 · 12 项.*缺少可观察的回复/s)
})

test('P17 keeps different contributors and retries separate even when their paths and labels match', () => {
  const first = { activity_id: 'a', node: '测试设计', role: 'generator', path: '$.points[0].analysis',
    action: 'filtered', category: '冗余字段', reason: '附加说明' }
  const second = { ...first, activity_id: 'b' }
  const events = [first, { ...first, path: '$.points[1].analysis' }, second, { ...first, action: 'retry' },
    { ...first, action: 'retry' }, { ...second, action: 'isolated' }, { ...first, action: 'recovered' }]
  const { rows, counts } = diagnosticHistory(events)
  assert.deepEqual(counts, { filtered: 3, retry: 2, isolated: 1, recovered: 1, blocked: 0 })
  assert.deepEqual(rows.map(r => [r.event.activity_id, r.index]), [
    ['a', 6], ['b', 5], ['a', 4], ['a', 3], ['b', 2], ['a', 0],
  ])
  assert.deepEqual(rows.at(-1).paths, ['$.points[0].analysis', '$.points[1].analysis'])
  assert.equal(events[0], first)
})

test('P17 node logs classify field events without showing the internal event payload', () => {
  for (const action of ['filtered', 'retry', 'recovered', 'blocked', 'isolated']) {
    assert.deepEqual(fieldNotice(JSON.stringify({ action, value: 'internal' })), {
      kind: 'model.field', detail: '', problem: action === 'blocked' || action === 'isolated',
    })
  }
  assert.deepEqual(fieldNotice('{"action":'), { kind: 'model.field', detail: '', problem: false })
})

test('P18 resets preparation on target changes and never infers consent from project defaults', () => {
  const settings = fromDefaults({ url, prepare_sessions: true, allow_writes: true })
  assert.equal(requestFor('p1', design, settings).prepare_sessions, undefined)
  const prepared = { ...settings, allow_writes: true, prepare_sessions: true }
  assert.equal(requestFor('p1', design, prepared).prepare_sessions, true)
  assert.equal(changeAddress(prepared, 'https://qa.example.org/other').prepare_sessions, false)
  assert.equal(requestFor('p1', design, { ...prepared, allow_writes: false }).prepare_sessions, undefined)
})

test('P18 shows real prerequisites, isolated resource plans and transitive failure impact separately', async t => {
  const render = await progressRenderer(t)
  const data = { stage: 'planning', requirement: '发送测试消息', design_revision: 2,
    criteria: ['发送测试消息'], answers: [], questions: [], risks: [], points: [],
    impacts: [{ reason: '测试会话不唯一', roots: ['AC-001'], affected: ['AC-002', 'AC-003'] }],
    scenarios: [{ id: 'AC-002', rule: '续问', depends_on: ['AC-001'], status: 'dependent',
      environment: { instance: 'AC-001', mode: 'continue' }, reason: '前置未通过' }] }
  const html = render({ status: 'running', revision: 1, cases: [], delegation: data })
  assert.match(html, /受限根因及影响范围.*直接影响 1 项 · 连带影响 2 项.*测试会话不唯一.*AC-002、AC-003/s)
  assert.match(html, /前置场景.*AC-001.*环境计划.*续用前置测试会话 · 实例 AC-001/s)
})

test('P18 confirmation is scoped to a current cycle, disabled by default, and concealed while pending', async t => {
  const render = await progressRenderer(t)
  const data = { stage: 'planning', requirement: '发送消息后检查标题', design_id: 'req', design_revision: 4,
    criteria: [], answers: [], questions: [], risks: [], points: [], issue: '' }
  const cycle = { status: 'running', revision: 2, origin: 'https://qa.example', entry_path: '/chat', build: 'qa-v6',
    delegation: data, runs: [{ id: 'run1' }], cases: [] }
  assert.doesNotMatch(render(cycle), /补充写入授权/)
  const shown = { ...cycle, can_grant_writes: true }
  const panel = render(shown)
  assert.match(panel, /补充写入授权.*需求 v4.*构建 qa-v6.*qa\.example\/chat.*合成测试消息.*授权 Agent 在本需求及其回归中写入和删除数据/s)
  assert.match(panel, /disabled="">确认补充授权并继续/)
  const extended = render({ ...shown, browser_origins: ['https://api.example.org'] })
  assert.match(extended, /页面发起的请求由浏览器按原生规则处理.*授权 Agent 在本需求及其回归中写入和删除数据/s)
  assert.doesNotMatch(extended, /同源范围内|额外来源|api.example.org/)
  assert.doesNotMatch(render({ ...shown, stale_reason: '已变化' }), /确认补充授权并继续/)
  assert.doesNotMatch(render({ ...shown, signature: {} }), /确认补充授权并继续/)
  const waiting = render({ ...shown, write_grant_pending: true })
  assert.match(waiting, /已收到补充授权.*安全检查点/s)
  assert.doesNotMatch(waiting, /确认补充授权并继续/)
})

test('P17 exposes only safe diagnostic paths and explanations, linked to node output without granting a new action', async t => {
  const render = await componentRenderer(t, 'DelegateProgress')
  const data = { stage: 'planning', requirement: '上传后检查标题', design_revision: 1,
    criteria: [], answers: [], questions: [], risks: [], points: [], issue: '' }
  const cycle = { status: 'running', revision: 2, delegation: data, cases: [] }
  const panel = () => render({ cycle, disabled: false, inspect() {} })
  assert.doesNotMatch(panel(), /模型输出处理/)
  data.field_diagnostics = []
  assert.doesNotMatch(panel(), /模型输出处理/)
  const event = { activity_id: 'a', node: '自主测试设计', role: 'generator', path: '$.strategies[2].analysis',
    action: 'filtered', category: '附加说明', reason: '已移除多余的分析字段', value: 'private-value' }
  data.field_diagnostics.push(event)
  const cleaned = panel()
  assert.match(cleaned, /模型输出处理.*已过滤 1 次.*自主测试设计.*用例生成.*附加说明.*已移除多余的分析字段.*\$\.strategies\[2\]\.analysis/s)
  assert.doesNotMatch(cleaned, /dgFields" open|private-value|隐藏已过滤的字段|授权重试|textarea/)
  data.field_diagnostics.push({ ...event, action: 'retry', activity_id: 'b', path: '$.items[3].steps',
    category: '额外操作', reason: '按原范围纠正当前项' },
  { ...event, action: 'isolated', activity_id: 'c', path: '$.items[3].steps',
    category: '额外操作', reason: 'AC-004 未通过复核' })
  const limited = panel()
  assert.match(limited, /dgFields" open.*自动纠错 1 次.*已隔离 1 次.*隐藏已过滤的字段/s)
  assert.match(limited, /查看第 3 条记录对应的自主测试设计节点输出.*AC-004 未通过复核.*\$\.items\[3\]\.steps.*按原范围纠正当前项/s)
  assert.doesNotMatch(limited, /private-value|授权重试|textarea|允许写入/)
  data.field_diagnostics = [{ ...event, action: 'blocked', role: 'reviewer', node: '独立复核',
    category: '敏感字段', path: '$.headers', reason: '含受限内容，已停止自动推进' }]
  cycle.status = 'blocked'
  const blocked = panel()
  assert.match(blocked, /dgFields" open.*已拦截 1 次.*独立复核.*复核.*敏感字段.*\$\.headers/s)
  assert.equal((blocked.match(/继续测试准备/g) ?? []).length, 1)
  assert.doesNotMatch(blocked, /private-value|textarea|允许写入/)
})

test('the shared progress panel presents current questions, prior replies and optional continuation separately', async t => {
  const panel = await progressRenderer(t)
  const data = {
    stage: 'planning', design_revision: 1, requirement: '查询配送范围', criteria: [], risks: [], points: [],
    questions: ['检查哪个字段？', '预期取值是什么？'], issue: '本轮仍缺少判定依据',
    answers: ['上海', '仅检查配送'], clarifications: [
      { stage: 'analysis', questions: ['检查哪些业务？'], answer: '仅检查配送' },
    ],
  }
  function render(options, status = 'blocked') {
    const cycle = { status, cases: [], revision: 3, delegation: { ...data, ...options } }
    return panel(cycle)
  }
  const offered = render({ can_continue: true })
  assert.match(render({ can_recheck: true }), /复核已有澄清记录.*复核已有回答/s)
  assert.match(offered, /已补充 2 次/)
  assert.match(offered, /上海.*第 2 轮.*需求评估.*检查哪些业务？.*仅检查配送/s)
  assert.equal(offered.match(/仅检查配送/g).length, 1)
  assert.match(offered, /可以按已有信息继续.*上次评估的问题（无需重复回答）.*检查哪个字段？.*预期取值是什么？/s)
  assert.doesNotMatch(offered, /第 3 轮澄清/)
  assert.match(offered, /可以不补充.*原授权.*全部校验/s)
  assert.doesNotMatch(offered, /已识别出可执行的只读请求/)
  assert.match(offered, /<button type="button" class="primary">按已有信息继续<\/button>/)
  assert.match(offered, /disabled="">提交并继续/)
  assert.doesNotMatch(offered, /继续测试准备|从断点继续设计/)
  const legacy = render({ clarifications: undefined })
  assert.match(legacy, /第 3 轮澄清 · 2 项待核对.*本轮仍缺少判定依据.*检查哪个字段？.*预期取值是什么？/s)
  assert.match(legacy, /上海.*仅检查配送/s)
  assert.doesNotMatch(legacy, /按已有信息继续|继续测试准备|从断点继续设计|检查哪些业务？/)
  const retry = render({ questions: [], issue: '模型响应未知' })
  assert.match(retry, /模型响应未知.*重复计费.*确认重试模型调用/s)
  assert.doesNotMatch(retry, /按已有信息继续|提交并继续|textarea/)
  assert.match(render({ questions: [], issue: '运行中断', response_unknown: true }), /重复计费/)
  const known = render({ questions: [], issue: '验收条件缺少对应的需求原文。', response_unknown: false })
  assert.match(known, /从未完成的节点继续.*模型调用可能计费/s)
  assert.doesNotMatch(known, /重复计费|结果未知/)
  const permission = render({ requires_new_cycle: true, issue: '没有写入权限' })
  assert.match(permission, /没有写入权限.*打开原需求/s)
  assert.doesNotMatch(permission, /提交并继续|继续测试准备|从断点继续设计|textarea/)
  const resumed = render({ can_continue: true }, 'running')
  assert.match(resumed, /查看澄清记录/)
  assert.doesNotMatch(resumed, /按已有信息继续|提交并继续|textarea/)
})

test('P7 separates each reviewed statement from evidence and surfaces only business gaps in clarification', async t => {
  const panel = await progressRenderer(t)
  const original = '📦\n展现配送范围'
  const answer = '不能配送到上海'
  const start = Array.from(original).length + 1
  const evidence = [
    { source: '需求原文', start: 2, end: start - 1, quote: '展现配送范围' },
    { source: '第 1 次补充', start, end: start + answer.length, quote: answer },
  ]
  const accepted = { id: 'AC-001', statement: '显示可配送城市', evidence, reason: '两段原文一致', status: 'verified' }
  const fallback = { id: 'AC-002', statement: '展现配送范围', evidence: evidence.slice(0, 1), reason: '保留原始限制', status: 'fallback' }
  const disputed = { id: 'AC-003', statement: '配送城市限制', evidence, status: 'conflict', reason: '广州与上海的规则冲突' }
  const gap = { id: 'AC-004', statement: '订单超时处理', evidence: [], status: 'missing', reason: '未给出超时分钟数' }
  const data = {
    stage: 'analysis', design_revision: 1, requirement: original, criteria: ['配送', '范围', '城市', '超时'],
    acceptance: [accepted, fallback, disputed, gap], answers: [answer], risks: [], points: [],
    questions: ['AC-003 需求冲突 · 广州与上海的规则冲突', '未给出超时分钟数', '请补充加急订单的配送时间。'], issue: '请核对需求',
  }
  assert.equal(preparationStatus({ status: 'blocked', delegation: data }), '待核对需求冲突')
  assert.equal(preparationStatus({ status: 'blocked', delegation: { ...data, acceptance: [gap] } }), '待补充需求')
  assert.equal(preparationStatus({ status: 'running', delegation: data }), undefined)
  function render(options, status = 'blocked') {
    const cases = [{ case_id: 'shipping', number: 'TC-1', content: { steps: [{ expected: '显示城市' }] } }]
    const cycle = { status, cases, revision: 3, delegation: { ...data, ...options } }
    return panel(cycle)
  }
  const blocked = render({})
  assert.match(blocked, /1 项采用原文/)
  assert.match(blocked, /验收条件与原文证据.*AC-001.*语义一致.*显示可配送城市.*原文证据 · 2 段/s)
  assert.match(blocked, /AC-002.*已采用原文.*保留原始限制/s)
  const decision = blocked.slice(blocked.indexOf('<fieldset'))
  assert.match(decision, /AC-003.*需求冲突.*广州与上海的规则冲突.*需求原文 · 第 2 行.*展现配送范围.*第 1 次补充 · 第 1 行.*不能配送到上海/s)
  assert.match(decision, /AC-004.*业务信息缺失.*订单超时处理.*未给出超时分钟数.*提交并继续/s)
  assert.equal(decision.match(/广州与上海的规则冲突/g).length, 1)
  assert.equal(decision.match(/未给出超时分钟数/g).length, 1)
  assert.match(decision, /请补充加急订单的配送时间。/)
  assert.doesNotMatch(decision, /AC-001|AC-002|<details|重复计费|继续测试准备|从断点继续设计/)
  const complete = render({
    stage: 'execution', questions: [], criteria: ['配送'], acceptance: [accepted],
    coverage: [{ criterion: '配送', checks: [{ case_id: 'shipping', step: 1 }] }],
  }, 'running')
  assert.match(complete, /AC-001.*显示可配送城市.*TC-1 · 原用例第 1 步.*显示城市/s)
  assert.doesNotMatch(complete, /提交并继续|待核对的验收条件/)
  const old = render({ criteria: ['保留旧验收条件'], acceptance: undefined }, 'running')
  assert.match(old, /<li>保留旧验收条件<\/li>/)
  assert.doesNotMatch(old, /语义一致|原文证据/)
})

test('a delegated cycle keeps the node view until there is an actual browser case', () => {
  const cycle = { auto_ui: true, delegation: { stage: 'analysis' }, cases: [] }
  assert(!supportsBrowser(cycle))
  cycle.delegation.stage = 'execution'
  cycle.cases.push({ steps: [{ method: 'GET' }] })
  assert(!supportsBrowser(cycle))
  cycle.cases.push({ auto_ui: true, steps: [] })
  assert(supportsBrowser(cycle))
})

test('report coverage counts frozen criteria separately from case totals and individual assertions', () => {
  const cases = [{ case_id: 'a', number: 'TC-1' }, { case_id: 'b', number: 'TC-2' }]
  const check = { case_id: 'a', step: 1, assertions: [3, 4], status: 'passed' }
  const report = { total: 2, passed: 1, failed: 1, unverified: 0, coverage: [
    { criterion: '查询', status: 'passed', checks: [check] },
    { criterion: '保存', status: 'failed', checks: [check, { case_id: 'b', step: 2, assertions: [5], status: 'failed' }] },
    { criterion: '回读', status: 'unverified', checks: [] },
  ] }
  const first = reportCoverage(report, cases)
  assert.deepEqual(first.counts, { passed: 1, failed: 1, unverified: 1 })
  assert.deepEqual(first.rows[1].checks[0], { ...check, number: 'TC-1' })
  assert.equal(first.rows[1].checks[1].number, 'TC-2')
  assert.deepEqual(first.rows[2].checks, [])
  const next = reportCoverage({ coverage: report.coverage.slice(0, 1) }, cases)
  assert.deepEqual(next.counts, { passed: 1, failed: 0, unverified: 0 })
  assert.equal(reportCoverage({ coverage: [] }, cases), undefined)
  assert.equal(reportCoverage({}, cases), undefined)
})

test('design checks use the admitted case snapshot and original step numbers, independent of execution', () => {
  const cases = [
    { case_id: 'a', number: 'TC-1', content: { steps: [{ expected: '初始值' }, { expected: '已保存' }] },
      steps: [{ action: 'open' }, { action: 'click' }, { action: 'expect_text' }] },
    { case_id: 'b', number: 'TC-2', content: { steps: [{ expected: 'HTTP 200' }] } },
  ]
  const data = { p6: true, stage: 'execution', coverage: [
    { criterion: '保存', checks: [{ case_id: 'b', step: 1 }, { case_id: 'a', step: 2 }] },
    { criterion: '加载', checks: [{ case_id: 'a', step: 1 }] },
    { criterion: '缺失', checks: [{ case_id: 'a', step: 0 }, { case_id: 'a', step: 3 }, { case_id: 'other', step: 1 }] },
  ] }
  const links = designChecks(data, cases)
  assert.deepEqual(links.get('保存'), [
    { number: 'TC-2', step: 1, expected: 'HTTP 200' },
    { number: 'TC-1', step: 2, expected: '已保存' },
  ])
  assert.deepEqual(links.get('加载'), [{ number: 'TC-1', step: 1, expected: '初始值' }])
  assert.deepEqual(links.get('缺失'), [])
  assert.equal(designChecks({ ...data, stage: 'admission' }, cases), undefined)
  assert.equal(designChecks({ stage: 'execution' }, cases), undefined)
  assert.equal(designChecks({ ...data, coverage: [] }, cases), undefined)
})

test('inline activities track the selected run, retain node state, and exclude frame and dependency payloads', () => {
  const node = { activity_id: 'a', run_id: 'new', label: '需求评估', kind: 'activity.started', text: '读取需求' }
  assert.deepEqual(latestActivities([
    node, { ...node, activity_id: 'b', label: '历史检索' },
    { ...node, kind: 'progress', text: '分析中' },
    { ...node, kind: 'activity.dependencies', text: '关系图' },
    { ...node, kind: 'browser.frame', text: '画面' },
    { ...node, run_id: 'old', kind: 'activity.completed', text: '上轮结果' },
  ], 'new'), [
    ['a', { label: '需求评估', detail: '分析中', state: 'activity.started' }],
    ['b', { label: '历史检索', detail: '读取需求', state: 'activity.started' }],
  ])
})

test('concurrent output fragments stay with their own node and message', () => {
  const a = { activity_id: 'a', label: '分析', run_id: 'r', kind: 'output.delta', item_id: 'answer' }
  const b = { ...a, activity_id: 'b', label: '用例' }
  const updates = [{ ...a, text: '配送' }, { ...b, text: '校验' }, { ...a, text: '范围' }, { ...b, text: '地址' }]
  assert.deepEqual(latestActivities(updates, 'r').map(([, node]) => node.detail), ['校验地址', '配送范围'])
  assert.equal(latestActivities([...updates, { ...a, item_id: 'next', text: '已复核' }], 'r')[0][1].detail, '已复核')
})

test('P19 preparation diagnostics stay separate from execution and preserve retry and consent controls', async t => {
  const render = await progressRenderer(t)
  const preparation_report = {
    current: true, run_id: 'run1', at: '2026-01-01T01:00:00Z', stage: 'planning', direct: 2, dependent: 3,
    next_step: '先处理直接原因', markdown: '# 测试准备诊断报告\n\n待核对',
  }
  const cycle = {
    status: 'blocked', revision: 1, preparation_report, runs: [{ id: 'run1', report: null }], cases: [],
    origin: 'http://127.0.0.1', entry_path: '/chat', allow_writes: true, can_grant_writes: true,
    delegation: {
      stage: 'planning', design_revision: 1, requirement: '对话', risks: [], criteria: [], points: [],
      answers: [], questions: [], deferred_questions: ['尚未验证'], issue: '没有可执行场景',
    },
  }
  const page = render(cycle)
  assert.match(page, /测试准备诊断报告.*下载诊断报告.*本轮未执行用例，不能准出。直接受限 2 项，连带影响 3 项。.*先处理直接原因/s)
  assert.match(page, /补充独立会话准备授权.*确认补充授权并继续.*从断点继续设计/s)
  assert.doesNotMatch(page, /签署准出|已执行用例|本次运行满足客观检查条件/)
  const queued = render({ ...cycle, status: 'queued', preparation_report: { ...preparation_report, current: false } })
  assert.match(queued, /上次准备受阻时的诊断报告.*下载诊断报告/s)
  assert.match(queued, /历史快照，权限和结论以当前运行为准/)
  assert.doesNotMatch(page, /历史快照/)
  assert.doesNotMatch(queued, /本轮未执行用例|先处理直接原因|从断点继续设计|继续测试准备/)
  const running = render({ ...cycle, status: 'running', browser_authorized: true, prepare_sessions: true,
    delegation: { ...cycle.delegation, stage: 'execution' },
    preparation_report: { ...preparation_report, current: false, markdown: '只读授权' } })
  assert.match(running, /Agent 写入已授权 · 独立会话准备已授权.*历史快照/s)
  assert.doesNotMatch(running, /只读授权/)
})

test('a preparation stop names the rejected expectations beside retry without suggesting more grants', async t => {
  const render = await componentRenderer(t, 'DelegateProgress')
  const roots = ['AC-001', 'AC-002', 'AC-003']
  const cause = { code: 'expected_evidence', reason: '第 1 步预期未能在需求依据中定位。', suggestion: '逐字摘录本项预期。' }
  const delegation = {
    stage: 'planning', design_revision: 1, requirement: '对话', risks: [], criteria: [], points: [],
    answers: [], questions: [], deferred_questions: ['待核对'], issue: '执行能力受限，当前没有可独立执行的场景。共 3 项受限。',
    impacts: [{ ...cause, roots, affected: [] }],
    scenarios: roots.map(id => ({ id, status: 'blocked', depends_on: [], ...cause })),
    strategies: roots.map(id => ({ id, source: 'model', status: 'unsupported', attempts: 2, activity_id: id, ...cause })),
  }
  const cycle = {
    status: 'blocked', cases: [], runs: [{ id: 'run' }], allow_writes: true, prepare_sessions: true, delegation,
    preparation_report: { current: true, at: '2026-01-01T01:00:00Z', run_id: 'run', direct: 3, dependent: 0,
      next_step: '请先处理直接原因。', markdown: '# 诊断' },
  }
  const html = render({ cycle, inspect() {} })
  const decision = html.slice(html.indexOf('<fieldset class="dgNeed"'))
  assert.match(decision, /AC-001、AC-002、AC-003 · 第 1 步预期未能在需求依据中定位。.*expected_evidence.*AC-001 已尝试 2 次.*查看 AC-001 策略节点输出/s)
  assert.match(decision, /Agent 写入已授权 · 独立会话准备已授权.*对照验收原文.*已保留验收条件和已有回答.*按原授权自动执行.*从断点继续设计/s)
  assert.doesNotMatch(html, /补充写入授权|补充独立会话准备授权|请先处理直接原因|<textarea|重新评估需求|授权重试/)
  assert.match(decision, /测试设计受限 · 用例预期未匹配验收原文/)
  assert.doesNotMatch(decision, /当前没有可独立执行的场景/)
  assert.match(html, /查看全部原因与证据/)
})

test('legacy stops identify a direct cause before dependent rows and honor grant availability', async t => {
  const render = await progressRenderer(t)
  const delegation = {
    stage: 'planning', design_revision: 1, requirement: '发送消息', risks: [], criteria: [], points: [],
    answers: [], questions: [], deferred_questions: ['待核对'], issue: '当前没有可独立执行的场景。',
    scenarios: [
      { id: 'AC-001', status: 'dependent', depends_on: ['AC-002'], reason: '前置场景受限' },
      { id: 'AC-002', status: 'blocked', depends_on: [], code: 'write_denied', reason: 'AC-002 · 未授权写入。' },
    ],
  }
  const cycle = { status: 'blocked', cases: [], runs: [{ id: 'run' }], entry_path: '/chat', allow_writes: false, delegation }
  const decision = value => render(value).split('<fieldset class="dgNeed"').at(-1)
  assert.match(decision(cycle), /AC-002 · 未授权写入。.*连带影响 AC-001.*Agent 写入未授权 · 独立会话准备未授权/s)
  assert.doesNotMatch(decision(cycle), /补充写入授权|AC-002 · AC-002/)
  assert.match(decision({ ...cycle, can_grant_writes: true }), /核对上方“补充写入授权”/)
  assert.doesNotMatch(decision({ ...cycle, can_grant_writes: true, write_grant_pending: true }), /核对上方/)
  for (const changes of [
    { response_unknown: true }, { scenarios: [] }, { scenarios: [...delegation.scenarios,
      { id: 'AC-003', status: 'ready', depends_on: [], reason: '正常' }] },
  ]) {
    const partial = { ...delegation, issue: '模型调用中断。', ...changes }
    assert.doesNotMatch(decision({ ...cycle, delegation: partial }), /当前没有可独立执行的场景|诊断代码/)
  }
})

test('P20 stops identical retries but preserves the cause, model billing warning and real grant controls', async t => {
  const render = await progressRenderer(t)
  const blocked = { id: 'AC-001', status: 'blocked', depends_on: [], code: 'expected_evidence', reason: '未匹配原文。' }
  const delegation = {
    stage: 'planning', design_id: 'req', design_revision: 1, requirement: '对话', risks: [], criteria: [], points: [],
    answers: ['首次提问前会话无标题'], questions: [], scenarios: [blocked], recovery_exhausted: true,
    can_recheck: true, can_redesign: true, issue: '当前没有可独立执行的场景。',
  }
  const cycle = { status: 'blocked', cases: [], runs: [{ id: 'run' }], entry_path: '/chat', delegation }
  const page = render(cycle)
  assert.equal(preparationStatus(cycle), '已停止重复尝试')
  assert.equal(designContinuation(cycle), undefined)
  assert.match(page, /测试设计受限.*AC-001 · 未匹配原文。.*expected_evidence.*已停止重复尝试.*当前进度已保留.*查看原需求/s)
  assert.doesNotMatch(page, /重新推导测试设计|继续测试准备|从断点继续设计|可直接重试|确认重试模型调用|授权重试|<textarea/)
  const missing = { ...cycle, can_grant_writes: true, delegation: { ...delegation,
    scenarios: [{ ...blocked, code: 'write_denied', reason: '未授权写入。' }] } }
  assert.match(render(missing), /补充写入授权.*确认补充授权并继续.*核对上方“补充写入授权”/s)
  assert.equal(designContinuation(missing), undefined)
  const unknown = { ...cycle, delegation: { ...delegation, response_unknown: true } }
  assert.equal(preparationStatus(unknown), '模型响应未知')
  assert.match(render(unknown), /上次模型调用结果未知.*重复计费/s)
  assert.doesNotMatch(render(unknown), /确认重试模型调用|继续测试准备|从断点继续设计/)
  const resumed = { ...cycle, browser_authorized: true, allow_writes: true, prepare_sessions: true,
    delegation: { ...delegation, recovery_exhausted: false, can_recheck: false,
    can_redesign: false, deferred_questions: ['未验证'] } }
  assert.deepEqual(designContinuation(resumed), { action: 'retry' })
  assert.match(render(resumed), /从断点继续设计/)
  const running = render({ ...resumed, status: 'running' })
  assert.match(running, /本周期权限 · 浏览器已授权 · Agent 写入已授权 · 独立会话准备已授权/)
  assert.match(running, /未开启模型驱动 UI 执行，重试不会自动开启/)
  assert.match(render({ ...resumed, ui_agent: true, ui_screenshot: true }), /已授权模型驱动 UI 执行 · 允许发送裁剪截图/)
  assert.doesNotMatch(running, /从断点继续设计|确认补充授权|继续测试准备|授权重试/)
  assert.doesNotMatch(render(resumed), /已停止重复尝试|授权重试|重新评估需求/)
})

test('P21 maps every assertion to its local evidence including both rounds of title clarification', async t => {
  const render = await progressRenderer(t)
  const requirement = '普通对话\n回复包含巴黎'
  const answers = ['收到回复后标题立即更新', '从首问提取主题词']
  const evidence = [requirement.split('\n')[1], ...answers].map((quote, index) => {
    const start = [requirement, ...answers].join('\n').indexOf(quote)
    return { quote, start, end: start + quote.length, source: index ? '第 ' + index + ' 次补充' : '需求原文' }
  })
  const assertions = [
    { id: 'AC-001-A01', type: 'expect_reply', value: '巴黎', step: 1, evidence: [1] },
    { id: 'AC-001-A02', type: 'expect_changed', selector: '会话标题', step: 1, evidence: [2] },
    { id: 'AC-001-A03', type: 'expect_topic', selector: '会话标题', step: 1, evidence: [2, 3] },
  ]
  const delegation = { stage: 'planning', design_revision: 1, requirement, answers, risks: [], questions: [], points: [],
    criteria: ['普通对话'], acceptance: [{ id: 'AC-001', statement: '普通对话', status: 'verified', evidence, assertions }] }
  const page = render({ status: 'running', delegation, cases: [] })
  assert.match(page, /验收断言 · 3 项.*AC-001-A01 · 第 1 步.*核对最新回复.*巴黎.*依据 · #1 需求原文 · 第 2 行/s)
  assert.match(page, /AC-001-A02.*检查内容已变化.*会话标题.*依据 · #2 第 1 次补充 · 第 1 行/s)
  assert.match(page, /AC-001-A03.*核对首问回复时的标题主题.*依据 · #2 第 1 次补充 · 第 1 行、#3 第 2 次补充 · 第 1 行/s)
  assert.match(page, /原文证据 · 3 段.*#3 第 2 次补充 · 第 1 行.*从首问提取主题词/s)
  assert.doesNotMatch(page, /执行通过|已准出|授权重试|主 Agent 决策/)
  const http = { ...delegation, acceptance: [{ ...delegation.acceptance[0], assertions: [
    { id: 'A1', type: 'expect_status', value: '200', step: 1, evidence: [1] },
    { id: 'A2', type: 'expect_json', selector: 'location', value: '巴黎', step: 1, evidence: [9] },
  ] }] }
  assert.match(render({ status: 'running', delegation: http, cases: [] }),
    /核对 HTTP 状态码.*200.*核对 JSON 字段.*location · 巴黎.*未找到证据 #9/s)
})

test('P22 shows the latest Agent decision and its persisted reasons separately from business decisions', async t => {
  const render = await progressRenderer(t)
  const actions = [
    { step: 4, action: '复用验收条件', target: 'AC-001', reason: '已有两轮补充' },
    { step: 5, action: '局部纠错', target: 'AC-002', reason: '原文依据跨段', raw: 'private-value' },
  ]
  const delegation = { stage: 'review', design_revision: 1, requirement: '对话', answers: [], risks: [], points: [],
    questions: [], criteria: [], agent_actions: actions }
  const page = render({ status: 'running', delegation, cases: [] })
  assert.match(page, /主 Agent 决策 · 2 条.*最新 · 局部纠错 · AC-002.*value="5".*原文依据跨段.*value="4".*复用验收条件.*AC-001.*已有两轮补充/s)
  assert.deepEqual(actions.map(item => item.step), [4, 5])
  assert.doesNotMatch(page, /private-value|业务决策|已准出|继续测试准备/)
  assert.doesNotMatch(render({ status: 'running', delegation: { ...delegation, agent_actions: [] }, cases: [] }), /主 Agent 决策/)
})
