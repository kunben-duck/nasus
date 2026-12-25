import { useId } from 'react'
import { modelLabel, type ModelChoice } from './tasks'
import { uiDecisionLimit } from './cycles'

export function UiAgentOption({ checked, vision, screenshot, onChange, model, disabled, controllerId, models = [], visualId }: {
  checked: boolean; vision: boolean; screenshot: boolean; model?: string; disabled?: boolean
  controllerId?: string; models?: ModelChoice[]; visualId?: string
  onChange: (agent: boolean, vision: boolean, screenshot: boolean, visualId?: string) => void
}) {
  const controller = models.find(m => m.id === controllerId)
  const controllerName = controller ? modelLabel(controller, models) : model
  const hint = useId()
  const imageHint = useId()
  const screenshotHint = useId()
  return <>
    <label className="csCheck"><input type="checkbox" checked={checked} disabled={disabled || !model}
      aria-describedby={hint} onChange={e => onChange(e.target.checked, false, false)} />
      允许主控模型{controllerName && '「' + controllerName + '」'}观察页面并选择下一步 UI 操作</label>
    <p id={hint} className="cyHint">{model
      ? `测试及回归时，每条用例每轮最多调用 ${uiDecisionLimit} 次模型，可能计费。执行时会向主控模型发送脱敏的可见控件短标签、角色、页面状态、已授权的目标控件名、脱敏的用例步骤和验收目标摘要、可选动作、近期操作与异常分类、经验摘要，以及控件分组、相对位置、可访问性角色数量和标题候选位置。默认不发送图像。不会发送原始网页、完整截图、网址、输入值、对话内容或预期正文。`
      : '请先在模型设置中配置主控模型。'}</p>
    {checked && model && <>
      <p className="cyHint">每次决策默认最多输出 256 Token。明确截断且能安全重试时，本用例可扩至 1024 Token。决策无效时会重新观察并按需切换 JSON 或普通文本模式。纠错调用计入上限，可能产生额外费用。本机只读复查不会重复提交。</p>
      <p id={imageHint} className="cyHint">默认在本机比对操作前后的截图，仅发送画面变化摘要。以下两项可任选一项，也可都不选。
        接收图像的模型需支持图片输入，图片可能产生额外费用，调用次数上限不变。</p>
      <label className="csCheck"><input type="checkbox" checked={vision} disabled={disabled}
        aria-describedby={imageHint} onChange={e => onChange(true, e.target.checked, false)} />
        核验新会话时，允许向同一主控模型发送脱敏 PNG 示意图</label>
      <label className="csCheck"><input type="checkbox" checked={screenshot} disabled={disabled}
        aria-describedby={imageHint + ' ' + screenshotHint} onChange={e => onChange(true, false, e.target.checked, '')} />
        页面结构和本机证据不足时，允许向所选模型发送经遮罩的控件裁剪截图</label>
      <p id={screenshotHint} className="cyHint">仅用于识别新建会话入口、输入框、发送控件和核验新会话。
        所选视觉模型根据截图和脱敏结构摘要选择操作，nasus 在本机核对后执行，不上传原始 DOM。截图会遮挡正文、提问、输入值和登录信息，控件文字仍可能可见。请使用隔离的测试数据。</p>
      {screenshot && <label>视觉模型
        <select aria-label="视觉模型" value={visualId ?? ''} disabled={disabled} aria-describedby={screenshotHint}
          onChange={e => onChange(true, false, true, e.target.value)}>
          <option value="">沿用主控模型「{controllerName}」</option>
          {models.filter(m => m.id !== controllerId).map(m =>
            <option key={m.id} value={m.id}>{modelLabel(m, models)}</option>)}
        </select>
      </label>}
    </>}
  </>
}
