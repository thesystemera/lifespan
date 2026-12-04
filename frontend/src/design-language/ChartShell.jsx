import { ResponsiveContainer } from 'recharts'
import { createCSSInjector, CHART, CHART_TOOLTIP_STYLE } from './theme'
import { ANIM, initMotion } from './motion'
import { timeAxisProps } from '../utils/chartMath'

const CSS = `
.chart-section{margin-top:2rem}
.chart-section:first-child{margin-top:0}
.chart-section-header{display:flex;align-items:center;justify-content:space-between;gap:.75rem;margin-bottom:.6rem;flex-wrap:wrap}
.chart-section-title{font-size:.85rem;font-weight:600;color:var(--text)}
.chart-section-controls{display:flex;align-items:center;justify-content:flex-end;gap:.4rem;flex-wrap:wrap}
.chart-viewport{--chart-height:240px;width:100%;height:var(--chart-height);position:relative;animation:${ANIM.fadeIn} .45s ease both}
@media (prefers-reduced-motion:reduce){.chart-viewport{animation:none}}
.chart-stale-hint{font-size:.66rem;font-style:italic;font-weight:400;color:var(--text-muted);white-space:nowrap;text-transform:none;letter-spacing:0}
.chart-viewport.tall{--chart-height:300px}
.chart-viewport.xl{--chart-height:380px}
.chart-viewport.bleed{margin:0 -.5rem;width:calc(100% + 1rem)}
.chart-card{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);padding:1rem;position:relative}
.chart-card-title{font-size:.85rem;font-weight:600;color:var(--text);margin:0 4.25rem .5rem 0}
.chart-card-actions{position:absolute;top:.55rem;right:.55rem;z-index:3}
.chart-card-close{position:static;opacity:.65}
.chart-card-close:hover{opacity:1}
.chart-legend{display:flex;flex-wrap:wrap;gap:.75rem;margin-top:.5rem;font-size:.75rem;color:var(--text-muted)}
.chart-legend-item{display:flex;align-items:center;gap:.35rem;min-width:0}
.chart-legend-dot{width:8px;height:8px;border-radius:50%;display:inline-block;flex:0 0 auto}
.chart-legend-label{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.chart-legend-meta{color:var(--text-muted);font-size:.68rem;opacity:.7;white-space:nowrap}
.chart-annotations{display:flex;flex-wrap:wrap;gap:.5rem;margin-top:.5rem;font-size:.72rem;color:var(--accent)}
.chart-annotation{display:flex;align-items:center;gap:.3rem;min-width:0}
.chart-annotation-marker{width:6px;height:6px;border-radius:50%;background:currentColor;display:inline-block;flex:0 0 auto}
@media(max-width:768px){.chart-viewport{--chart-height:200px}.chart-viewport.tall{--chart-height:260px}.chart-viewport.xl{--chart-height:320px}.chart-section-header{align-items:flex-start}.chart-section-controls{justify-content:flex-start}}
`

const inject = createCSSInjector(CSS)

function classes(...items) {
  return items.filter(Boolean).join(' ')
}

function chartHeightStyle(height, style) {
  if (!height) return style
  const value = typeof height === 'number' ? `${height}px` : height
  return { ...style, '--chart-height': value }
}

export function ChartSection({ title, controls, children, className = '' }) {
  inject()
  return (
    <section className={classes('chart-section', className)}>
      <div className="chart-section-header">
        <span className="chart-section-title">{title}</span>
        {controls && <div className="chart-section-controls">{controls}</div>}
      </div>
      {children}
    </section>
  )
}

export function ChartViewport({ children, height, tall = false, size = '', bleed = false, className = '', style }) {
  inject()
  initMotion()
  const sizeClass = size && size !== 'md' ? size : ''
  return (
    <div
      className={classes('chart-viewport', tall && 'tall', sizeClass, bleed && 'bleed', className)}
      style={chartHeightStyle(height, style)}
    >
      <ResponsiveContainer width="100%" height="100%">
        {children}
      </ResponsiveContainer>
    </div>
  )
}

export function StaleDataHint({ lastDate, thresholdDays = 7 }) {
  inject()
  if (!lastDate) return null
  const last = new Date(lastDate)
  if (Number.isNaN(last.getTime())) return null
  if (Date.now() - last.getTime() < thresholdDays * 86400000) return null
  return (
    <span className="chart-stale-hint">
      data ends {last.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })}
    </span>
  )
}

function YearAwareTick({ x, y, payload, fmt }) {
  const label = fmt ? fmt(payload.value) : payload.value
  const isYear = /\d{4}/.test(String(label))
  return (
    <text
      x={x}
      y={y}
      dy={14}
      textAnchor="middle"
      fontSize={isYear ? 12 : 11}
      fontWeight={isYear ? 700 : 600}
      fill={isYear ? 'var(--text)' : CHART.tickFill}
    >
      {label}
    </text>
  )
}

export function timeXAxisProps(data, opts) {
  const { tickFormatter, ...rest } = timeAxisProps(data, opts)
  return {
    ...rest,
    tick: (props) => <YearAwareTick {...props} fmt={tickFormatter} />,
  }
}

export function chartTooltipProps({ contentStyle, ...props } = {}) {
  return {
    contentStyle: { ...CHART_TOOLTIP_STYLE, ...(contentStyle || {}) },
    ...props,
  }
}

export function ChartCardShell({ title, actions, children, className = '' }) {
  inject()
  return (
    <div className={classes('chart-card', className)}>
      {actions && <div className="chart-card-actions">{actions}</div>}
      {title && <h4 className="chart-card-title">{title}</h4>}
      {children}
    </div>
  )
}

export function ChartLegend({ items = [] }) {
  inject()
  if (!items.length) return null
  return (
    <div className="chart-legend">
      {items.map((item) => {
        const Icon = item.icon
        return (
          <span key={item.key || item.label} className="chart-legend-item">
            {Icon
              ? <Icon size={12} strokeWidth={2.25} style={{ color: item.color, flex: '0 0 auto' }} />
              : <span className="chart-legend-dot" style={{ background: item.color }} />}
            <span className="chart-legend-label">{item.label}</span>
            {item.meta && <span className="chart-legend-meta">{item.meta}</span>}
          </span>
        )
      })}
    </div>
  )
}

export function ChartAnnotations({ annotations = [] }) {
  inject()
  if (!annotations.length) return null
  return (
    <div className="chart-annotations">
      {annotations.map((annotation, index) => (
        <span key={`${annotation.date || index}-${annotation.label || ''}`} className="chart-annotation">
          <span className="chart-annotation-marker" />
          {annotation.date}: {annotation.label}
        </span>
      ))}
    </div>
  )
}

export default ChartSection
