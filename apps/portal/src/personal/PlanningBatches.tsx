import { useState } from 'react'
import type { PlanningBatch } from './delegation'
import './delegation.css'

const labels = {
  pending: '待开始', running: '设计中', retrying: '局部纠错中', blocked: '受阻',
  completed: '已完成', fallback: '转入原文推导',
}

function finished(batch: PlanningBatch) {
  return batch.status === 'completed' || batch.status === 'fallback'
}

export function PlanningBatches({ batches, planning, inspect }: {
  batches: PlanningBatch[]; planning: boolean; inspect: (activityId: string) => void
}) {
  const [unfinished, filter] = useState(false)
  if (!batches.length) return null
  const handled = batches.filter(finished).length
  const running = batches.filter(b => b.status === 'running').length
  const retrying = batches.filter(b => b.status === 'retrying').length
  const blocked = batches.filter(b => b.status === 'blocked').length
  const fallback = batches.filter(b => b.status === 'fallback').length
  const canFilter = batches.length > 5 && handled < batches.length
  return <details className="dgBatches" open={planning}>
    <summary>
      <strong>测试设计批次</strong>
      <span role="status">已处理 {handled}/{batches.length} 批
        {!!running && ' · 设计中 ' + running}
        {!!retrying && ' · 局部纠错中 ' + retrying}
        {!!fallback && ' · 转入原文推导 ' + fallback}
        {!!blocked && ' · 受阻 ' + blocked}</span>
      <progress aria-label="测试设计批次进度" max={batches.length} value={handled} />
    </summary>
    <div className="cyLine">
      <small>各批测试点合并去重后再复核。单批纠错会保留其他批次的结果。</small>
      {canFilter && <label className="cyPush"><input type="checkbox" checked={unfinished}
        onChange={e => filter(e.target.checked)} />仅看未处理完的批次</label>}
    </div>
    <ol aria-label="测试设计批次明细">
      {batches.map(batch => {
        if (canFilter && unfinished && finished(batch)) return null
        const { activity_id, status, criteria, attempts, issue, points } = batch
        // A split can move every following row. Identify the node by its original acceptance IDs.
        const scope = criteria.length > 1 ? criteria[0] + ' 至 ' + criteria.at(-1) : criteria[0]
        return <li key={batch.id} data-status={status}>
          <div className="cyLine">
            <strong>{scope}</strong>
            <span className="cyBadge">{status === 'completed' && attempts > 1 ? '重试后完成'
              : status === 'running' && attempts > 1 ? '正在重试' : labels[status]}</span>
            <span>{criteria.length} 项验收条件{status === 'completed' && ' · ' + points + ' 个测试点'}</span>
            {attempts > 1 && <small>已尝试 {attempts} 次</small>}
            {activity_id && <button className="cyLink cyPush" type="button" aria-haspopup="dialog"
              aria-label={'查看 ' + scope + ' 节点输出'} onClick={() => inspect(activity_id)}>节点输出</button>}
          </div>
          {criteria.length > 2 && <small>{criteria.join('、')}</small>}
          {issue && <p>{issue}</p>}
        </li>
      })}
    </ol>
  </details>
}
