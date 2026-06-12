import {
  LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip,
  ResponsiveContainer, ReferenceLine,
} from 'recharts'
import { CHART, CHART_MARGIN, CHART_TICK, CHART_TOOLTIP_STYLE } from './theme'
import { CloseButton } from './BaseModal'

const CAT_COLORS = {
  heart: '#f472b6', sleep: '#a78bfa', activity: '#fbbf24',
  body: '#60a5fa', composite: '#5eead4',
}

export function getMetricColor(label) {
  const l = label.toLowerCase()
  if (l.includes('hr') || l.includes('heart') || l.includes('hrv')) return CAT_COLORS.heart
  if (l.includes('sleep')) return CAT_COLORS.sleep
  if (l.includes('step') || l.includes('active')) return CAT_COLORS.activity
  if (l.includes('bp') || l.includes('weight') || l.includes('spo2') || l.includes('bmi')) return CAT_COLORS.body
  return CAT_COLORS.composite
}

export default function ChartCard({ visual, className, onRemove, height = 220 }) {
  const { series = [], annotations = [] } = visual
  if (!series.length) return null

  const ranges = series.map((s) => {
    const vals = (s.data || []).map((p) => p.value)
    if (!vals.length) return { min: 0, max: 1 }
    const min = Math.min(...vals)
    const max = Math.max(...vals)
    const span = max - min || 1
    return { min, max, span }
  })

  const dateMap = {}
  series.forEach((s, si) => {
    const r = ranges[si]
    ;(s.data || []).forEach((pt) => {
      if (!dateMap[pt.date]) dateMap[pt.date] = { date: pt.date }
      dateMap[pt.date][`s${si}`] = Math.round(((pt.value - r.min) / r.span) * 100)
      dateMap[pt.date][`s${si}_raw`] = pt.value
    })
  })
  const merged = Object.values(dateMap).sort((a, b) => a.date.localeCompare(b.date))

  const cardClass = className || 'sp-chart-card'

  return (
    <div className={cardClass}>
      {onRemove && <CloseButton className="sp-card-close" onClick={onRemove} />}
      <h4 className="sp-chart-title">{visual.title}</h4>
      <div className="sp-chart-wrap">
        <ResponsiveContainer width="100%" height={height}>
          <LineChart data={merged} margin={CHART_MARGIN}>
            <CartesianGrid stroke={CHART.gridStroke} strokeDasharray="3 3" />
            <XAxis
              dataKey="date"
              tick={CHART_TICK}
              tickFormatter={(d) => {
                const dt = new Date(d)
                return dt.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
              }}
              interval="preserveStartEnd"
              minTickGap={40}
            />
            <YAxis
              tick={CHART_TICK}
              width={40}
              domain={[0, 100]}
              tickFormatter={(v) => `${v}%`}
            />
            <Tooltip
              contentStyle={CHART_TOOLTIP_STYLE}
              labelFormatter={(d) => new Date(d).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })}
              formatter={(value, name, props) => {
                const rawKey = `${props.dataKey}_raw`
                const raw = props.payload[rawKey]
                if (raw != null) return [raw, name]
                return [value, name]
              }}
            />
            {series.map((s, si) => (
              <Line
                key={si}
                type="monotone"
                dataKey={`s${si}`}
                name={s.label}
                stroke={s.color || getMetricColor(s.label)}
                strokeWidth={2}
                dot={false}
                activeDot={{ r: 4, strokeWidth: 0 }}
                connectNulls
              />
            ))}
            {annotations.map((a, i) => (
              <ReferenceLine
                key={i}
                x={a.date}
                stroke="var(--accent)"
                strokeDasharray="4 4"
                strokeWidth={1}
                label={{
                  value: a.label,
                  position: 'top',
                  fill: 'var(--accent)',
                  fontSize: 10,
                }}
              />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </div>
      <div className="sp-legend">
        {series.map((s, i) => (
          <span key={i} className="sp-legend-item">
            <span className="sp-legend-dot" style={{ background: s.color || getMetricColor(s.label) }} />
            {s.label}
            <span className="sp-legend-range">({ranges[i].min.toLocaleString()}–{ranges[i].max.toLocaleString()})</span>
          </span>
        ))}
      </div>
      {annotations.length > 0 && (
        <div className="sp-annotations">
          {annotations.map((a, i) => (
            <span key={i} className="sp-anno">
              <span className="sp-anno-marker" />
              {a.date}: {a.label}
            </span>
          ))}
        </div>
      )}
    </div>
  )
}
