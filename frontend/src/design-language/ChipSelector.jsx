import { createCSSInjector } from './theme'
import { DURATION, initMotion } from './motion'

const CSS = `

.chip-selector{display:flex;gap:0.35rem;flex-wrap:wrap}
.chip-btn{padding:0.25rem 0.65rem;border:1px solid var(--border);border-radius:6px;background:transparent;color:var(--text-secondary);font-size:0.75rem;cursor:pointer;transition:all ${DURATION.quick}ms;white-space:nowrap}
.chip-btn:hover{border-color:rgba(255,255,255,0.2);color:var(--text-primary)}
.chip-btn.active{background:rgba(255,255,255,0.06);border-color:var(--accent);color:var(--accent)}
`

const inject = createCSSInjector(CSS)
export default function ChipSelector({ options, value, onChange }) {
  inject()
  initMotion()
  return (
    <div className="chip-selector">
      {options.map(o => (
        <button key={o.value} className={`chip-btn${value === o.value ? ' active' : ''}`}
          onClick={(e) => { e.stopPropagation(); onChange(o.value); }}>
          {o.label}
        </button>
      ))}
    </div>
  )
}
