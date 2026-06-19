import { statusForAction, sortGroupItems, titleFromGroup, summaryForGroup, getStageLabel, getJobProgress } from '../utils/processing'
import { getStageMeta } from '../design-language/theme'

function ToastThumb({ stage, isGroup }) {
  const meta = getStageMeta(stage)
  if (!meta) return null
  const Icon = meta.icon
  return (
    <div className="job-toast-thumb" style={{ background: meta.color }}>
      <Icon size={isGroup ? 22 : 26} strokeWidth={1.8} />
    </div>
  )
}

export default function ProcessingStatusBar({ actions, connected: _connected }) {
  const visible = actions
    .filter((j) => j && j.title)
    .map((j) => ({ ...j, _status: statusForAction(j) }))
    .sort((a, b) => {
      if (a._status === 'active' && b._status !== 'active') return -1
      if (a._status !== 'active' && b._status === 'active') return 1
      return (b.timestamp || 0) - (a.timestamp || 0)
    })

  if (visible.length === 0) return null

  const groups = []
  const byGroup = new Map()
  visible.forEach((j) => {
    const key = j.groupKey || j.id
    if (!byGroup.has(key)) byGroup.set(key, [])
    byGroup.get(key).push(j)
  })
  byGroup.forEach((items, key) => groups.push({ key, items: sortGroupItems(items) }))

  return (
    <div className="job-toast-container">
      {groups.map(({ key, items }) => {
        const primary = items[0]
        const isGroup = items.length > 1
        const variant = primary._variant || (items.some((j) => j._status === 'failed') ? 'error' : items.every((j) => j._status === 'done') ? 'success' : 'info')
        const status = items.some((j) => j._status === 'active') ? 'active' : items.some((j) => j._status === 'failed') ? 'failed' : 'done'
        const name = titleFromGroup(key, items)
        const stage = isGroup ? summaryForGroup(items) : primary._status === 'failed' ? (primary.error || getStageLabel(primary)) : getStageLabel(primary)
        const pct = isGroup
          ? Math.round(items.reduce((sum, j) => sum + getJobProgress(j), 0) / items.length)
          : getJobProgress(primary)
        const rows = items.slice(0, 6)
        const overflow = items.length - rows

        return (
          <div key={key} className={`job-toast ${status} toast-${variant}${status !== 'active' ? ' toast-flash' : ''}${isGroup ? ' grouped' : ''}`}>
            <ToastThumb stage={stage} isGroup={isGroup} />
            <div className="job-toast-body">
              <div className="job-toast-header">
                <span className="job-toast-name">{name}</span>
              </div>
              {stage && <div className="job-toast-stage">{stage}</div>}
              <div className="job-toast-bar">
                <div
                  className={`job-toast-fill ${status}`}
                  style={{ width: `${pct}%` }}
                />
              </div>
              {isGroup && (
                <div className="job-toast-children">
                  {rows.map((j) => {
                    const rowStage = j._status === 'failed' ? j.error || 'Failed' : getStageLabel(j)
                    return (
                      <div className={`job-toast-row ${j._status}`} key={j.id}>
                        <span className="job-toast-row-name">{j.title || j.filename}</span>
                        {rowStage && <span className="job-toast-row-stage">{rowStage}</span>}
                      </div>
                    )
                  })}
                  {overflow > 0 && <div className="job-toast-row overflow">+{overflow} more</div>}
                </div>
              )}
            </div>
          </div>
        )
      })}
    </div>
  )
}
