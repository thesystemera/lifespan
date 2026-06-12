import { WifiOff } from 'lucide-react'
import { createCSSInjector } from './theme'
import { DURATION, EASING, initMotion } from './motion'

const CSS = `
.offline-banner {
  position: fixed;
  top: 0;
  left: 0;
  right: 0;
  z-index: 9999;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 0.5rem;
  padding: 0.5rem 1rem;
  background: var(--warning-surface);
  border-bottom: 1px solid var(--warning-border);
  color: var(--warning-text);
  font-size: 0.8rem;
  font-weight: 500;
  transform: translateY(-100%);
  transition: transform ${DURATION.slow}ms ${EASING.easeOut};
}
.offline-banner.visible {
  transform: translateY(0);
}
`

const inject = createCSSInjector(CSS)

export default function OfflineBanner({ show }) {
  inject()
  initMotion()
  return (
    <div className={`offline-banner${show ? ' visible' : ''}`}>
      <WifiOff size={14} />
      <span>You're offline — showing cached data</span>
    </div>
  )
}
