import { useId } from 'react'
import { uiDecisionLimit } from './cycles'

export function UiAgentOption({ checked, vision, onChange, model, disabled }: {
  checked: boolean; vision: boolean; onChange: (agent: boolean, vision: boolean) => void; model?: string; disabled?: boolean
}) {
  const hint = useId()
  const imageHint = useId()
  return <>
    <label className="csCheck"><input type="checkbox" checked={checked} disabled={disabled || !model}
      aria-describedby={hint} onChange={e => onChange(e.target.checked, false)} />
      允许主控模型{model && '「' + model + '」'}观察页面并选择下一步 UI 操作</label>
    <p id={hint} className="cyHint">{model
      ? `测试及回归时，每条用例每轮最多调用 ${uiDecisionLimit} 次模型，可能计费。执行时会向主控模型发送脱敏的可见控件短标签、角色、页面状态、已授权的目标控件名、可选动作、近期操作与异常分类、经验摘要。不会发送原始网页、截图、网址、输入值、对话内容或预期正文。`
      : '请先在模型设置中配置主控模型。'}</p>
    {checked && model && <>
      <label className="csCheck"><input type="checkbox" checked={vision} disabled={disabled}
        aria-describedby={imageHint} onChange={e => onChange(true, e.target.checked)} />
        核验新会话时，允许向同一主控模型发送脱敏 PNG 示意图</label>
      <p id={imageHint} className="cyHint">默认在本机比对操作前后的截图，仅发送画面变化摘要。勾选后可额外发送脱敏的前后画面示意图。
        需主控模型支持图片输入，图片可能产生额外费用，调用次数上限不变。</p>
    </>}
  </>
}
