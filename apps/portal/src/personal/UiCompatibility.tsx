import { useState } from 'react'
import { uiProbeLogTarget } from './modelLogData'
import { useModelLogs } from './useModelLogs'

const features = { json_mode: 'JSON 模式', plain: '普通文本', image: '图片输入' }
const statuses = { accepted: '可用', rejected: '不支持', unstable: '不稳定', unknown: '未确认' }
type Feature = keyof typeof features
type Outcome = keyof typeof statuses
export type UiProfile = Record<Feature, Outcome> & { preferred: 'json_mode' | 'plain' | 'unknown' }
export type ProbeReport = { profile: UiProfile; results: { feature: Feature; status: Outcome; message: string }[] }

export function UiSummary({ profile }: { profile?: UiProfile }) {
  if (!profile) return null
  if (profile.json_mode === 'unknown' && profile.plain === 'unknown' && profile.image === 'unknown') {
    return <small>UI 兼容性暂无近期记录</small>
  }
  return <>
    <small>近 15 分钟{profile.preferred !== 'unknown' && <strong> · 优先{features[profile.preferred]}</strong>}</small>
    <small>JSON {statuses[profile.json_mode]} · 普通文本{statuses[profile.plain]} · 图片{statuses[profile.image]}</small>
  </>
}

type Props = {
  modelId: string
  disabled: boolean
  testing: boolean
  report?: ProbeReport
  check: (image: boolean) => void
}

export function UiCompatibility({ modelId, disabled, testing, check, report }: Props) {
  const [image, setImage] = useState(false)
  const openLogs = useModelLogs()
  const passed = report?.results.some(row => row.feature !== 'image' && row.status === 'accepted')
  return <div className="uiProbe">
    <small>先用固定题目测试 JSON 模式，格式被拒或决策无效时再测普通文本。不发送业务数据，不操作浏览器。</small>
    <label><input type="checkbox" checked={image} disabled={disabled}
      onChange={e => setImage(e.target.checked)} />文字测试通过后，加测一张合成示意图</label>
    <div className="uiProbeActions">
      <button type="button" disabled={disabled} onClick={() => check(image)} className="primary">
        {testing ? '自检中…' : '开始自检'}</button>
      <small>最多 {image ? 3 : 2} 次调用，可能计费</small>
      <button type="button" aria-haspopup="dialog" onClick={() => openLogs(uiProbeLogTarget(modelId))}>
        查看自检日志</button>
    </div>
    <div role="status">
      {testing ? '正在检查模型输出…' : report && <>
        {report.results.map(row => <small key={row.feature}
          className={row.status === 'accepted' ? 'good' : 'unsupported'}>
          {features[row.feature]} · {statuses[row.status]} · {row.message}</small>)}
        {!passed && <small>本次未确认可用模式，请检查网关返回或切换主控模型。</small>}
        {report.results.some(row => row.feature === 'image' && row.status !== 'accepted') &&
          <small>建议暂时关闭图片发送，或在测试授权时选择其他视觉模型。</small>}
      </>}
    </div>
  </div>
}
