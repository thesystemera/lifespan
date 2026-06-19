import { statusForAction, sortGroupItems, titleFromGroup, summaryForGroup, getStageLabel, getJobProgress, mutationCopy } from '../utils/processing'
import { getGroupMeta, getActionMeta, getStageMeta, createCSSInjector } from '../design-language/theme'

const CSS = `
.job-toast-container{position:fixed;bottom:calc(1rem + env(safe-area-inset-bottom,0px));left:50%;transform:translateX(-50%);z-index:9998;display:flex;flex-direction:column;gap:.5rem;width:min(460px,calc(100vw - 2rem));max-width:calc(100vw - 2rem);pointer-events:none}
.job-toast{background:rgba(18,25,45,.8);backdrop-filter:blur(16px);border:1px solid var(--border-visible);border-radius:var(--radius);box-shadow:var(--shadow-lg);animation:ls-slide-up .25s ease;pointer-events:auto;transition:transform .2s ease,opacity .2s ease;overflow:hidden;display:flex;flex-direction:row;padding:0}
.job-toast.done{opacity:.85}
.job-toast-thumb{flex-shrink:0;width:56px;display:flex;align-items:center;justify-content:center;color:#fff}
.job-toast-body{flex:1;min-width:0;padding:.75rem 1rem .75rem .85rem}
.job-toast-header{display:block;margin-bottom:.25rem}
.job-toast-name{font-size:.85rem;font-weight:600;color:var(--text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.job-toast-stage{font-size:.73rem;color:var(--text-secondary);line-height:1.4;margin-bottom:.25rem;overflow:hidden;text-overflow:ellipsis}
.job-toast.done .job-toast-stage{color:var(--success)}
.job-toast.failed .job-toast-stage{color:var(--danger)}
.job-toast-bar{position:relative;height:3px;background:var(--border);border-radius:2px;overflow:hidden}
.job-toast-fill{position:absolute;top:0;left:0;height:100%;background:var(--accent);border-radius:2px;transition:width .4s ease}
.job-toast-fill.done{background:var(--success)}
.job-toast-fill.failed{background:var(--danger)}
.job-toast.toast-success .job-toast-fill{background:var(--success)}
.job-toast.toast-success .job-toast-stage{color:var(--success)}
.job-toast.toast-error .job-toast-fill{background:var(--danger)}
.job-toast.toast-error .job-toast-stage{color:var(--danger)}
.job-toast.toast-warning .job-toast-fill{background:var(--warning)}
.job-toast.toast-warning .job-toast-stage{color:var(--warning)}
.job-toast.toast-info .job-toast-fill{background:var(--accent)}
.job-toast.toast-info .job-toast-stage{color:var(--accent)}
.job-toast.toast-flash{animation:ls-slide-up .25s ease,ls-fade-out .5s ease 5.5s forwards}
.job-toast.grouped .job-toast-body{padding-bottom:.65rem}
.job-toast-children{display:flex;flex-direction:column;gap:.2rem;margin-top:.35rem;padding-top:.35rem;border-top:1px solid var(--border)}
.job-toast-row{display:flex;justify-content:space-between;align-items:center;gap:.5rem;font-size:.73rem;color:var(--text-secondary)}
.job-toast-row.active{color:var(--text)}
.job-toast-row-name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1}
.job-toast-row.active .job-toast-row-name{color:var(--text)}
.job-toast-row-stage{flex-shrink:0;font-size:.7rem;color:var(--text-muted)}
.job-toast-row.active .job-toast-row-stage{color:var(--accent)}
.job-toast-row.done .job-toast-row-stage{color:var(--success)}
.job-toast-row.failed .job-toast-row-stage{color:var(--danger)}
.job-toast-row.overflow{justify-content:center;font-size:.68rem;color:var(--text-muted)}
@media(max-width:768px){.job-toast-container{width:calc(100vw - 1rem);max-width:420px;bottom:.5rem}}
`
const inject = createCSSInjector(CSS)

function ToastThumb({ groupKey, action, stage, status, isGroup }) {
  const actionMeta = getActionMeta(action)
  const groupMeta = getGroupMeta(groupKey)
  const stageMeta = getStageMeta(stage)
  let meta = actionMeta || groupMeta || stageMeta
  if (!meta) {
    if (status === 'failed' || status === 'error') meta = getActionMeta('error')
    else if (status === 'done') meta = getActionMeta('done')
  }
  if (!meta) return null
  const Icon = meta.icon
  return (
    <div className="job-toast-thumb" style={{ background: meta.color }}>
      <Icon size={isGroup ? 20 : 24} strokeWidth={1.8} />
    </div>
  )
}

export default function ProcessingStatusBar({ actions, connected: _connected }) {
  inject()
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
            <ToastThumb groupKey={key} action={primary.action} stage={stage} status={status} isGroup={isGroup} />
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
