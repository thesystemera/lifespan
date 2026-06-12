import { useMemo } from 'react'
import { Moon } from 'lucide-react'
import { BaseModal } from './BaseModal'
import { CompositionBar } from './CompositionBar'
import Tooltip from './Tooltip'
import { createCSSInjector } from './theme'
import { DURATION, initMotion } from './motion'

const SLEEP_COLORS = { deep: '#1e40af', light: '#60a5fa', rem: '#06b6d4', awake: '#f59e0b' }
const STAGE_ORDER = ['deep', 'rem', 'light', 'awake']
const STAGE_LABEL = { deep: 'Deep', rem: 'REM', light: 'Light', awake: 'Awake' }

const CSS = `

.night-detail{display:flex;flex-direction:column;gap:1.25rem}
.night-timeline-wrap{display:flex;gap:.5rem;width:100%}
.night-timeline-yaxis{display:flex;flex-direction:column-reverse;justify-content:space-between;flex:0 0 50px;font-size:.65rem;color:var(--text-muted);text-transform:uppercase;letter-spacing:.05em;padding:.25rem 0;font-weight:600}
.night-timeline-yaxis-row{height:25%;display:flex;align-items:center}
.night-timeline-stage{position:relative;flex:1;height:160px;background:rgba(0,0,0,.35);border:1px solid var(--border);border-radius:6px;overflow:hidden}
.night-timeline-grid{position:absolute;left:0;right:0;height:1px;background:rgba(255,255,255,.06);pointer-events:none}
.night-timeline-seg{position:absolute;border-radius:2px;cursor:default;transition:opacity ${DURATION.quick}ms, outline-color ${DURATION.quick}ms}
.night-timeline-seg:hover{opacity:.75;outline:1px solid rgba(255,255,255,.5);z-index:1}
.night-timeline-axis{display:flex;justify-content:space-between;font-size:.7rem;color:var(--text-muted);font-variant-numeric:tabular-nums;margin-left:58px;padding:0 .25rem}
.night-stat-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:.85rem 1rem;padding:.65rem .85rem;background:rgba(0,0,0,.18);border:1px solid var(--border);border-radius:var(--radius-sm)}
.night-stat{display:flex;flex-direction:column;gap:.15rem;line-height:1.15}
.night-stat-label{font-size:.6rem;text-transform:uppercase;letter-spacing:.06em;color:var(--text-muted)}
.night-stat-val{font-size:1.15rem;font-weight:700;color:var(--text);font-variant-numeric:tabular-nums}
.night-stat-val .sub{font-size:.65rem;color:var(--text-muted);font-weight:400;margin-left:.2rem}
.night-section-title{font-size:.65rem;text-transform:uppercase;letter-spacing:.09em;color:var(--text-muted);font-weight:600;display:flex;align-items:center;gap:.4rem;margin:0 0 .5rem 0}
`

const inject = createCSSInjector(CSS)

function fmtMin(m) {
  if (m == null) return '—'
  const h = Math.floor(m / 60)
  const mm = Math.round(m % 60)
  if (h === 0) return `${mm}m`

  return mm === 0 ? `${h}h` : `${h}h ${mm}m`

}

function fmtClock(sec) {
  const d = new Date(sec * 1000)
  const hh = d.getHours().toString().padStart(2, '0')
  const mm = d.getMinutes().toString().padStart(2, '0')
  return `${hh}:${mm}`

}

function fmtDateLabel(sec) {
  const d = new Date(sec * 1000)
  return d.toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'short', year: 'numeric' })
}

