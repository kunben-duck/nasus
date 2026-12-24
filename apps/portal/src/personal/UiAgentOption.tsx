import { useId } from 'react'
import { uiDecisionLimit } from './cycles'

export function UiAgentOption({ checked, vision, screenshot, onChange, model, disabled }: {
  checked: boolean; vision: boolean; screenshot: boolean; model?: string; disabled?: boolean
  onChange: (agent: boolean, vision: boolean, screenshot: boolean) => void
}) {
  const hint = useId()
  const imageHint = useId()
  const screenshotHint = useId()
  return <>
    <label className="csCheck"><input type="checkbox" checked={checked} disabled={disabled || !model}
      aria-describedby={hint} onChange={e => onChange(e.target.checked, false, false)} />
      允许主控模型{model && '「' + model + '」'}观察页面并选择下一步 UI 操作</label>
    <p id={hint} className="cyHint">{model
      ? `测试及回归时，每条用例每轮最多调用 ${uiDecisionLimit} 次模型，可能计费。执行时会向主控模型发送脱敏的可见控件短标签、角色、页面状态、已授权的目标控件名、可选动作、近期操作与异常分类、经验摘要，以及页面结构变化、可访问性角色数量和标题候选位置。默认不发送图像。不会发送原始网页、完整截图、网址、输入值、对话内容或预期正文。`
      : '请先在模型设置中配置主控模型。'}</p>
    {checked && model && <>
      <p className="cyHint">每次决策默认最多输出 256 Token。明确截断且能安全重试时，本用例可扩至 1024 Token。模型兼容性调整计入调用上限，可能产生额外费用。</p>
      <p id={imageHint} className="cyHint">默认在本机比对操作前后的截图，仅发送画面变化摘要。以下两项可任选一项，也可都不选。
        需主控模型支持图片输入，图片可能产生额外费用，调用次数上限不变。</p>
      <label className="csCheck"><input type="checkbox" checked={vision} disabled={disabled}
        aria-describedby={imageHint} onChange={e => onChange(true, e.target.checked, false)} />
        核验新会话时，允许向同一主控模型发送脱敏 PNG 示意图</label>
      <label className="csCheck"><input type="checkbox" checked={screenshot} disabled={disabled}
        aria-describedby={imageHint + ' ' + screenshotHint} onChange={e => onChange(true, false, e.target.checked)} />
        核验新会话时，允许向同一主控模型发送裁剪截图</label>
      <p id={screenshotHint} className="cyHint">裁剪截图仅保留指定操作控件和空输入框区域，隐藏标题、消息、历史记录和输入值。
        无法安全截取或模型明确拒绝图片时，仅在本机比对。</p>
    </>}
  </>
}
