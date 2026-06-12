import { ANIM, DURATION, EASING, initMotion } from './motion'
import { createCSSInjector } from './theme'

const CSS = `

.upload-results{margin-top:1rem;margin-bottom:1.5rem;will-change:transform,opacity}
.upload-results.exiting{animation:${ANIM.zoomOut} ${DURATION.glacial}ms ${EASING.easeSoft} forwards}
@media (prefers-reduced-motion:reduce){.upload-results.exiting{animation:none;opacity:0}}
`

const inject = createCSSInjector(CSS)

export default function UploadResultsTray({ exiting = false, children }) {
  inject()
  initMotion()
  return (
    <div className={`upload-results${exiting ? ' exiting' : ''}`}>
      {children}
    </div>
  )
}