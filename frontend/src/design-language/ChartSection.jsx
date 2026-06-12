import { createCSSInjector } from './theme'

const CSS = `
.chart-section{margin-top:2rem}
.chart-section:first-child{margin-top:0}
.chart-section-header{display:flex;align-items:center;justify-content:space-between;margin-bottom:0.6rem}
.chart-section-title{font-size:0.85rem;font-weight:600;color:var(--text-primary)}
`

const inject = createCSSInjector(CSS)

export default function ChartSection({ title, controls, children, className = '' }) {
  inject()
  return (
    <div className={`chart-section ${className}`}>
      <div className="chart-section-header">
        <span className="chart-section-title">{title}</span>
        {controls}
      </div>
      {children}
    </div>
  )
}
