import { useState, useRef, useCallback, useEffect } from 'react'
import { createPortal } from 'react-dom'
import { createCSSInjector } from './theme'
import { DURATION, EASING, initMotion } from './motion'

const CSS = `

.dl-tooltip-wrap{display:inline-flex}
.dl-tooltip-portal{position:fixed;z-index:9999;pointer-events:none;opacity:0;transition:opacity ${DURATION.quick}ms ${EASING.easeOut},transform ${DURATION.quick}ms ${EASING.easeOut};transform:translateY(4px)}
.dl-tooltip-portal.visible{opacity:1;transform:translateY(0)}
.dl-tooltip-inner{background:var(--surface-raised);border:1px solid var(--border-visible);border-radius:10px;padding:0.5rem 0.75rem;box-shadow:0 6px 24px rgba(0,0,0,0.5);font-size:0.7rem;line-height:1.5;color:var(--text);max-width:min(280px,58vw);white-space:normal;word-wrap:break-word;overflow-wrap:break-word}
`

const inject = createCSSInjector(CSS)

export default function Tooltip({ content, children, style }) {
  inject()
  initMotion()
  const [visible, setVisible] = useState(false)
  const [pos, setPos] = useState({ x: 0, y: 0 })
  const wrapRef = useRef(null)
  const timer = useRef(null)

  const updatePos = useCallback(() => {
    if (!wrapRef.current) return
    const r = wrapRef.current.getBoundingClientRect()
    setPos({ x: r.left + r.width / 2, y: r.top - 8 })
  }, [])

  const show = useCallback(() => {
    clearTimeout(timer.current)
    updatePos()
    timer.current = setTimeout(() => setVisible(true), 250)
  }, [updatePos])
  const hide = useCallback(() => {
    clearTimeout(timer.current)
    timer.current = setTimeout(() => setVisible(false), 80)
  }, [])

  useEffect(() => {
    if (visible) {
      const onScroll = () => { updatePos() }
      window.addEventListener('scroll', onScroll, true)
      return () => window.removeEventListener('scroll', onScroll, true)
    }
  }, [visible, updatePos])

  if (!content) return children

  return (
    <span ref={wrapRef} className="dl-tooltip-wrap" style={style} onMouseEnter={show} onMouseLeave={hide}>
      {children}
      {createPortal(
        <span className={`dl-tooltip-portal${visible ? ' visible' : ''}`} style={{ left: pos.x, top: pos.y, transform: `translate(-50%, -100%)${visible ? '' : ' translateY(4px)'}` }}>
          <span className="dl-tooltip-inner">{content}</span>
        </span>,
        document.body
      )}
    </span>
  )
}
