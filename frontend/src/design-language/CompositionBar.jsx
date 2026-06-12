import Tooltip from './Tooltip'
import { createCSSInjector } from './theme'
import { DURATION, EASING, initMotion } from './motion'

const CSS = `
.comp-bar{display:flex;flex-direction:column;gap:.35rem;width:100%}
.comp-bar-track{display:flex;width:100%;height:10px;border-radius:6px;overflow:hidden;background:rgba(255,255,255,.04);border:1px solid var(--border)}
.comp-bar.size-lg .comp-bar-track{height:14px}
.comp-bar-seg{height:100%;transition:flex-grow ${DURATION.slow}ms ${EASING.easeOut}, opacity ${DURATION.normal}ms ${EASING.easeOut};position:relative}
.comp-bar-seg:hover{opacity:.85}
.comp-bar-legend{display:flex;flex-wrap:wrap;gap:.5rem;font-size:.7rem;color:var(--text-secondary)}
.comp-bar-legend-item{display:inline-flex;align-items:center;gap:.3rem;line-height:1}
.comp-bar-dot{display:inline-block;width:8px;height:8px;border-radius:2px;flex-shrink:0}
.comp-bar-legend-val{font-variant-numeric:tabular-nums;color:var(--text);font-weight:600}
.comp-bar-legend-pct{color:var(--text-muted);font-variant-numeric:tabular-nums}
.comp-bar.layout-inline{flex-direction:row;align-items:center;gap:.6rem}
.comp-bar.layout-inline .comp-bar-track{flex:1}
.comp-bar.layout-inline .comp-bar-legend{flex-direction:column;gap:.15rem;min-width:90px}
.range-bar{position:relative;width:100%;height:14px;border-radius:7px;background:rgba(255,255,255,.04);border:1px solid var(--border);overflow:hidden}
.range-bar-fill{position:absolute;top:0;bottom:0;background:linear-gradient(90deg,#22c55e 0%,#38bdf8 50%,#ef4444 100%);opacity:.4;border-radius:7px}
.range-bar-marker{position:absolute;top:-2px;bottom:-2px;width:3px;border-radius:2px;background:var(--text);box-shadow:0 0 4px rgba(0,0,0,.6)}
.range-bar-label{display:flex;justify-content:space-between;font-size:.65rem;color:var(--text-muted);margin-top:.25rem;font-variant-numeric:tabular-nums}
`

const inject = createCSSInjector(CSS)


export function CompositionBar({ segments, layout = 'stacked', size = 'md', formatValue, showLegend = true }) {
  inject()
  initMotion()
  const cleaned = segments.filter((s) => s.value != null && s.value > 0)
  const total = cleaned.reduce((acc, s) => acc + s.value, 0)
  if (total <= 0) return null
  return (
    <div className={`comp-bar size-${size} layout-${layout}`}>
      <div className="comp-bar-track">
        {cleaned.map((s) => (
          <Tooltip key={s.key} style={{ flex: s.value }} content={`${s.label}: ${formatValue ? formatValue(s.value) : s.value}`}>
            <div
              className="comp-bar-seg"
              style={{ width: '100%', background: s.color }}
            />
          </Tooltip>
        ))}
      </div>
      {showLegend && (
        <div className="comp-bar-legend">
          {cleaned.map((s) => {
            const pct = total > 0 ? Math.round((s.value / total) * 100) : 0
            return (
              <span key={s.key} className="comp-bar-legend-item">
                <span className="comp-bar-dot" style={{ background: s.color }} />
                <span>{s.label}</span>
                <span className="comp-bar-legend-val">{formatValue ? formatValue(s.value) : s.value}</span>
                <span className="comp-bar-legend-pct">{pct}%</span>
              </span>
            )
          })}
        </div>
      )}
    </div>
  )
}

export function RangeBar({ min, max, avg, marker, lo, hi }) {
  inject()
  if (min == null || max == null) return null
  const span = Math.max(hi - lo, 1)
  const fillLeft = Math.max(0, ((min - lo) / span) * 100)
  const fillWidth = Math.min(100 - fillLeft, ((max - min) / span) * 100)
  const markerVal = marker ?? avg
  const markerPct = markerVal != null ? Math.max(0, Math.min(100, ((markerVal - lo) / span) * 100)) : null
  return (
    <div>
      <div className="range-bar">
        <div className="range-bar-fill" style={{ left: `${fillLeft}%`, width: `${fillWidth}%` }} />
        {markerPct != null && <div className="range-bar-marker" style={{ left: `${markerPct}%` }} />}
      </div>
      <div className="range-bar-label">
        <span>{Math.round(min)}</span>
        {markerVal != null && <span>avg {Math.round(markerVal)}</span>}
        <span>{Math.round(max)}</span>
      </div>
    </div>
  )
}
