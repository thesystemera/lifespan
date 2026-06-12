import Tooltip from './Tooltip'
import { createCSSInjector } from './theme'
import { DURATION, initMotion } from './motion'

const CSS = `

.toggle-legend{display:flex;flex-wrap:wrap;gap:0.35rem 0.6rem;justify-content:center}
.toggle-legend-item{display:flex;align-items:center;gap:0.35rem;font-size:0.75rem;color:var(--text-secondary);cursor:pointer;user-select:none;background:none;border:none;padding:0.2rem;font:inherit;transition:opacity ${DURATION.normal}ms;border-radius:6px}
.toggle-legend-item:hover{color:var(--text-primary);background:rgba(255,255,255,0.04)}
.toggle-legend-item[aria-pressed="false"]{opacity:0.4}
.toggle-legend-item[aria-pressed="false"]:hover{opacity:0.65}
.toggle-dot{display:inline-block;width:6px;height:6px;border-radius:50%;background:var(--dot-color,#5eead4);flex-shrink:0}
.toggle-legend-label{white-space:nowrap}
`

const inject = createCSSInjector(CSS)

export default function ToggleLegend({ items }) {
  inject()
  initMotion()
  return (
    <div className="toggle-legend">
      {items.map(({ key, label, color, checked, onChange, icon: Icon, tooltip }) => {
        const btn = (
          <button
            key={key}
            type="button"
            className="toggle-legend-item"
            style={{ '--dot-color': color }}
            aria-pressed={checked}
            onClick={() => onChange(!checked)}
          >
            {Icon ? <Icon size={15} color={color} strokeWidth={2.5} /> : <span className="toggle-dot" />}
            {label && <span className="toggle-legend-label">{label}</span>}
          </button>
        )
        return tooltip ? <Tooltip key={key} content={tooltip}>{btn}</Tooltip> : btn
      })}
    </div>
  )
}
