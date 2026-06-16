import { createCSSInjector, getCategoryColor } from './theme'
import { initMotion } from './motion'

const CSS = `
.signal-badge{--resolved-signal-color:var(--signal-color,var(--signal-tone-color,var(--text-secondary)));display:inline-flex;align-items:center;gap:.25rem;min-width:0;max-width:100%;width:fit-content;border:1px solid color-mix(in srgb,var(--resolved-signal-color) 34%,transparent);border-radius:999px;background:color-mix(in srgb,var(--resolved-signal-color) 14%,transparent);color:color-mix(in srgb,var(--resolved-signal-color) 88%,white);padding:.16rem .48rem;font-size:.7rem;font-weight:700;line-height:1.25;vertical-align:middle}
.signal-badge-content{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.signal-badge svg{flex-shrink:0}
.signal-badge.size-sm{font-size:.65rem;padding:.12rem .38rem;gap:.2rem}
.signal-badge.size-lg{font-size:.78rem;padding:.22rem .62rem}
.signal-badge[data-tone="meta"]{--signal-tone-color:var(--text-secondary)}
.signal-badge[data-tone="muted"]{--signal-tone-color:var(--text-muted)}
.signal-badge[data-tone="info"]{--signal-tone-color:var(--accent)}
.signal-badge[data-tone="value"]{--signal-tone-color:var(--accent)}
.signal-badge[data-tone="success"],.signal-badge[data-tone="review-high"]{--signal-tone-color:var(--success)}
.signal-badge[data-tone="warning"],.signal-badge[data-tone="review-mid"]{--signal-tone-color:var(--warning)}
.signal-badge[data-tone="danger"],.signal-badge[data-tone="warn"]{--signal-tone-color:var(--danger)}
.signal-badge[data-tone="review-low"]{--signal-tone-color:var(--warning)}
.signal-badge[data-variant="rating"],.signal-badge[data-variant="status"]{text-transform:uppercase;letter-spacing:.03em}
.signal-badge[data-source="autocomplete"]{background:transparent;border-style:dashed;color:var(--resolved-signal-color)}
.signal-badge[data-state="loading"]{animation:ls-pulse 1.5s ease infinite}
button.signal-badge{font:inherit;cursor:pointer}
.signal-badge[data-active="true"]{border-color:var(--resolved-signal-color);background:color-mix(in srgb,var(--resolved-signal-color) 22%,transparent);color:var(--resolved-signal-color)}
`

const inject = createCSSInjector(CSS)

export default function SignalBadge({
  tone = 'meta',
  variant = '',
  category = '',
  color = '',
  source = '',
  state = '',
  icon,
  size = 'md',
  as,
  active = false,
  className = '',
  style,
  children,
  ...rest
}) {
  inject()
  initMotion()
  const Component = as || (rest.onClick ? 'button' : 'span')
  const Icon = icon
  const resolvedColor = color || (category ? getCategoryColor(category) : '')
  const badgeStyle = resolvedColor ? { '--signal-color': resolvedColor, ...(style || {}) } : style
  return (
    <Component
      className={`signal-badge size-${size} ${className}`.trim()}
      data-tone={tone}
      data-variant={variant || undefined}
      data-source={source || undefined}
      data-state={state || undefined}
      data-active={active ? 'true' : undefined}
      style={badgeStyle}
      type={Component === 'button' ? 'button' : undefined}
      {...rest}
    >
      {Icon && <Icon size={size === 'sm' ? 11 : 12} />}
      <span className="signal-badge-content">{children}</span>
    </Component>
  )
}
