import { useState, useEffect, useRef } from 'react'
import { Download, X } from 'lucide-react'
import Tooltip from './Tooltip'
import { createCSSInjector } from './theme'
import { DURATION, EASING, initMotion } from './motion'

const DISMISS_KEY = 'pwa-install-dismissed'
const DISMISS_DAYS = 7

const CSS = `

.install-banner {
  position: fixed;
  bottom: 1rem;
  left: 50%;
  transform: translateX(-50%) translateY(120%);
  z-index: 9990;
  display: flex;
  align-items: center;
  gap: 0.75rem;
  padding: 0.7rem 1rem;
  background: var(--surface-raised);
  border: 1px solid var(--border-visible);
  border-radius: var(--radius);
  box-shadow: var(--shadow-lg);
  -webkit-backdrop-filter: blur(16px);
  backdrop-filter: blur(16px);
  color: var(--text);
  font-size: 0.85rem;
  font-weight: 500;
  white-space: nowrap;
  transition: transform ${DURATION.slow}ms ${EASING.easeOut};
  max-width: calc(100vw - 2rem);
}
.install-banner.visible {
  transform: translateX(-50%) translateY(0);
}
.install-banner-btn {
  background: var(--accent);
  color: #070b14;
  border: none;
  padding: 0.4rem 0.85rem;
  font-size: 0.8rem;
  font-weight: 600;
  border-radius: var(--radius-sm);
  cursor: pointer;
  transition: opacity ${DURATION.quick}ms;
}
.install-banner-btn:hover {
  opacity: 0.85;
}
.install-banner-dismiss {
  background: transparent;
  color: var(--text-muted);
  border: none;
  padding: 0.25rem;
  cursor: pointer;
  border-radius: var(--radius-sm);
  line-height: 1;
}
.install-banner-dismiss:hover {
  color: var(--text);
  background: var(--surface-hover);
}
@media (max-width: 768px) {
  .install-banner {
    bottom: calc(0.75rem + env(safe-area-inset-bottom, 0px));
  }
}
`

const inject = createCSSInjector(CSS)
function wasRecentlyDismissed() {
  try {
    const ts = localStorage.getItem(DISMISS_KEY)
    if (!ts) return false
    const age = Date.now() - parseInt(ts, 10)
    return age < DISMISS_DAYS * 24 * 60 * 60 * 1000
  } catch { return false }
}

function isStandalone() {
  if (typeof window === 'undefined') return true
  return window.matchMedia('(display-mode: standalone)').matches
}

export default function InstallBanner() {
  inject()
  initMotion()
  const [visible, setVisible] = useState(false)
  const promptRef = useRef(null)

  useEffect(() => {
    if (isStandalone() || wasRecentlyDismissed()) return

    const onPrompt = (e) => {
      e.preventDefault()
      promptRef.current = e
      setVisible(true)
    }

    window.addEventListener('beforeinstallprompt', onPrompt)
    return () => window.removeEventListener('beforeinstallprompt', onPrompt)
  }, [])

  if (!visible) return null

  const install = async () => {
    const prompt = promptRef.current
    if (!prompt) return
    prompt.prompt()
    const { outcome } = await prompt.userChoice
    if (outcome === 'accepted') {
      setVisible(false)
      promptRef.current = null
    }
  }

  const dismiss = () => {
    setVisible(false)
    try { localStorage.setItem(DISMISS_KEY, String(Date.now())) } catch { /* noop */ }
  }

  return (
    <div className={`install-banner ${visible ? 'visible' : ''}`}>
      <Download size={16} />
      <span>Install Lifespan</span>
      <button className="install-banner-btn" onClick={install}>Install</button>
      <Tooltip content="Dismiss"><button type="button" className="install-banner-dismiss" onClick={dismiss} aria-label="Dismiss install prompt"><X size={14} /></button></Tooltip>
    </div>
  )
}
