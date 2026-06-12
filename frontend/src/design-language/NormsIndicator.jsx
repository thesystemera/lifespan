import Tooltip from './Tooltip'
import { createCSSInjector } from './theme'

const CSS = `

.norms-indicator { display: inline-flex; align-items: center; margin-left: 0.35rem; vertical-align: middle; }
.metric-tile .norms-indicator { display: flex; margin: 0.2rem 0 0 0; }
.norms-indicator-bar { display: block; border-radius: 2px; position: relative; }
.norms-indicator-dot {
  position: absolute; border-radius: 50%; background: #fff;
  border: 2px solid rgba(0,0,0,0.55); transform: translateX(-50%);
}
`

const inject = createCSSInjector(CSS)

export function spectrumPosition(value, norm) {
  if (!norm || value == null) return null
  const v = typeof value === 'number' ? value : parseFloat(value)
  if (isNaN(v)) return null

  const optLo = typeof norm.optimal_lo === 'number' ? norm.optimal_lo : null
  const optHi = typeof norm.optimal_hi === 'number' ? norm.optimal_hi : null
  if (optLo == null && optHi == null) return null

  let optTarget
  if (optLo != null && optHi != null) optTarget = (optLo + optHi) / 2
  else if (optLo != null) optTarget = optLo
  else optTarget = optHi

  const percentiles = norm.percentiles || {}
  const p50 = percentiles.p50
  const p5 = percentiles.p5 ?? p50
  const p95 = percentiles.p95 ?? p50
  if (p50 == null) return null

  let betterHigher
  if (norm.direction === 'higher_better') betterHigher = true
  else if (norm.direction === 'lower_better') betterHigher = false
  else betterHigher = optTarget > p50

  let pos
  if (betterHigher) {
    if (v >= optTarget) pos = 100
    else if (v <= p5) pos = 0
    else if (v <= p50) pos = 50 * (v - p5) / (p50 - p5)
    else pos = 50 + 50 * (v - p50) / (optTarget - p50)
  } else {
    if (v <= optTarget) pos = 100
    else if (v >= p95) pos = 0
    else if (v >= p50) pos = 50 * (p95 - v) / (p95 - p50)
    else pos = 50 + 50 * (p50 - v) / (p50 - optTarget)
  }

  return Math.max(0, Math.min(100, pos))
}

export default function NormsIndicator({ value, norm, size }) {
  inject()
  const pos = spectrumPosition(value, norm)
  if (pos == null) return null

  const barW = size === 'sm' ? 36 : size === 'lg' ? 80 : 52
  const barH = size === 'sm' ? 3 : 4
  const dotS = size === 'sm' ? 8 : 10

  const p = norm?.percentiles
  const tooltipContent = p ? `Median: ${p.p50 ?? '—'}\n25–75%: ${p.p25 ?? '—'} – ${p.p75 ?? '—'}\nOptimal: ${norm.optimal_range || '—'}` : `Optimal: ${norm.optimal_range || '—'}`

  return (
    <Tooltip content={tooltipContent}>
      <span className="norms-indicator">
        <span
          className="norms-indicator-bar"
          style={{
            width: barW,
            height: barH,
            background: 'linear-gradient(to right, #ef4444, #eab308 50%, #22c55e)',
          }}
        >
          <span
            className="norms-indicator-dot"
            style={{
              left: `${pos}%`,
              width: dotS,
              height: dotS,
              top: `${-(dotS - barH) / 2}px`,
            }}
          />
        </span>
      </span>
    </Tooltip>
  )
}
