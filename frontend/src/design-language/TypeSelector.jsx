import Tooltip from './Tooltip'
import { createCSSInjector } from './theme'
import { ANIM, DURATION, EASING, initMotion } from './motion'

const CSS = `

.insight-type-selector{display:flex;flex-wrap:wrap;gap:.35rem;justify-content:center}
.type-chip{display:inline-flex;align-items:center;gap:.3rem;background:rgba(18,25,45,.5);border:1px solid var(--border);border-radius:var(--radius-sm);padding:.3rem .6rem;font-size:.78rem;color:var(--text-muted);cursor:pointer;transition:all ${DURATION.quick}ms ${EASING.easeOut};font-family:inherit}
.type-chip:hover{border-color:var(--accent);color:var(--text)}
.type-chip.active{background:rgba(94,234,212,.1);border-color:var(--accent);color:var(--accent)}
.type-chip:disabled{opacity:.5;cursor:not-allowed}
.type-chip.unavailable{opacity:.35;cursor:not-allowed;border-style:dashed}
.type-chip.generating{border-color:var(--accent);opacity:1}
.type-chip .type-spinner{display:inline-block;width:10px;height:10px;border:2px solid var(--accent);border-top-color:transparent;border-radius:50%;animation:${ANIM.spin} .6s linear infinite;margin-left:.3rem}
.type-chip .type-icon{font-size:.9rem}
.type-chip .type-label{font-weight:500;white-space:nowrap}
`

const inject = createCSSInjector(CSS)

export default function TypeSelector({ types, value, onSelect, generating, disabled, unavailable }) {
  inject()
  initMotion()
  const isUnavailable = (key) => unavailable && unavailable.has(key)
  return (
    <div className="insight-type-selector">
      {Object.entries(types).map(([key, config]) => {
        const blocked = disabled || isUnavailable(key)
        const active = value === key
        return (
        <Tooltip key={key} content={config.hint}>
          <button
            className={`type-chip${active ? ' active' : ''}${generating && active ? ' generating' : ''}${isUnavailable(key) ? ' unavailable' : ''}`}
            onClick={() => { if (!blocked) onSelect(key) }}
            disabled={blocked || generating}
          >
          {(() => { const Icon = config.icon; return <span className="type-icon"><Icon size={16} /></span> })()}
          <span className="type-label">{config.label}</span>
          {generating && active && <span className="type-spinner" />}
        </button>
        </Tooltip>
      )})}
    </div>
  )
}
