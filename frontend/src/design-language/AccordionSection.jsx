import { useState, useEffect, useRef } from 'react'
import { ChevronDown } from 'lucide-react'
import { createCSSInjector } from './theme'
import { ANIM, DURATION, EASING, initMotion } from './motion'

const CSS = `
.accordion-section{margin-bottom:.75rem;background:rgba(18,25,45,.5);-webkit-backdrop-filter:blur(12px);backdrop-filter:blur(12px);overflow:hidden;transition:border-color var(--transition),box-shadow var(--transition);animation:${ANIM.cardEnter} ${DURATION.slow}ms ${EASING.easeOut} both}
.accordion-section:hover{border-color:var(--border-visible);box-shadow:var(--shadow)}
.accordion-header{display:flex;justify-content:space-between;align-items:center;padding:.85rem 1.25rem;cursor:pointer;user-select:none;transition:background var(--transition)}
.accordion-header:hover{background:rgba(255,255,255,.02)}
.accordion-title{font-size:.95rem;font-weight:600;color:var(--text)}
.accordion-chevron{font-size:.75rem;color:var(--text-muted);transition:transform ${DURATION.normal}ms;flex-shrink:0}
.accordion-chevron.open{transform:rotate(180deg)}
.accordion-actions{display:flex;align-items:center;gap:.5rem;flex:1 1 auto;justify-content:flex-end;margin-right:.75rem;min-width:0}
.accordion-body{display:grid;grid-template-rows:1fr;opacity:1;transition:grid-template-rows ${DURATION.normal}ms ease,opacity ${DURATION.quick}ms ease}
.accordion-body.collapsed{grid-template-rows:0fr;opacity:0}
.accordion-body-inner{overflow:hidden;padding:0 1.25rem 1.25rem}
.accordion-section.muted{opacity:.45;pointer-events:none}
.accordion-section.muted .accordion-header{cursor:default}
.accordion-section.muted .accordion-title{color:var(--text-muted)}
.accordion-header.muted{cursor:default}
.accordion-header.muted:hover{background:transparent}
.accordion-section.glow{animation:${ANIM.sectionGlow} 2.2s ease-out;border-radius:var(--radius)}
@media (max-width:768px){.accordion-header{padding:.85rem 1rem}.accordion-actions{gap:.4rem;margin-right:.5rem;flex:0 1 auto}}
@media (prefers-reduced-motion:reduce){.accordion-section,.accordion-section.glow{animation:none}.accordion-chevron,.accordion-body{transition:none}.accordion-chevron.open{transform:none}}
`

const inject = createCSSInjector(CSS)

export default function AccordionSection({ id, title, icon, defaultExpanded, muted, glowKey, actions, children }) {
  inject()
  initMotion()
  const [expanded, setExpanded] = useState(() => {
    const saved = localStorage.getItem(`accordion-${id}`)
    return saved !== null ? saved === 'true' : defaultExpanded
  })
  const [glowing, setGlowing] = useState(false)
  const glowTimer = useRef(null)
  const prevGlowKey = useRef(glowKey)

  useEffect(() => {
    if (glowKey !== undefined && glowKey !== prevGlowKey.current) {
      prevGlowKey.current = glowKey
      setGlowing(true)
      clearTimeout(glowTimer.current)
      glowTimer.current = setTimeout(() => setGlowing(false), 2200)
    }
    return () => clearTimeout(glowTimer.current)
  }, [glowKey])

  useEffect(() => {
    setExpanded((_prev) => {
      const saved = localStorage.getItem(`accordion-${id}`)
      if (saved !== null) return saved === 'true'
      return defaultExpanded
    })
  }, [defaultExpanded, id])

  const toggle = () => {
    if (muted) return
    setExpanded((prev) => {
      const next = !prev
      localStorage.setItem(`accordion-${id}`, String(next))
      return next
    })
  }

  const isOpen = muted ? false : expanded

  return (
    <section
      className={`accordion-section${muted ? ' muted' : ''}${glowing ? ' glow' : ''}`}
      id={id}
    >
      <div className={`accordion-header${muted ? ' muted' : ''}`} onClick={toggle}>
        <span className="accordion-title">{icon && (() => { const Icon = icon; return <Icon size={18} className="accordion-icon" /> })()} {title}</span>
        {actions && (
          <span className="accordion-actions" onClick={(e) => e.stopPropagation()}>
            {actions}
          </span>
        )}
        {!muted && <ChevronDown size={14} className={`accordion-chevron ${isOpen ? 'open' : ''}`} />}
      </div>
      <div className={`accordion-body ${isOpen ? 'open' : 'collapsed'}`}>
        <div className="accordion-body-inner">
          {children}
        </div>
      </div>
    </section>
  )
}
