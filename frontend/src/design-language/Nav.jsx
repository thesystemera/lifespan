import { memo, useEffect, useRef, useState } from 'react'
import { useProcessingSections } from '../context/ProcessingContext'
import { createCSSInjector } from './theme'
import { ANIM, DURATION, initMotion } from './motion'

const CSS = `
.nav-link{background:transparent;color:var(--text-secondary);border:none;padding:0.4rem 0.75rem;font-size:0.85rem;font-weight:500;border-radius:var(--radius-sm);transition:all ${DURATION.quick}ms;cursor:pointer;text-align:left;white-space:nowrap}
.nav-link:hover{background:var(--surface-raised);color:var(--text)}
.nav-link.has-data{color:var(--text)}
.nav-link.has-data::after{content:'';display:inline-block;width:5px;height:5px;border-radius:50%;background:var(--accent);margin-left:0.3rem;vertical-align:middle;box-shadow:0 0 6px var(--accent)}
.nav-link.glow-pulse{color:var(--accent)}
.nav-link.glow-pulse::after{animation:${ANIM.dotPulse} 2s ease-out}

.nav-backdrop{display:none;position:fixed;inset:0;z-index:98;background:transparent}
.nav-backdrop.open{display:block}
.nav-menu{display:flex;position:fixed;top:56px;left:1.5rem;z-index:99;width:min(280px,calc(100vw - 2rem));background:rgba(7,11,20,.95);-webkit-backdrop-filter:blur(20px);backdrop-filter:blur(20px);border:1px solid var(--border-visible);border-radius:var(--radius);box-shadow:var(--shadow-lg);padding:.45rem;flex-direction:column;gap:.15rem;max-height:0;overflow:hidden;opacity:0;pointer-events:none;transform:translateY(-4px);transition:max-height ${DURATION.normal}ms var(--transition),opacity ${DURATION.normal}ms var(--transition),transform ${DURATION.normal}ms var(--transition)}
.nav-menu.open{max-height:min(70vh,520px);opacity:1;overflow-y:auto;pointer-events:auto;transform:translateY(0)}
.nav-menu .nav-link{width:100%;min-height:42px;padding:.7rem .8rem;font-size:.9rem;white-space:normal}
.nav-menu .nav-link.has-data::after{display:none}
.nav-menu .nav-link.has-data::before{content:'';width:6px;height:6px;border-radius:50%;background:var(--accent);flex-shrink:0;margin-right:.5rem;vertical-align:middle;box-shadow:0 0 6px var(--accent)}
.nav-menu .nav-link.glow-pulse{animation:${ANIM.navGlow} 2.2s ease-out}
@media (prefers-reduced-motion:reduce){.nav-link,.nav-link.glow-pulse::after,.nav-menu,.nav-menu .nav-link.glow-pulse{animation:none;transition:none}}

@media(max-width:768px){.nav-menu{top:48px;left:0;right:0;width:auto;border-left:none;border-right:none;border-top:none;border-radius:0;padding:.5rem .75rem;padding-bottom:calc(.75rem + env(safe-area-inset-bottom,0px));max-height:0}.nav-menu.open{max-height:60vh}}
`

const inject = createCSSInjector(CSS)

const Nav = memo(function Nav({ links, onNavigate, expanded, onClose }) {
  inject()
  initMotion()
  const { sectionStates } = useProcessingSections()

  const prevGlowKeys = useRef({})
  const pulseTimers = useRef({})
  const [pulsingLinks, setPulsingLinks] = useState(new Set())

  useEffect(() => {
    Object.entries(sectionStates).forEach(([id, st]) => {
      const prevKey = prevGlowKeys.current[id] || 0
      if (st.glowKey > prevKey) {
        setPulsingLinks((prev) => new Set([...prev, id]))
        clearTimeout(pulseTimers.current[id])
        pulseTimers.current[id] = setTimeout(() => {
          setPulsingLinks((prev) => {
            const next = new Set(prev)
            next.delete(id)
            return next
          })
        }, 2200)
      }
      prevGlowKeys.current[id] = st.glowKey
    })
  }, [sectionStates])

  useEffect(() => {
    const timers = pulseTimers.current
    return () => Object.values(timers).forEach((timer) => clearTimeout(timer))
  }, [])

  useEffect(() => {
    if (!expanded) return
    const handler = (e) => {
      if (!e.target.closest('.nav-menu') && !e.target.closest('.topbar-brand')) {
        onClose()
      }
    }
    const onKeyDown = (e) => {
      if (e.key === 'Escape') onClose()
    }
    document.addEventListener('pointerdown', handler, true)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('pointerdown', handler, true)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [expanded, onClose])

  const navigate = (id) => {
    onClose()
    setTimeout(() => onNavigate(id), 250)
  }

  const renderLink = (link) => {
    const st = sectionStates[link.id]
    const hasData = st?.hasData
    const pulsing = pulsingLinks.has(link.id)
    return (
      <button
        key={link.id}
        className={`nav-link${hasData ? ' has-data' : ''}${pulsing ? ' glow-pulse' : ''}`}
        onClick={() => navigate(link.id)}
      >
        {link.label}
      </button>
    )
  }

  return (
    <>
      <div className={`nav-backdrop${expanded ? ' open' : ''}`} onClick={onClose} />
      <nav className={`nav-menu${expanded ? ' open' : ''}`}>
        {links.map(renderLink)}
      </nav>
    </>
  )
})

export default Nav
