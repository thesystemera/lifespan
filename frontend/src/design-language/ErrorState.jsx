import { createCSSInjector } from './theme'

const CSS = `
.error-state{display:flex;align-items:center;justify-content:space-between;gap:.75rem;flex-wrap:wrap}
.error-state-content{min-width:0}
.error-state-action{margin-left:auto}
@media(max-width:560px){.error-state{align-items:flex-start}.error-state-action{margin-left:0;width:100%}}
`

const inject = createCSSInjector(CSS)

export default function ErrorState({ children, style, actionLabel, onAction }) {
  inject()
  return (
    <div className="alert alert-error error-state" style={style}>
      <div className="error-state-content">{children}</div>
      {actionLabel && onAction && (
        <button type="button" className="btn-secondary btn-small error-state-action" onClick={onAction}>
          {actionLabel}
        </button>
      )}
    </div>
  )
}
