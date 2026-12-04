import { CheckCircle2, AlertTriangle, CircleSlash2 } from 'lucide-react'
import { createCSSInjector } from './theme'

const CONFIG = {
  success: {
    icon: CheckCircle2,
    label: 'Complete',
    color: 'var(--success)',
    bg: 'color-mix(in srgb, var(--success) 18%, transparent)',
  },
  partial: {
    icon: AlertTriangle,
    label: 'Partially complete',
    color: 'var(--warning)',
    bg: 'color-mix(in srgb, var(--warning) 18%, transparent)',
  },
  blocked: {
    icon: CircleSlash2,
    label: 'Blocked',
    color: 'var(--danger)',
    bg: 'color-mix(in srgb, var(--danger) 18%, transparent)',
  },
}

const CSS = `
.task-signal-wrap {
  position: fixed;
  inset: 0;
  z-index: 5000;
  display: grid;
  place-items: center;
  pointer-events: none;
}
.task-signal {
  width: min(340px, calc(100vw - 48px));
  display: grid;
  justify-items: center;
  gap: 0.75rem;
  padding: 1.35rem 1.25rem 1.2rem;
  border: 1px solid rgba(255,255,255,0.14);
  border-radius: 14px;
  background: rgba(12, 18, 32, 0.88);
  box-shadow: 0 24px 80px rgba(0,0,0,0.42), 0 0 80px var(--task-signal-glow);
  backdrop-filter: blur(18px);
  animation: taskSignalIn 360ms cubic-bezier(0.2, 1.2, 0.2, 1), taskSignalOut 320ms ease 1750ms forwards;
}
.task-signal-icon {
  position: relative;
  width: 84px;
  height: 84px;
  display: grid;
  place-items: center;
  border-radius: 50%;
  color: var(--task-signal-color);
  background: var(--task-signal-bg);
}
.task-signal-icon::before,
.task-signal-icon::after {
  content: "";
  position: absolute;
  inset: -8px;
  border-radius: inherit;
  border: 1px solid var(--task-signal-color);
  opacity: 0;
  animation: taskSignalRing 900ms ease-out forwards;
}
.task-signal-icon::after {
  animation-delay: 130ms;
}
.task-signal-icon svg {
  width: 46px;
  height: 46px;
  stroke-width: 2.2;
  animation: taskSignalPop 420ms cubic-bezier(0.2, 1.4, 0.2, 1);
}
.task-signal-title {
  font-size: 1.05rem;
  font-weight: 700;
  color: var(--text);
  text-align: center;
}
.task-signal-summary {
  max-width: 28ch;
  color: var(--text-secondary);
  font-size: 0.9rem;
  line-height: 1.4;
  text-align: center;
}
@keyframes taskSignalIn {
  from { opacity: 0; transform: translateY(14px) scale(0.94); }
  to { opacity: 1; transform: translateY(0) scale(1); }
}
@keyframes taskSignalOut {
  to { opacity: 0; transform: translateY(-10px) scale(0.98); }
}
@keyframes taskSignalPop {
  0% { transform: scale(0.72) rotate(-8deg); opacity: 0; }
  70% { transform: scale(1.08) rotate(2deg); opacity: 1; }
  100% { transform: scale(1) rotate(0); opacity: 1; }
}
@keyframes taskSignalRing {
  0% { transform: scale(0.72); opacity: 0.52; }
  100% { transform: scale(1.42); opacity: 0; }
}
@media (prefers-reduced-motion: reduce) {
  .task-signal,
  .task-signal-icon,
  .task-signal-icon::before,
  .task-signal-icon::after,
  .task-signal-icon svg {
    animation: none;
  }
}
`

const inject = createCSSInjector(CSS)

export default function TaskSignal({ signal }) {
  inject()
  if (!signal) return null

  const outcome = CONFIG[signal.outcome] ? signal.outcome : 'success'
  const config = CONFIG[outcome]
  const Icon = config.icon
  const summary = String(signal.summary || signal.notes || '').trim()

  return (
    <div className="task-signal-wrap" aria-live="polite">
      <div
        className={`task-signal ${outcome}`}
        style={{
          '--task-signal-color': config.color,
          '--task-signal-bg': config.bg,
          '--task-signal-glow': config.bg,
        }}
      >
        <div className="task-signal-icon">
          <Icon />
        </div>
        <div className="task-signal-title">{config.label}</div>
        {summary && <div className="task-signal-summary">{summary}</div>}
      </div>
    </div>
  )
}
