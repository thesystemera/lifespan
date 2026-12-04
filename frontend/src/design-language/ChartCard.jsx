import { useMemo } from 'react'
import {
  LineChart, Line, XAxis, YAxis, CartesianGrid, ReferenceLine, Tooltip,
} from 'recharts'
import { CHART, CHART_MARGIN, CHART_TICK, getCategoryColor, getCategoryIcon } from './theme'
import { CloseButton } from './BaseModal'
import {
  ChartAnnotations, ChartCardShell, ChartLegend, chartTooltipProps, ChartViewport, StaleDataHint, timeXAxisProps,
} from './ChartShell'

const EMPTY = []
const Y_DOMAIN = [0, 100]
const ACTIVE_DOT = { r: 4, strokeWidth: 0 }
const percentTick = (v) => `${v}%`

const seriesColor = (s) => getCategoryColor(s.category)
const seriesIcon = (s) => getCategoryIcon(s.category)

const tooltipProps = chartTooltipProps({
  labelFormatter: (d) => new Date(d).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' }),
  formatter: (value, name, props) => {
    const raw = props.payload[`${props.dataKey}_raw`]
    if (raw != null) return [raw, name]
    return [value, name]
  },
})

function seriesRange(points) {
  let min = Infinity
  let max = -Infinity
  for (const p of points) {
    const v = p?.value
    if (typeof v !== 'number' || !Number.isFinite(v)) continue
    if (v < min) min = v
    if (v > max) max = v
  }
  if (min === Infinity) return { min: 0, max: 0, span: 1 }
  return { min, max, span: max - min || 1 }
}

function mergeSeries(series, ranges) {
  const dateMap = {}
  series.forEach((s, si) => {
    const r = ranges[si]
    ;(s.data || EMPTY).forEach((pt) => {
      if (typeof pt?.value !== 'number' || !Number.isFinite(pt.value)) return
      if (!dateMap[pt.date]) dateMap[pt.date] = { date: pt.date }
      dateMap[pt.date][`s${si}`] = Math.round(((pt.value - r.min) / r.span) * 100)
      dateMap[pt.date][`s${si}_raw`] = pt.value
    })
  })
  return Object.values(dateMap).sort((a, b) => String(a.date).localeCompare(String(b.date)))
}

export default function ChartCard({ visual, className, onRemove, height = 220 }) {
  const series = visual.series || EMPTY
  const annotations = visual.annotations || EMPTY

  const ranges = useMemo(() => series.map((s) => seriesRange(s.data || EMPTY)), [series])
  const merged = useMemo(() => mergeSeries(series, ranges), [series, ranges])
  const xAxisProps = useMemo(() => timeXAxisProps(merged), [merged])
  const legendItems = useMemo(() => series.map((s, i) => ({
    key: s.label || i,
    label: s.label,
    color: seriesColor(s),
    icon: seriesIcon(s),
    meta: `(${ranges[i].min.toLocaleString()}-${ranges[i].max.toLocaleString()})`,
  })), [series, ranges])

  if (!series.length) return null

  return (
    <ChartCardShell
      title={visual.title}
      className={className}
      actions={onRemove && <CloseButton className="chart-card-close" onClick={onRemove} />}
    >
      <ChartViewport height={height} bleed>
        <LineChart data={merged} margin={CHART_MARGIN}>
          <CartesianGrid stroke={CHART.gridStroke} strokeDasharray="3 3" />
          <XAxis dataKey="date" {...xAxisProps} />
          <YAxis
            tick={CHART_TICK}
            width={40}
            domain={Y_DOMAIN}
            tickFormatter={percentTick}
          />
          <Tooltip {...tooltipProps} />
          {series.map((s, si) => (
            <Line
              key={si}
              type="monotone"
              dataKey={`s${si}`}
              name={s.label}
              stroke={seriesColor(s)}
              strokeWidth={2}
              dot={false}
              activeDot={ACTIVE_DOT}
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
      <ChartLegend items={legendItems} />
      <StaleDataHint lastDate={merged[merged.length - 1]?.date} />
      <ChartAnnotations annotations={annotations} />
    </ChartCardShell>
  )
}
