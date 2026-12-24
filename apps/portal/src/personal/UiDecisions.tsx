import { uiDecisionLimit, type UiDecision } from './cycles'

// Show only known action categories and counts. Labels from the page or model stay out of the trace.
const goals = {
  new: '准备新会话', agent: '打开 Agent 选择', option: '选择目标 Agent', composer: '定位消息输入框',
  submit: '提交本轮问题', click: '点击已批准目标', fill: '填写已批准字段', select: '选择已批准选项',
  check: '勾选', uncheck: '取消勾选', inspect: '核对当前页面',
}
const actions = {
  ...goals, expand: '展开菜单', hover: '悬浮查看菜单', dismiss: '关闭引导', ready: '使用经核验的空白页',
  enter: '按回车提交', wait: '等待重查', stop: '停止', invalid: '无效选择', error: '模型调用未完成',
}
const outcomes = {
  selected: '已核对目标', observed: '已重新观察', changed: '页面变化，重新决策', rejected: '拒绝无效选择',
  stopped: '已停止', error: '未确认', applied: '已执行',
}

function label(labels: Record<string, string>, value: string) {
  return Object.hasOwn(labels, value) ? labels[value] : '未识别'
}

function count(value: number) {
  return Number.isSafeInteger(value) && value >= 0 ? value : '未知'
}

export function UiDecisions({ rows }: { rows?: UiDecision[] }) {
  if (!rows?.length) return null
  const prior = rows.filter(row => row.prior).length
  const usage = rows.flatMap(row => typeof row.tokens === 'number' && row.tokens >= 0 && Number.isSafeInteger(row.tokens)
    ? [row.tokens] : [])
  return <details className="cyEvidence">
    <summary>UI 主控模型 · {rows.length} 次决策{prior > 0 && ' · ' + prior + ' 次有项目经验可参考'}</summary>
    <p className="cyHint">每条用例每轮最多调用 {uiDecisionLimit} 次模型，可能计费。操作和断言结果请查看步骤证据。</p>
    {usage.length > 0 && <p className="cyHint">模型服务返回 {usage.length} 次用量记录，共 {usage.reduce((sum, n) => sum + n, 0)} Token。</p>}
    {rows.map((row, i) => <p key={i}>第 {count(row.step)} 步 · {label(goals, row.goal)} · 观察到 {count(row.candidates)} 个控件
      {row.prior && ' · 有项目经验可参考'} · 选择「{label(actions, row.action)}」 · {label(outcomes, row.outcome)}</p>)}
  </details>
}
