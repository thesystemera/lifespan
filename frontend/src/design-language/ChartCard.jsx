import {
  LineChart, Line, XAxis, YAxis, CartesianGrid, ReferenceLine, Tooltip,
} from 'recharts'
import { CHART, CHART_MARGIN, CHART_TICK, getCategoryColor } from './theme'
import { CloseButton } from './BaseModal'
import {
  ChartAnnotations, ChartCardShell, ChartLegend, chartTooltipProps, ChartViewport, StaleDataHint,
} from './ChartShell'

export function getMetricColor(label) {
  const l = String(label || '').toLowerCase()
  if (l.includes('hr') || l.includes('heart') || l.includes('hrv')) return getCategoryColor('heart')
  if (l.includes('sleep')) return getCategoryColor('sleep')
  if (l.includes('step') || l.includes('active')) return getCategoryColor('activity')
  if (l.includes('bp') || l.includes('weight') || l.includes('spo2') || l.includes('bmi')) return getCategoryColor('body')
  return getCategoryColor('metrics')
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

  return (
    <ChartCardShell
      title={visual.title}
      className={className}
      actions={onRemove && <CloseButton className="chart-card-close" onClick={onRemove} />}
    >
      <ChartViewport height={height} bleed>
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
            {...chartTooltipProps({
              labelFormatter: (d) => new Date(d).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' }),
              formatter: (value, name, props) => {
                const rawKey = `${props.dataKey}_raw`
                const raw = props.payload[rawKey]
                if (raw != null) return [raw, name]
                return [value, name]
              },
            })}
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
      </ChartViewport>
      <ChartLegend
        items={series.map((s, i) => ({
          key: s.label || i,
          label: s.label,
          color: s.color || getMetricColor(s.label),
          meta: `(${ranges[i].min.toLocaleString()}-${ranges[i].max.toLocaleString()})`,
        }))}
      />
      <StaleDataHint lastDate={merged[merged.length - 1]?.date} />
      <ChartAnnotations annotations={annotations} />
    </ChartCardShell>
  )
}
