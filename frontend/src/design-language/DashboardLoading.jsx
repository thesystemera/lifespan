import { Check, X } from 'lucide-react'
import { createCSSInjector } from './theme'
import { ANIM, DURATION, initMotion } from './motion'

const CSS = `

.dashboard-loading{min-height:45vh;display:flex;align-items:center;justify-content:center;padding:2rem 1rem}
.dashboard-loading-panel{width:min(520px,100%);display:flex;flex-direction:column;gap:.85rem;color:var(--text-secondary)}
.dashboard-loading-top{display:flex;justify-content:space-between;gap:1rem;align-items:center}
.dashboard-loading-title{color:var(--text);font-weight:650}
.dashboard-loading-count{color:var(--text-muted);font-size:.8rem;font-variant-numeric:tabular-nums}
.dashboard-loading-bar{height:5px;overflow:hidden;border-radius:999px;background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.05)}
.dashboard-loading-bar span{display:block;height:100%;border-radius:inherit;background:linear-gradient(90deg,var(--accent),var(--success));transition:width ${DURATION.slow}ms ease}
.dashboard-loading-steps{display:grid;gap:.4rem}
.dashboard-loading-step{display:inline-flex;align-items:center;gap:.45rem;min-height:22px;font-size:.82rem;color:var(--text-muted)}
.dashboard-loading-step.active{color:var(--accent)}
.dashboard-loading-step.done{color:var(--success)}
.dashboard-loading-step.error{color:var(--warning)}
.dashboard-loading-dot{width:8px;height:8px;border-radius:50%;background:var(--accent);box-shadow:0 0 16px rgba(94,234,212,.45);animation:${ANIM.pulse} 1.4s ease-in-out infinite}
`

const inject = createCSSInjector(CSS)
export default function DashboardLoading({ steps, definitions }) {
  inject()
  initMotion()
  const done = definitions.filter((step) => steps[step.key] === 'done').length
  const active = definitions.find((step) => steps[step.key] === 'active')
  const failed = definitions.filter((step) => steps[step.key] === 'error').length
  const pct = Math.max(8, Math.round((done / definitions.length) * 100))

  return (
    <div className="dashboard-loading">
      <div className="dashboard-loading-panel">
        <div className="dashboard-loading-top">
          <span className="dashboard-loading-title">
            {active ? active.label : failed ? 'Some health data is slow to respond' : 'Loading health data'}
          </span>
          <span className="dashboard-loading-count">{done}/{definitions.length}</span>
        </div>
        <div className="dashboard-loading-bar">
          <span style={{ width: `${pct}%` }} />
        </div>
        <div className="dashboard-loading-steps">
          {definitions.map((step) => {
            const status = steps[step.key] || 'pending'
            return (
              <span className={`dashboard-loading-step ${status}`} key={step.key}>
                {status === 'done' && <Check size={13} />}
                {status === 'error' && <X size={13} />}
                {status === 'active' && <span className="dashboard-loading-dot" />}
                {step.label}
              </span>
            )
          })}
        </div>
      </div>
    </div>
  )
}
