import { createCSSInjector } from './theme'
import SignalBadge from './SignalBadge'
import Tooltip from './Tooltip'

const CSS = `
.meta-strip{display:flex;align-items:center;gap:.35rem;flex-wrap:wrap;min-width:0}
.meta-strip.nowrap{flex-wrap:nowrap;overflow:hidden}
.meta-strip.tight{gap:.25rem}
.meta-strip.loose{gap:.5rem}
.meta-strip .signal-badge{flex-shrink:0}
`

const inject = createCSSInjector(CSS)

function itemContent(item) {
  if (item.content != null) return item.content
  if (item.children != null) return item.children
  return [item.label, item.value].filter(Boolean).join(' ')
}

export default function MetaStrip({ items, children, className = '', nowrap = false, gap = '', size = 'md', style }) {
  inject()
  const cls = ['meta-strip', nowrap ? 'nowrap' : '', gap, className].filter(Boolean).join(' ')
  if (!items) return <div className={cls} style={style}>{children}</div>
  return (
    <div className={cls} style={style}>
      {items.filter(Boolean).map((item, index) => {
        const key = item.key || item.label || item.value || index
        const badge = (
          <SignalBadge
            tone={item.tone || 'meta'}
            variant={item.variant || ''}
            category={item.category || ''}
            color={item.color || ''}
            source={item.source || ''}
            state={item.state || ''}
            icon={item.icon}
            size={item.size || size}
            active={!!item.active}
            onClick={item.onClick}
            aria-pressed={item.onClick ? !!item.active : undefined}
            title={item.title}
          >
            {itemContent(item)}
          </SignalBadge>
        )
        return item.tooltip ? <Tooltip key={key} content={item.tooltip}>{badge}</Tooltip> : <span key={key}>{badge}</span>
      })}
    </div>
  )
}
