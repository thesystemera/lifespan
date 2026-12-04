import { useState, useRef, useEffect } from 'react'
import { ChevronLeft, ChevronRight, ChevronDown } from 'lucide-react'
import { createCSSInjector } from './theme'
import { DURATION, initMotion } from './motion'

const CSS = `

.step-selector{display:inline-flex;align-items:center;gap:0.1rem;position:relative;user-select:none;touch-action:pan-y}
.step-arrow{display:inline-flex;align-items:center;justify-content:center;background:none;border:none;color:var(--text-muted);cursor:pointer;padding:0.2rem;border-radius:6px;transition:color ${DURATION.quick}ms,background ${DURATION.quick}ms}
.step-arrow:hover:not(:disabled){color:var(--text);background:rgba(255,255,255,0.06)}
.step-arrow:disabled{opacity:0.3;cursor:default}
.step-value{display:inline-flex;align-items:center;gap:0.25rem;background:transparent;border:1px solid var(--border);border-radius:6px;color:var(--text);font:inherit;font-size:0.75rem;cursor:pointer;padding:0.25rem 0.55rem;min-width:62px;justify-content:center;white-space:nowrap;transition:border-color ${DURATION.quick}ms}
.step-value:hover{border-color:rgba(255,255,255,0.2)}
.step-value .step-chevron{color:var(--text-muted);flex-shrink:0}
.step-value .step-icon{color:var(--text-muted);flex-shrink:0}
.step-menu{position:absolute;top:100%;left:50%;transform:translateX(-50%);margin-top:4px;z-index:40;background:var(--surface-raised);border:1px solid var(--border-visible);border-radius:8px;padding:0.25rem;box-shadow:0 10px 28px rgba(0,0,0,0.45);display:flex;flex-direction:column;gap:1px;min-width:104px;animation:stepMenuIn ${DURATION.quick}ms ease}
.step-menu-item{background:none;border:none;text-align:left;font:inherit;font-size:0.75rem;color:var(--text-secondary);cursor:pointer;padding:0.3rem 0.55rem;border-radius:5px;white-space:nowrap;transition:background ${DURATION.quick}ms,color ${DURATION.quick}ms}
.step-menu-item:hover{background:rgba(255,255,255,0.06);color:var(--text)}
.step-menu-item.active{color:var(--accent)}
@keyframes stepMenuIn{from{opacity:0;transform:translateX(-50%) translateY(-4px)}to{opacity:1;transform:translateX(-50%) translateY(0)}}
`

const inject = createCSSInjector(CSS)

export default function StepSelector({ options, value, onChange, icon: Icon }) {
  inject()
  initMotion()
  const [open, setOpen] = useState(false)
  const rootRef = useRef(null)
  const touchX = useRef(null)

  const idx = Math.max(0, options.findIndex((o) => o.value === value))
  const cur = options[idx] || options[0]

  const step = (dir) => {
    const ni = Math.min(options.length - 1, Math.max(0, idx + dir))
    if (ni !== idx) onChange(options[ni].value)
  }

  useEffect(() => {
    if (!open) return undefined
    const onDoc = (e) => { if (rootRef.current && !rootRef.current.contains(e.target)) setOpen(false) }
    const onKey = (e) => { if (e.key === 'Escape') setOpen(false) }
    document.addEventListener('mousedown', onDoc)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDoc)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  const onTouchStart = (e) => { touchX.current = e.touches[0].clientX }
  const onTouchEnd = (e) => {
    if (touchX.current == null) return
    const dx = e.changedTouches[0].clientX - touchX.current
    if (Math.abs(dx) > 30) step(dx < 0 ? 1 : -1)
    touchX.current = null
  }

  return (
    <div className="step-selector" ref={rootRef} onTouchStart={onTouchStart} onTouchEnd={onTouchEnd}>
      <button type="button" className="step-arrow" disabled={idx <= 0} aria-label="Previous" onClick={(e) => { e.stopPropagation(); step(-1) }}>
        <ChevronLeft size={14} />
      </button>
      <button type="button" className="step-value" aria-haspopup="listbox" aria-expanded={open} onClick={(e) => { e.stopPropagation(); setOpen((o) => !o) }}>
        {Icon && <Icon size={13} className="step-icon" />}
        {cur?.label}
        <ChevronDown size={12} className="step-chevron" />
      </button>
      <button type="button" className="step-arrow" disabled={idx >= options.length - 1} aria-label="Next" onClick={(e) => { e.stopPropagation(); step(1) }}>
        <ChevronRight size={14} />
      </button>
      {open && (
        <div className="step-menu" role="listbox">
          {options.map((o) => (
            <button
              key={o.value}
              type="button"
              role="option"
              aria-selected={o.value === value}
              className={`step-menu-item${o.value === value ? ' active' : ''}`}
              onClick={(e) => { e.stopPropagation(); onChange(o.value); setOpen(false) }}
            >
              {o.label}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
