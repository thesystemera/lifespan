import { ChevronDown, ChevronRight } from 'lucide-react'
import Tooltip from './Tooltip'
import { createCSSInjector } from './theme'
import { DURATION, initMotion } from './motion'

const CSS = `

.toggle-legend{display:flex;flex-wrap:wrap;gap:0.35rem 0.6rem;justify-content:center;align-items:center}
.toggle-legend-chip{display:inline-flex;align-items:center;border-radius:6px}
.toggle-legend-item{display:flex;align-items:center;gap:0.35rem;font-size:0.75rem;color:var(--text-secondary);cursor:pointer;user-select:none;background:none;border:none;padding:0.2rem;font:inherit;transition:opacity ${DURATION.normal}ms,background ${DURATION.normal}ms;border-radius:6px}
.toggle-legend-item:hover{color:var(--text);background:rgba(255,255,255,0.04)}
.toggle-legend-item[aria-pressed="false"]{opacity:0.4}
.toggle-legend-item[aria-pressed="false"]:hover{opacity:0.65}
.toggle-legend-expand{display:inline-flex;align-items:center;justify-content:center;background:none;border:none;cursor:pointer;color:var(--text-muted);padding:0.2rem 0.1rem;font:inherit;border-radius:6px;transition:color ${DURATION.normal}ms,background ${DURATION.normal}ms}
.toggle-legend-expand:hover{color:var(--text);background:rgba(255,255,255,0.04)}
.toggle-dot{display:inline-block;width:6px;height:6px;border-radius:50%;background:var(--dot-color,#5eead4);flex-shrink:0}
.toggle-legend-label{white-space:nowrap}
.toggle-legend-item--enter{animation:toggleLegendIn ${DURATION.normal}ms ease backwards}
@keyframes toggleLegendIn{from{opacity:0;transform:translateX(-6px) scale(0.95)}to{opacity:1;transform:none}}
`

const inject = createCSSInjector(CSS)

export default function ToggleLegend({ items }) {
  inject()
  initMotion()
  return (
    <div className="toggle-legend">
      {items.map(({ key, label, color, checked, onChange, icon: Icon, tooltip, expandable, expanded, onExpand, enter }) => {
        const Chevron = expanded ? ChevronDown : ChevronRight
        const chip = (
          <span key={key} className="toggle-legend-chip">
            <button
              type="button"
              className={`toggle-legend-item${enter ? ' toggle-legend-item--enter' : ''}`}
              style={{ '--dot-color': color }}
              aria-pressed={checked}
              onClick={() => onChange(!checked)}
            >
              {Icon ? <Icon size={15} color={color} strokeWidth={2.5} /> : <span className="toggle-dot" />}
              {label && <span className="toggle-legend-label">{label}</span>}
            </button>
            {expandable && (
              <button
                type="button"
                className="toggle-legend-expand"
                aria-expanded={!!expanded}
                onClick={onExpand}
              >
                <Chevron size={13} />
              </button>
            )}
          </span>
        )
        return tooltip ? <Tooltip key={key} content={tooltip}>{chip}</Tooltip> : chip
      })}
    </div>
  )
}
