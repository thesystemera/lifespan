import { memo, useEffect, useCallback } from 'react'
import { createPortal } from 'react-dom'
import { X } from 'lucide-react'
import { createCSSInjector } from './theme'
import { ANIM, DURATION, EASING, initMotion } from './motion'

const CSS = `
.modal-overlay{position:fixed;inset:0;background:rgba(4,8,18,.7);-webkit-backdrop-filter:blur(8px);backdrop-filter:blur(8px);z-index:10000;display:flex;align-items:center;justify-content:center;padding:2rem;animation:${ANIM.fadeIn} ${DURATION.normal}ms ${EASING.easeOut}}
.modal-content{background:rgba(18,25,45,.85);-webkit-backdrop-filter:blur(20px);backdrop-filter:blur(20px);border:1px solid var(--border-visible);border-radius:var(--radius-lg);width:100%;max-width:720px;max-height:85vh;overflow-y:auto;box-shadow:var(--shadow-lg);animation:${ANIM.slideUp} ${DURATION.slow}ms ${EASING.easeOut}}
.modal-header{display:flex;justify-content:space-between;align-items:center;padding:1.25rem 1.5rem;border-bottom:1px solid var(--border);position:sticky;top:0;background:rgba(18,25,45,.9);-webkit-backdrop-filter:blur(20px);backdrop-filter:blur(20px);z-index:1}
.modal-header h3{font-size:1.1rem;font-weight:600;text-transform:capitalize}
.modal-actions{display:flex;gap:.5rem;align-items:center}
.modal-body{padding:1.5rem;position:relative}
.generating-indicator{display:flex;align-items:center;gap:1rem}
.generating-spinner{width:2rem;height:2rem;border:2px solid var(--border);border-top-color:var(--accent);border-radius:50%;animation:${ANIM.spin} .8s linear infinite}
.generating-title{color:var(--text);font-weight:600;font-size:.95rem;margin:0}
.generating-stage{color:var(--text-muted);font-size:.8rem;margin:.15rem 0 0 0}
.generating-tools{display:flex;flex-wrap:wrap;gap:.3rem;margin-top:.5rem}

@media(max-width:768px){.modal-overlay{padding:0;align-items:stretch}.modal-content{max-width:100%;max-height:100vh;max-height:100dvh;border-radius:0;border:none}.modal-header{padding:1rem;padding-top:calc(1rem + env(safe-area-inset-top,0px))}.modal-body{padding:1rem;padding-bottom:calc(1rem + env(safe-area-inset-bottom,0px))}}
@media (prefers-reduced-motion:reduce){.modal-overlay,.modal-content,.generating-spinner{animation:none}}
`

const inject = createCSSInjector(CSS)


export const BaseModal = memo(function BaseModal({ onClose, title, actions, className = '', maxWidth, hideClose, children }) {
  inject()
  initMotion()
  useEffect(() => {
    const handleKey = (e) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', handleKey)
    return () => window.removeEventListener('keydown', handleKey)
  }, [onClose])

  const handleOverlayClick = useCallback((e) => {
    if (e.target === e.currentTarget) onClose()
  }, [onClose])

  const stopProp = useCallback((e) => e.stopPropagation(), [])

  return createPortal(
    <div className="modal-overlay" onClick={handleOverlayClick}>
      <div className={`modal-content ${className}`.trim()} style={maxWidth ? { maxWidth } : undefined} onClick={stopProp}>
        <div className="modal-header">
          <h3>{title}</h3>
          <div className="modal-actions">
            {actions}
            {!hideClose && <button className="btn-ghost btn-small" onClick={onClose}><X size={18} /></button>}
          </div>
        </div>
        <div className="modal-body">
          {children}
        </div>
      </div>
    </div>,
    document.body
  )
})

export const CloseButton = memo(function CloseButton({ onClick, className = '' }) {
  inject()
  return (
    <button className={`btn-ghost btn-small ${className}`.trim()} onClick={onClick}><X size={16} /></button>
  )
})

export const GeneratingIndicator = memo(function GeneratingIndicator({ icon, label, stage, tools = [] }) {
  inject()
  return (
    <div className="generating-indicator">
      <span className="generating-spinner" />
      <div>
        {(() => { const GenIcon = icon; return <p className="generating-title"><GenIcon size={18} /> Generating {label}</p> })()}
        {stage && <p className="generating-stage">{stage}</p>}
        {tools.length > 0 && (
          <div className="generating-tools">
            {tools.map((t) => <span className="tool-chip-mono" key={t}>{t}</span>)}
          </div>
        )}
      </div>
    </div>
  )
})
