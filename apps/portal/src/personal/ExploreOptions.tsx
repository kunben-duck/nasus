import type { ExplorationOptions } from './delegation'

type Props = {
  options: ExplorationOptions; change: (next: ExplorationOptions) => void
}

export function ExploreOptions({ options, change }: Props) {
  return <div className="csExplore">
    <label className="csCheck">
      <input type="checkbox" checked={options.explore}
        onChange={e => change({ explore: e.target.checked, visual_assist: false })} />
      自主探索页面
    </label>
    <small>{options.explore
      ? 'nasus 会只读探索同源菜单，参考本项目的应用记忆，按当前页面布局重新定位控件。多步流程逐步核验，提交、审批等写入需单独授权。'
      : '仅按已生成的步骤执行，不主动探索菜单。'}</small>
    {options.explore && <>
      <label className="csCheck">
        <input type="checkbox" checked={options.visual_assist}
          onChange={e => change({ explore: true, visual_assist: e.target.checked })} />
        允许分析模型辅助选路（可选）
      </label>
      <small>仅当多个入口可选时，向分析模型发送候选控件的示意布局图、编号与归类后的业务主题，不发送原始截图和网页正文。每轮每条用例至多一次，可能计费。</small>
    </>}
  </div>
}
