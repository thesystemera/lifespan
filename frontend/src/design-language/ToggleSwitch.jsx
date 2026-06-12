import { EyeOff } from 'lucide-react'
import { createCSSInjector } from './theme'
import { DURATION, initMotion } from './motion'

const CSS = `
.toggle-switch{display:inline-flex;align-items:center;gap:0.45rem;cursor:pointer;user-select:none;font-size:0.76rem;color:var(--text-muted);font-weight:500;border:1px solid var(--border);border-radius:var(--radius);padding:.32rem .55rem;background:transparent;transition:background var(--transition),color var(--transition),border-color var(--transition)}
.toggle-switch:hover{background:var(--surface-raised);color:var(--text);border-color:var(--border-visible)}
.toggle-switch.disabled{opacity:.45;cursor:not-allowed}
.toggle-switch.disabled:hover{background:transparent;color:var(--text-muted);border-color:var(--border)}
.toggle-switch input{position:absolute;opacity:0;width:0;height:0}
.toggle-track{width:32px;height:18px;border-radius:9px;background:rgba(255,255,255,0.12);transition:background ${DURATION.normal}ms;position:relative;flex-shrink:0}
.toggle-track::after{content:'';position:absolute;top:2px;left:2px;width:14px;height:14px;border-radius:50%;background:#fff;transition:transform ${DURATION.normal}ms;box-shadow:0 1px 3px rgba(0,0,0,0.3)}
.toggle-switch input:checked+.toggle-track{background:var(--accent)}
.toggle-switch input:checked+.toggle-track::after{transform:translateX(14px)}
.toggle-label{color:inherit;white-space:nowrap}
.toggle-count{background:var(--accent-dim);color:var(--accent);font-size:0.68rem;padding:0.1rem 0.4rem;border-radius:8px;font-weight:600;line-height:1.3}
@media (prefers-reduced-motion:reduce){.toggle-switch,.toggle-track,.toggle-track::after{transition:none}}
`

const inject = createCSSInjector(CSS)

export default function ToggleSwitch({ checked, onChange, count, label = '', disabled = false }) {
  inject()
  initMotion()
  return (
    <label className={`toggle-switch${disabled ? ' disabled' : ''}`}>
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} disabled={disabled} />
      <span className="toggle-track" />
      <EyeOff size={14} />
      {label && <span className="toggle-label">{label}</span>}
      {count != null && <span className="toggle-count">{count}</span>}
    </label>
  )
}
