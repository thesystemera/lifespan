import { createCSSInjector } from './theme'

export const DURATION = {
  quick: 120,
  normal: 200,
  slow: 350,
  glacial: 500,
}

export const EASING = {
  ease: 'ease',
  easeOut: 'cubic-bezier(0.2, 0.8, 0.2, 1)',
  easeIn: 'cubic-bezier(0.55, 0, 1, 0.45)',
  easeSoft: 'cubic-bezier(0.35, 0, 0.2, 1)',
  easeBounce: 'cubic-bezier(0.34, 1.56, 0.64, 1)',
}

export const ANIM = {
  fadeIn: 'ls-fade-in',
  fadeOut: 'ls-fade-out',
  slideUp: 'ls-slide-up',
  slideDown: 'ls-slide-down',
  slideLeft: 'ls-slide-left',
  slideRight: 'ls-slide-right',
  zoomIn: 'ls-zoom-in',
  zoomOut: 'ls-zoom-out',
  cardEnter: 'ls-card-enter',
  shimmer: 'ls-shimmer',
  spin: 'ls-spin',
  bounce: 'ls-bounce',
  pulse: 'ls-pulse',
  chipIn: 'ls-chip-in',
  breathFade: 'ls-breath-fade',
  dotPulse: 'ls-dot-pulse',
  navGlow: 'ls-nav-glow',
  sectionGlow: 'ls-section-glow',
  dropTargetPulse: 'ls-drop-target-pulse',
  tileExit: 'ls-tile-exit',
  triggerBar: 'ls-trigger-bar',
  statusPop: 'ls-status-pop',
  fabGlow: 'ls-fab-glow',
  fabPulse: 'ls-fab-pulse',
  numberSettle: 'ls-number-settle',
}

const KEYFRAMES_CSS = `
@keyframes ${ANIM.fadeIn} { from { opacity: 0 } to { opacity: 1 } }
@keyframes ${ANIM.fadeOut} { from { opacity: 1 } to { opacity: 0 } }
@keyframes ${ANIM.slideUp} { from { opacity: 0; transform: translateY(16px) } to { opacity: 1; transform: translateY(0) } }
@keyframes ${ANIM.slideDown} { from { opacity: 0; transform: translateY(-8px) } to { opacity: 1; transform: translateY(0) } }
@keyframes ${ANIM.slideLeft} { from { transform: translateX(100%) } to { transform: translateX(0) } }
@keyframes ${ANIM.slideRight} { from { transform: translateX(-100%) } to { transform: translateX(0) } }
@keyframes ${ANIM.zoomIn} { from { opacity: 0; transform: scale(0.92) } to { opacity: 1; transform: scale(1) } }
@keyframes ${ANIM.zoomOut} { from { opacity: 1; transform: scale(1) } to { opacity: 0; transform: scale(0.94) } }
@keyframes ${ANIM.cardEnter} { 0% { opacity: 0; transform: scale(0.94) } 70% { opacity: 1; transform: scale(1.018) } 100% { opacity: 1; transform: scale(1) } }
@keyframes ${ANIM.shimmer} { 0% { background-position: 200% 0 } 100% { background-position: -200% 0 } }
@keyframes ${ANIM.spin} { to { transform: rotate(360deg) } }
@keyframes ${ANIM.bounce} { 0%, 80%, 100% { transform: scale(0) } 40% { transform: scale(1) } }
@keyframes ${ANIM.pulse} { 0%, 100% { opacity: 0.5 } 50% { opacity: 1 } }
@keyframes ${ANIM.chipIn} { from { opacity: 0; transform: translateY(4px) } to { opacity: 1; transform: translateY(0) } }
@keyframes ${ANIM.breathFade} { 0% { opacity: 0.6 } 50% { opacity: 0.35 } 100% { opacity: 0 } }
@keyframes ${ANIM.dotPulse} { 0% { box-shadow: 0 0 2px var(--accent) } 40% { box-shadow: 0 0 14px 4px var(--accent) } 100% { box-shadow: 0 0 6px var(--accent) } }
@keyframes ${ANIM.navGlow} { 0% { box-shadow: inset 0 0 0 0 rgba(94,234,212,0.55); background: rgba(94,234,212,0.12) } 40% { box-shadow: inset 0 0 18px 4px rgba(94,234,212,0.25) } 100% { box-shadow: inset 0 0 0 0 rgba(94,234,212,0); background: transparent } }
@keyframes ${ANIM.sectionGlow} { 0% { box-shadow: 0 0 0 0 rgba(94,234,212,0.55) } 40% { box-shadow: 0 0 24px 4px rgba(94,234,212,0.35) } 100% { box-shadow: 0 0 0 0 rgba(94,234,212,0) } }
@keyframes ${ANIM.dropTargetPulse} { 0%, 100% { opacity: 0.45 } 50% { opacity: 1 } }
@keyframes ${ANIM.tileExit} { 0% { opacity: 1; transform: scale(1) } 100% { opacity: 0; transform: scale(0.9) } }
@keyframes ${ANIM.triggerBar} { 0% { transform: translateX(-100%) } 100% { transform: translateX(400%) } }
@keyframes ${ANIM.statusPop} { from { opacity: 0; transform: scale(0.75) } to { opacity: 1; transform: scale(1) } }
@keyframes ${ANIM.fabGlow} { 0%, 100% { box-shadow: 0 4px 24px rgba(94,234,212,0.3), 0 0 0 0 rgba(94,234,212,0.4) } 50% { box-shadow: 0 4px 28px rgba(94,234,212,0.4), 0 0 0 6px rgba(94,234,212,0) } }
@keyframes ${ANIM.fabPulse} { 0%, 100% { box-shadow: 0 0 0 0 rgba(94,234,212,0.4) } 50% { box-shadow: 0 0 0 12px rgba(94,234,212,0) } }
@keyframes ${ANIM.numberSettle} { from { opacity: 0; transform: translateY(7px); filter: blur(2px) } to { opacity: 1; transform: translateY(0); filter: blur(0) } }
`

const injectKeyframes = createCSSInjector(KEYFRAMES_CSS)

export function initMotion() {
  injectKeyframes()
}

export function ms(value) {
  return `${value}ms`
}

export function transition(property, duration, easing) {
  return `${property} ${ms(duration)} ${easing}`
}

export const motion = {
  easeOut: EASING.easeOut,
  easeSoft: EASING.easeSoft,
  tileEnterMs: DURATION.slow,
  tileStaggerWindowMs: 620,
  tileExitMs: DURATION.slow,
  trayExitMs: DURATION.glacial,
}
