import { useMemo } from 'react'
import { createCSSInjector } from './theme'
import { DURATION, EASING } from './motion'

const CSS = `
.health-gauge{display:flex;flex-direction:column;align-items:center;gap:4px;flex:1;position:relative;width:100%}
.health-gauge.gauge-large .gauge-svg{width:100%;max-width:100%;height:auto}
.health-gauge.gauge-small .gauge-svg{width:100%;max-width:100%;height:auto}
.health-gauge .gauge-title{display:flex;align-items:center;gap:.35rem;font-size:.85rem;font-weight:600;color:var(--text);margin-bottom:2px}
.health-gauge .gauge-pct-text{font-size:22px;font-weight:700;font-variant-numeric:tabular-nums}
.health-gauge .gauge-label{font-size:.85rem;font-weight:600;color:var(--text)}
.health-gauge .gauge-sub{font-size:.7rem;color:var(--text-muted);text-align:center}
.health-gauge .gauge-pct.muted{font-size:1.5rem;color:var(--text-muted);font-weight:700}
.health-gauge .gauge-confidence{font-size:.6rem;color:var(--text-muted);text-transform:uppercase;letter-spacing:.08em;opacity:.85;display:flex;align-items:center;gap:.25rem}
.health-gauge .gauge-confidence-dot{display:inline-block;width:6px;height:6px;border-radius:50%;background:var(--text-muted)}
.health-gauge[data-confidence="provisional"] .gauge-confidence-dot{background:var(--warning, #f59e0b)}
.health-gauge[data-confidence="confirmed"] .gauge-confidence-dot{background:var(--success, #10b981)}
`

const inject = createCSSInjector(CSS)

export default function HealthGauge({ pct, label, sublabel, size = 'small', confidence, title, titleIcon: TitleIcon }) {
  inject()
  const geom = useMemo(() => {
    if (pct == null) return null
    const hue = pct > 66 ? 160 : pct > 33 ? 42 : 0
    const color = `hsl(${hue}, 70%, 55%)`
    const r = size === 'large' ? 75 : 55
    const w = size === 'large' ? 180 : 130
    const h = size === 'large' ? 100 : 75
    const stroke = size === 'large' ? 10 : 8
    const startX = (w - r * 2) / 2
    const path = `M ${startX} ${h - 10} A ${r} ${r} 0 0 1 ${w - startX} ${h - 10}`
    const circ = Math.PI * r
    const offset = circ * (1 - pct / 100)
    return { color, r, w, h, stroke, path, circ, offset }
  }, [pct, size])

  let confidenceTier = null
  if (confidence != null) {
    confidenceTier = confidence >= 0.999 ? 'confirmed' : 'provisional'
  }
  const confidencePct = confidence != null ? Math.round(confidence * 100) : null

  if (!geom) {
    return (
      <div className={`health-gauge gauge-${size} gauge-empty`} data-confidence={confidenceTier || undefined}>
        {title && <span className="gauge-title">{TitleIcon && <TitleIcon size={15} />}{title}</span>}
        <span className="gauge-pct muted">{'—'}</span>
        <span className="gauge-label">{label}</span>
        {sublabel && <span className="gauge-sub">{sublabel}</span>}
      </div>
    )
  }

  const { color, w, h, stroke, path, circ, offset } = geom
  const fillOpacity = confidenceTier === 'provisional' ? 0.6 : 1

  return (
    <div className={`health-gauge gauge-${size}`} data-confidence={confidenceTier || undefined}>
      {title && <span className="gauge-title">{TitleIcon && <TitleIcon size={15} />}{title}</span>}
      <svg viewBox={`0 0 ${w} ${h}`} className="gauge-svg">
        <path d={path} fill="none" stroke="var(--border-visible)" strokeWidth={stroke} strokeLinecap="round" />
        <path
          d={path}
          fill="none"
          stroke={color}
          strokeWidth={stroke}
          strokeLinecap="round"
          strokeDasharray={circ}
          strokeDashoffset={offset}
          style={{ transition: `stroke-dashoffset ${DURATION.glacial}ms ${EASING.easeOut}, stroke ${DURATION.glacial}ms ${EASING.easeOut}, opacity ${DURATION.slow}ms ${EASING.easeOut}`, opacity: fillOpacity }}
        />
        <text x={w / 2} y={h - 18} textAnchor="middle" className="gauge-pct-text" style={{ fill: color }}>
          {Math.round(pct)}
        </text>
      </svg>
      <span className="gauge-label">{label}</span>
      {sublabel && <span className="gauge-sub">{sublabel}</span>}
      {confidenceTier && (
        <span className="gauge-confidence">
          <span className="gauge-confidence-dot" />
          {confidenceTier === 'confirmed' ? 'Researched' : `${confidencePct}% researched`}
        </span>
      )}
    </div>
  )
}