export default function NightDetailModal({ onClose, pv, recordedAt }) {
  inject()
  initMotion()
  const timeline = pv?.timeline
  const { startSec, endSec, span, ticks } = useMemo(() => {
    if (!Array.isArray(timeline) || timeline.length === 0) return { startSec: 0, endSec: 0, span: 1, ticks: [] }
    const s = timeline[0].t
    const last = timeline[timeline.length - 1]
    const e = last.t + (last.d || 0) * 60
    const sp = Math.max(e - s, 1)
    const t = [s, s + sp * 0.25, s + sp * 0.5, s + sp * 0.75, e]
    return { startSec: s, endSec: e, span: sp, ticks: t }
  }, [timeline])

  const totalMin = (pv?.deep_minutes || 0) + (pv?.rem_minutes || 0) + (pv?.light_minutes || 0) + (pv?.awake_minutes || 0)
  const title = recordedAt ? fmtDateLabel(new Date(recordedAt).getTime() / 1000) : 'Night detail'

  const segments = [
    { key: 'deep', label: 'Deep', value: pv?.deep_minutes || 0, color: SLEEP_COLORS.deep },
    { key: 'rem', label: 'REM', value: pv?.rem_minutes || 0, color: SLEEP_COLORS.rem },
    { key: 'light', label: 'Light', value: pv?.light_minutes || 0, color: SLEEP_COLORS.light },
    { key: 'awake', label: 'Awake', value: pv?.awake_minutes || 0, color: SLEEP_COLORS.awake },
  ]

  return (
    <BaseModal onClose={onClose} title={title} maxWidth="860px">
      <div className="night-detail">
        {Array.isArray(timeline) && timeline.length > 0 && (
          <div>
            <h5 className="night-section-title"><Moon size={13} /> Stage timeline</h5>
            <div className="night-timeline-wrap">
              <div className="night-timeline-yaxis">
                {STAGE_ORDER.map((s) => (
                  <div key={s} className="night-timeline-yaxis-row" style={{ color: SLEEP_COLORS[s] }}>{STAGE_LABEL[s]}</div>
                ))}
              </div>
              <div className="night-timeline-stage">
                {[1, 2, 3].map((i) => (
                  <div key={i} className="night-timeline-grid" style={{ top: `${i * 25}%` }} />
                ))}
                {timeline.map((seg, i) => {
                  const leftPct = ((seg.t - startSec) / span) * 100
                  const widthPct = ((seg.d || 0) * 60 / span) * 100
                  const yIdx = STAGE_ORDER.indexOf(seg.s)
                  if (yIdx < 0) return null
                  const topPct = (STAGE_ORDER.length - 1 - yIdx) * 25
                  return (
                    <Tooltip key={i} content={`${fmtClock(seg.t)} · ${STAGE_LABEL[seg.s]} · ${seg.d}m`}>
                      <div
                        className="night-timeline-seg"
                        style={{
                          left: `${leftPct}%`,
                          width: `${Math.max(widthPct, 0.25)}%`,
                          top: `${topPct + 2}%`,
                          height: '21%',
                          background: SLEEP_COLORS[seg.s] || '#444',
                        }}
                      />
                    </Tooltip>
                  )
                })}
              </div>
            </div>
            <div className="night-timeline-axis">
              {ticks.map((t, i) => <span key={i}>{fmtClock(t)}</span>)}
            </div>
          </div>
        )}

        <div>
          <h5 className="night-section-title"><Moon size={13} /> Composition</h5>
          <CompositionBar segments={segments} formatValue={fmtMin} size="lg" />
        </div>

        <div className="night-stat-grid">
          {totalMin > 0 && (
            <div className="night-stat"><span className="night-stat-label">Total</span><span className="night-stat-val">{(totalMin / 60).toFixed(1)}<span className="sub">hrs</span></span></div>
          )}
          {pv?.duration_minutes != null && (
            <div className="night-stat"><span className="night-stat-label">Asleep</span><span className="night-stat-val">{fmtMin(pv.duration_minutes)}</span></div>
          )}
          {pv?.efficiency != null && (
            <div className="night-stat"><span className="night-stat-label">Efficiency</span><span className="night-stat-val">{pv.efficiency.toFixed(0)}<span className="sub">%</span></span></div>
          )}
          {pv?.stage_transitions != null && (
            <div className="night-stat"><span className="night-stat-label">Transitions</span><span className="night-stat-val">{pv.stage_transitions}</span></div>
          )}
          {pv?.latency_minutes != null && (
            <div className="night-stat"><span className="night-stat-label">Latency</span><span className="night-stat-val">{fmtMin(pv.latency_minutes)}</span></div>
          )}
          {pv?.score != null && (
            <div className="night-stat"><span className="night-stat-label">Score</span><span className="night-stat-val">{Math.round(pv.score)}<span className="sub">/100</span></span></div>
          )}
          {Array.isArray(timeline) && timeline.length > 0 && (
            <div className="night-stat"><span className="night-stat-label">Window</span><span className="night-stat-val">{fmtClock(startSec)}<span className="sub"> → {fmtClock(endSec)}</span></span></div>
          )}
        </div>
      </div>
    </BaseModal>
  )
}
