import { uiDecisionLimit, type UiDecision } from './cycles'

// Show only known action categories and counts. Labels from the page or model stay out of the trace.
const goals = {
  locate_title: '核对当前会话标题来源', uncover: '排除新会话遮挡', verify_new: '确认新会话', verify_identity: '核验首问会话',
  new: '准备新会话', agent: '打开 Agent 选择', option: '选择目标 Agent', composer: '定位消息输入框',
  submit: '提交本轮问题', click: '点击已批准目标', fill: '填写已批准字段', select: '选择已批准选项',
  check: '勾选', uncheck: '取消勾选', inspect: '核对当前页面',
}
const actions = {
  ...goals, expand: '展开菜单', hover: '悬浮查看菜单', dismiss: '关闭引导', ready: '使用经核验的空白页',
  survey: '补查页面结构', confirm_fresh: '确认重置后继续首问',
  observe: '观察页面', proceed: '继续首问', recheck: '复查当前页面', visual: '复核画面变化',
  enter: '按回车提交', wait: '等待重查', stop: '停止', invalid: '无效选择', error: '模型调用未完成',
}
const vision = { local: '本机画面对比', image: '脱敏示意图', screenshot: '脱敏控件截图' }
const visionReasons = {
  ambiguous_dom: '页面结构指向多个候选控件', insufficient_dom: '页面结构证据不足',
  uncertain_reset: '本机未能确认会话重置', image_unavailable: '未取得可用图像',
}
const evidence = {
  linked_starters: '编辑框关联首问引导', new_invitation: '主区域出现提问引导', surface_changed: '消息区画面变化', model_confirmed: '模型已确认独立切换',
  surveyed: '已复查页面结构', dynamic_title: '发现变化的标题候选', title_checked: '已核实当前会话标题来源',
  title_reset: '标题已重置', messages_cleared: '旧消息已清空', empty_editor: '唯一空输入框', empty_surface: '消息区为空',
  stale_id: '旧标识尚未更新', composer_reset: '输入区域已重建', title_absent: '首问前无标题元素',
  fresh_id: '新会话标识已出现', prebound_id: '已核实预分配的新标识', waiting_id: '等待新标识', replanned: '已重新规划', ready: '空白页已确认',
  welcome: '进入欢迎页', visual_changed: '画面已变化', stable: '页面稳定', pending_id: '首问后核验标识',
  bound_id: '首问后已核实新标识', unchanged: '未确认会话变化', loading: '页面更新中', blocked: '有遮挡或验证提示',
}
const reviews = {
  survey: '补查页面结构', recheck: '复查会话状态', observe: '复查可用控件', identity: '等待会话标识', title: '复查标题候选',
}
const outcomes = {
  adapted: '调整模型请求', selected: '已核对目标', observed: '已重新观察', changed: '页面变化，重新决策', rejected: '拒绝无效选择',
  stopped: '已停止', error: '未确认', applied: '已执行',
}

function label(labels: Record<string, string>, value: string) {
  return typeof value === 'string' && Object.hasOwn(labels, value) ? labels[value] : '未识别'
}

function count(value: number) {
  return Number.isSafeInteger(value) && value >= 0 ? value : '未知'
}

export function UiDecisions({ rows }: { rows?: UiDecision[] }) {
  if (!rows?.length) return null
  const prior = rows.filter(row => row.prior).length
  const visual = rows.filter(row => row.model_role === 'visual').length
  const local = rows.filter(row => row.local_review).length
  const corrected = rows.filter(row => row.correcting).length
  const usage = rows.flatMap(row => typeof row.tokens === 'number' && row.tokens >= 0 && Number.isSafeInteger(row.tokens)
    ? [row.tokens] : [])
  return <details className="cyEvidence">
    <summary>{visual ? 'UI 模型' : 'UI 主控模型'} · {rows.length} 次决策
      {visual > 0 && ' · 其中 ' + visual + ' 次使用独立视觉模型'}
      {corrected > 0 && ' · 纠错 ' + corrected + ' 次'}
      {local > 0 && ' · 本机复查 ' + local + ' 次'}
      {prior > 0 && ' · ' + prior + ' 次有项目经验可参考'}</summary>
    <p className="cyHint">每条用例每轮最多调用 {uiDecisionLimit} 次模型，可能计费。操作和断言结果请查看步骤证据。</p>
    {usage.length > 0 && <p className="cyHint">模型服务返回 {usage.length} 次用量记录，共 {usage.reduce((sum, n) => sum + n, 0)} Token。</p>}
    {rows.map((row, i) => <p key={i}>第 {count(row.step)} 步 · {label(goals, row.goal)} · 观察到 {count(row.candidates)} 个控件
      {row.dom_nodes !== undefined && ' · ' + count(row.dom_nodes) + ' 个控件有 DOM 结构信息'}
      {row.prior && ' · 有项目经验可参考'} · 选择「{label(actions, row.action)}」 · {label(outcomes, row.outcome)}
      {row.vision_reason && ' · ' + label(visionReasons, row.vision_reason)}
      {row.vision && ' · ' + label(vision, row.vision)}
      {row.model_role === 'visual' && ' · 独立视觉模型'}
      {Array.isArray(row.evidence) && row.evidence.length > 0 && <span className="cyHint"> · {row.evidence.map(flag =>
        label(evidence, flag)).join('、')}</span>}
      {row.json_mode === false && ' · 普通文本模式 · 本机严格校验 JSON'}
      {row.json_mode === true && ' · JSON 模式'}
      {row.correcting && ' · 纠错决策'}
      {row.next_mode && (row.next_mode === 'plain' ? ' · 下次尝试普通文本模式' : ' · 下次尝试 JSON 模式')}
      {row.local_review && <span className="cyHint"> · 本机只读复查 · {label(reviews, row.local_review)}</span>}
      {row.output_limit === 1024 && ' · 扩展输出预算 1024 Token'}
      {row.tokens !== undefined && typeof row.tokens === 'number' && Number.isSafeInteger(row.tokens) && row.tokens >= 0 &&
        <span className="cyHint"> · 本次 {row.tokens} Token</span>}
      {typeof row.error_code === 'string' && /^[a-z_]{1,32}$/.test(row.error_code) &&
        <span className="cyHint"> · 诊断代码 {row.error_code}</span>}
      {typeof row.diagnostic === 'string' && row.diagnostic && <><br />{row.diagnostic}</>}</p>)}
  </details>
}
