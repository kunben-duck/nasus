import { runLabels, type ControllerPlan, type Cycle, type Run } from './cycles'
import './master-plan.css'

type PlanTask = ControllerPlan['tasks'][number]
const labels: Record<PlanTask['status'], string> = {
  pending: '待开始', running: '进行中', done: '已完成', blocked: '受阻',
  failed: '失败', unverified: '未验证', skipped: '已跳过',
}

function highlight(tasks: PlanTask[]) {
  for (const state of ['blocked', 'running', 'failed', 'unverified', 'pending'] as const) {
    const items = tasks.filter(t => t.status === state)
    if (items.length) return { state, title: items[0].title, count: items.length }
  }
}

export function MasterPlan({ cycle, run }: { cycle: Cycle; run?: Run }) {
  const plan = run?.plan
  // Legacy runs have no plan. A historical selection must never borrow the current plan.
  if (!run || !plan) return null
  const { tasks, changes } = plan
  const historical = cycle.runs.at(-1)?.id !== run.id
  const current = highlight(tasks)
  const finished = tasks.filter(t => ['done', 'failed', 'unverified', 'skipped'].includes(t.status)).length
  const skipped = tasks.filter(t => t.status === 'skipped').length
  const refs = new Map(tasks.map((task, index) => [task.id, (index + 1) + '. ' + task.title]))
  const numbers = new Map(cycle.cases.map(item => [item.case_id, item.number]))
  const adjustments = changes.filter(change => change.revision > 1).length
  return <details className="masterPlan" key={run.id}>
    <summary>
      <strong>主控计划</strong>{historical && ' · 历史轮次'}{plan.revision > 0 && <> · 第 {plan.revision} 版</>}
      <span aria-live="polite">
        {tasks.length ? <> · 已结束 {finished}/{tasks.length}</> : ' · 暂无子任务'}
        {!!skipped && <> · 跳过 {skipped}</>}
        {!!adjustments && <> · 调整 {adjustments} 次</>}
        {current && <span className="mpHighlight" data-state={current.state}>
          {labels[current.state]} · {current.title}{current.count > 1 && '等 ' + current.count + ' 项'}
        </span>}
      </span>
    </summary>
    <div className="mpBody" tabIndex={0} role="region" aria-label="主控计划详情">
      <small>{runLabels[run.kind]} · 构建 {run.build} · {plan.source === 'model' ? '主控模型辅助排序' : '本机规划'}</small>
      {plan.goal && <p><strong>目标</strong> · {plan.goal}</p>}
      {plan.strategy && <p><strong>策略</strong> · {plan.strategy}</p>}
      {!!changes.length && <section className="mpChanges">
        <h3>计划与调整记录</h3>
        <ol>{changes.map((change, i) => <li key={i}>
          <strong>第 {change.revision} 版</strong> · {change.reason}
        </li>)}</ol>
      </section>}
      {!!tasks.length && <section>
        <h3>子任务 · {tasks.length}</h3>
        <ol className="mpTasks">{tasks.map(task => {
          const number = task.case_id && numbers.get(task.case_id)
          return <li key={task.id}>
            <div className="mpTaskTitle">
              <strong>{task.title}</strong>
              <span data-state={task.status}>{labels[task.status]}</span>
            </div>
            <small title={task.skill}>技能 · {task.skill_name || task.skill} · 版本 {task.version}
              {number && !task.title.includes(number) && <> · 用例 {number}</>}</small>
            {task.reason && <p>{task.reason}</p>}
            {!!task.depends_on.length && <small>依赖 · {task.depends_on.map(id => refs.get(id) ?? id).join('、')}</small>}
          </li>
        })}</ol>
      </section>}
    </div>
  </details>
}
