import { useEffect, useRef, useState } from 'react'
import { createCSSInjector } from './theme'

const CSS = `
.rotating-words{display:inline-grid;position:relative;overflow:hidden;vertical-align:bottom;text-align:inherit}
.rotating-words > span{grid-area:1/1;white-space:nowrap;opacity:0;transform:translateY(8px);transition:opacity .4s ease,transform .45s cubic-bezier(.2,.8,.2,1);justify-self:center}
.rotating-words > span[data-state="active"]{opacity:1;transform:translateY(0)}
.rotating-words > span[data-state="leaving"]{opacity:0;transform:translateY(-8px)}
@media (prefers-reduced-motion:reduce){.rotating-words > span{transition:none;transform:none}}
`

const inject = createCSSInjector(CSS)

function prefersReducedMotion() {
  return typeof window !== 'undefined'
    && typeof window.matchMedia === 'function'
    && window.matchMedia('(prefers-reduced-motion: reduce)').matches
}

export default function RotatingWords({ words = [], interval = 2600, paused = false, className = '', style }) {
  inject()
  const [active, setActive] = useState(0)
  const [leaving, setLeaving] = useState(-1)
  const [hovered, setHovered] = useState(false)
  const reduced = useRef(prefersReducedMotion())

  useEffect(() => {
    if (reduced.current || words.length < 2 || paused || hovered) return undefined
    const timer = setInterval(() => {
      setActive((current) => {
        setLeaving(current)
        return (current + 1) % words.length
      })
    }, interval)
    return () => clearInterval(timer)
  }, [words.length, interval, paused, hovered])

  if (!words.length) return null
  return (
    <span
      className={`rotating-words ${className}`.trim()}
      style={style}
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
    >
      {words.map((word, index) => (
        <span
          key={word}
          data-state={index === active ? 'active' : index === leaving ? 'leaving' : undefined}
          aria-hidden={index === active ? undefined : 'true'}
        >
          {word}
        </span>
      ))}
    </span>
  )
}
