import { useEffect, useState, useMemo, useCallback, useRef } from 'react'
import {
  LineChart, Line, XAxis, YAxis,
  CartesianGrid, Customized, ReferenceLine, Tooltip,
} from 'recharts'
import { CalendarDays, Gauge, Spline, Zap } from 'lucide-react'
import { logger } from '../services/logger'
import api, { extractApiError } from '../services/api'
import { useDataVersion } from '../context/ProcessingContext'
import { getCategoryIcon, getCategoryColor, getCategory, CHART, CHART_MARGIN, CHART_TICK, CORRELATION_COLORS, SMOOTH_OPTIONS, DATE_RANGE_OPTIONS, VALENCE_COLORS } from '../design-language/theme'
import StepSelector from '../design-language/StepSelector'
import ChartSection, { chartTooltipProps, ChartViewport, timeXAxisProps } from '../design-language/ChartShell'
import ToggleLegend from '../design-language/ToggleLegend'
import PageShell from '../components/PageShell'
import LoadingState from '../design-language/LoadingState'
import EmptyState from '../design-language/EmptyState'
import ErrorState from '../design-language/ErrorState'



function shade(hex, amt) {
  const h = (hex || '#888888').replace('#', '')
  let r = parseInt(h.slice(0, 2), 16)
  let g = parseInt(h.slice(2, 4), 16)
  let b = parseInt(h.slice(4, 6), 16)
  if (amt >= 0) {
    r += (255 - r) * amt; g += (255 - g) * amt; b += (255 - b) * amt
  } else {
    const k = 1 + amt; r *= k; g *= k; b *= k
  }
  const hx = (v) => Math.max(0, Math.min(255, Math.round(v))).toString(16).padStart(2, '0')
  return `#${hx(r)}${hx(g)}${hx(b)}`
}

function anomalyChartLabel(a) {
  const details = a?.flag_details?.length
    ? a.flag_details
    : (a?.flags || []).map((f) => ({ key: f }))
  if (!details.length) return ''
  const arrow = (m) => (m === 'rise' ? '↑' : m === 'decline' ? '↓' : '')
  const first = details[0]
  const label = first.label || (first.key || '').replace(/_/g, ' ')
  const extra = details.length > 1 ? ` +${details.length - 1}` : ''
  return `${label} ${arrow(first.movement)}${extra}`.trim()
}


export default function HealthCorrelation({ embedded, onDocumentClick }) {
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(true)
  const [days, setDays] = useState(365)
  const [smooth, setSmooth] = useState(30)
  const [toggled, setToggled] = useState({})
  const [timeline, setTimeline] = useState(null)
  const [docToggles, setDocToggles] = useState({})
  const [hoveredCluster, setHoveredCluster] = useState(null)
  const [error, setError] = useState('')
  const [anomalies, setAnomalies] = useState(null)
  const [showAnomaly, setShowAnomaly] = useState(false)
  const [openCats, setOpenCats] = useState({})
  const correlationVersion = useDataVersion(['metrics', 'documents', 'correlation', 'norms'])
  const loadRequest = useRef(0)

  const load = useCallback(async () => {
    const requestId = ++loadRequest.current
    setLoading(true)
    setError('')
    try {
      const [corrRes, tlRes, anomRes] = await Promise.all([
        api.get('/health/metrics/correlation', { params: { days, smooth } }),
        api.get('/documents/timeline', { params: { days } }),
        api.get('/health/metrics/anomalies', { params: { days } }),
      ])
      if (requestId !== loadRequest.current) return
      const d = corrRes.data
      setData(d)
      const allTypes = Object.keys(d.metrics || {})
      setToggled((prev) => {
        const next = { ...prev }
        allTypes.forEach((t) => { if (!(t in next)) next[t] = true })
        return next
      })

      const tl = tlRes.data
      setTimeline(tl)
      setAnomalies(anomRes?.data || null)
      if (anomRes?.data?.timeline?.length) setShowAnomaly(true)
      const cats = new Set(tl.events?.map((e) => e.category) || [])
      setDocToggles((prev) => {
        const next = {}
        cats.forEach((c) => { next[c] = prev[c] ?? true })
        return next
      })
    } catch (err) {
      if (requestId !== loadRequest.current) return
      logger.error('Failed to load correlation data', err)
      setData(null)
      setTimeline(null)
      setError(extractApiError(err, 'Failed to load correlation data.'))
    } finally {
      if (requestId === loadRequest.current) setLoading(false)
    }
  }, [days, smooth])

  useEffect(() => { load() }, [load, correlationVersion])

  const chartData = useMemo(() => {
    if (!data) return []
    const dateMap = {}

    const visible = Object.entries(data.metrics || {}).filter(
      ([mt]) => toggled[mt],
    )
    const hasScoreData = visible.some(
      ([, info]) => info.daily?.some((p) => p.score != null),
    )

    visible.forEach(([mt, info]) => {
      (info.daily || []).forEach((pt) => {
        if (!dateMap[pt.date]) dateMap[pt.date] = { date: pt.date }
        dateMap[pt.date][mt] = pt.normalized
      })
    })

    if (hasScoreData) {
      const scoreSeries = visible.map(([, info]) => ({
        weight: info.weight ?? 1,
        byDate: new Map((info.daily || []).map((p) => [p.date, p])),
      }))
      const rawComposite = []
      Object.keys(dateMap).sort().forEach((d) => {
        let weightedSum = 0
        let totalWeight = 0
        scoreSeries.forEach(({ weight, byDate }) => {
          const pt = byDate.get(d)
          if (pt?.score != null) {
            weightedSum += pt.score * weight
            totalWeight += weight
          }
        })
        if (totalWeight > 0) {
          rawComposite.push({ date: d, val: weightedSum / totalWeight })
        }
      })

      const window = smooth
      if (window > 1 && rawComposite.length >= window) {
        const multiplier = 2 / (window + 1)
        let ema = rawComposite[0].val
        const smoothed = [{ date: rawComposite[0].date, val: Math.round(ema * 10) / 10 }]
        for (let i = 1; i < rawComposite.length; i++) {
          ema = (rawComposite[i].val - ema) * multiplier + ema
          smoothed.push({ date: rawComposite[i].date, val: Math.round(ema * 10) / 10 })
        }
        smoothed.forEach((s) => { dateMap[s.date]._composite = s.val })
      } else {
        rawComposite.forEach((s) => { dateMap[s.date]._composite = Math.round(s.val * 10) / 10 })
      }
    } else {
      (data.composite || []).forEach((pt) => {
        if (!dateMap[pt.date]) dateMap[pt.date] = { date: pt.date }
        dateMap[pt.date]._composite = pt.score
      })
    }

    if (showAnomaly && anomalies?.timeline?.length) {
      const dists = anomalies.timeline.map((p) => p.distance)
      const dMin = Math.min(...dists)
      const dMax = Math.max(...dists)
      const dSpan = dMax - dMin || 1
      anomalies.timeline.forEach((pt) => {
        if (!dateMap[pt.date]) dateMap[pt.date] = { date: pt.date }
        dateMap[pt.date]._anomaly = Math.round(((pt.distance - dMin) / dSpan) * 100)
      })
    }

    return Object.values(dateMap).sort((a, b) => String(a.date).localeCompare(String(b.date)))
  }, [data, toggled, smooth, showAnomaly, anomalies])

  const xAxisProps = useMemo(() => timeXAxisProps(chartData), [chartData])


  const metricTypes = useMemo(
    () => Object.keys(data?.metrics || {}),
    [data],
  )

  const seriesColors = useMemo(() => {
    if (!data?.metrics) return {}
    const groups = {}
    metricTypes.forEach((mt) => {
      const cat = data.metrics[mt]?.category || 'body'
      if (!groups[cat]) groups[cat] = []
      groups[cat].push(mt)
    })
    const out = {}
    Object.entries(groups).forEach(([cat, list]) => {
      const base = getCategory(cat).color
      const n = list.length
      list.forEach((mt, i) => {
        const offset = n > 1 ? ((i / (n - 1)) - 0.5) * 0.85 : 0
        out[mt] = shade(base, offset)
      })
    })
    return out
  }, [data, metricTypes])

  const rugClusters = useMemo(() => {
    if (!timeline?.events?.length) return []
    const grouped = {}
    timeline.events.forEach((e) => {
      if (!docToggles[e.category]) return
      const d = e.date
      if (!grouped[d]) grouped[d] = []
      grouped[d].push(e)
    })
    return Object.entries(grouped)
      .map(([date, events]) => ({ date, events }))
      .sort((a, b) => a.date.localeCompare(b.date))
  }, [timeline, docToggles])

  const docCategories = useMemo(() => {
    const cats = new Set(timeline?.events?.map((e) => e.category) || [])
    return [...cats].sort()
  }, [timeline])

  const content = (
    <>
      {loading ? (
        <LoadingState>Loading correlation data...</LoadingState>
      ) : error ? (
        <ErrorState actionLabel="Retry" onAction={() => { setError(''); load(); }}>
          <p><strong>Could not load correlation data</strong></p>
          <p>{error}</p>
        </ErrorState>
      ) : !data || metricTypes.length === 0 ? (
        <EmptyState>
          <p>Not enough daily data yet. Upload wearable exports or add metrics to see correlations.</p>
        </EmptyState>
      ) : (
        <ChartSection
          title="Correlation"
          controls={<>
            <StepSelector options={DATE_RANGE_OPTIONS} value={days} onChange={setDays} icon={CalendarDays} />
            <StepSelector options={SMOOTH_OPTIONS} value={smooth} onChange={setSmooth} icon={Spline} />
          </>}
        >
          <div>
          <div style={{ position: 'relative' }}>
            <ChartViewport size="xl">
              <LineChart
                data={chartData}
                margin={{ ...CHART_MARGIN, top: 24, bottom: 0 }}
                onMouseLeave={() => setHoveredCluster(null)}
              >
                <CartesianGrid strokeDasharray="3 3" stroke={CHART.gridStroke} />
                <XAxis
                  dataKey="date"
                  {...xAxisProps}
                />
                <YAxis
                  domain={[0, 100]}
                  tick={CHART_TICK}
                  width={36}
                />
                <Tooltip
                  {...chartTooltipProps({
                    formatter: (value, name) => {
                      if (name === 'Lifespan Score') return [`${Number(value).toFixed(1)}`, name]
                      return [`${Number(value).toFixed(1)}`, data?.metrics?.[name]?.label || name]
                    },
                  })}
                />

                <Line
                  type="monotone"
                  dataKey="_composite"
                  name="Lifespan Score"
                  stroke={CORRELATION_COLORS.score}
                  strokeWidth={3}
                  dot={false}
                  connectNulls
                />

                {showAnomaly && anomalies?.timeline?.length > 0 && (
                  <Line
                    type="monotone"
                    dataKey="_anomaly"
                    name="Pattern Shift"
                    stroke={CORRELATION_COLORS.anomaly}
                    strokeWidth={3}
                    dot={false}
                    connectNulls
                  />
                )}

                {metricTypes.filter((mt) => toggled[mt]).map((mt) => (
                  <Line
                    key={mt}
                    type="monotone"
                    dataKey={mt}
                    name={mt}
                    stroke={seriesColors[mt] || getCategory(data?.metrics?.[mt]?.category || mt).color}
                    strokeWidth={1}
                    strokeOpacity={0.35}
                    dot={false}
                    connectNulls
                  />
                ))}

                {showAnomaly && anomalies?.anomalies?.map((a) => {
                  const color = VALENCE_COLORS[a.valence] || VALENCE_COLORS.neutral
                  const text = anomalyChartLabel(a)
                  return (
                    <ReferenceLine
                      key={a.week_start}
                      x={a.week_start}
                      stroke={color}
                      strokeWidth={1}
                      strokeOpacity={0.45}
                      strokeDasharray="3 3"
                      label={text ? (props) => {
                        const { x, y } = props.viewBox
                        const lx = x + 3
                        const ly = y + 6
                        return (
                          <text
                            x={lx}
                            y={ly}
                            fill={color}
                            fontSize={9}
                            textAnchor="start"
                            transform={`rotate(90, ${lx}, ${ly})`}
                          >
                            {text}
                          </text>
                        )
                      } : undefined}
                    />
                  )
                })}

                <Customized component={({ xAxisMap: _xAxisMap, offset, width }) => {
                  if (!width || !rugClusters.length) return null

                  const dates = chartData.map((d) => d.date).sort()
                  const firstTs = new Date(dates[0]).getTime()
                  const lastTs = new Date(dates[dates.length - 1]).getTime()
                  const rangeMs = lastTs - firstTs || 1
                  const plotW = width - offset.left - offset.right

                  const toX = (dateStr) => {
                    const ts = new Date(dateStr).getTime()
                    const frac = (ts - firstTs) / rangeMs
                    return offset.left + frac * plotW
                  }

                  return (
                    <g>
                      {rugClusters.map(({ date, events }) => {
                        const plotX = toX(date)
                        if (isNaN(plotX)) return null

                        const svgX = plotX
                        const maxIcons = 4
                        const display = events.slice(0, maxIcons)
                        const overflow = events.length - maxIcons
                        const iconSize = 10
                        const dotY = offset.top - 10

                        return (
                          <g
                            key={date}
                            className="rug-cluster"
                            style={{ cursor: 'pointer' }}
                            onMouseEnter={() => setHoveredCluster({ date, events, x: svgX, y: dotY })}
                            onMouseLeave={() => setHoveredCluster(null)}
                            onClick={() => onDocumentClick?.(events[0].id)}
                          >
                            <rect
                              x={plotX - 10}
                              y={dotY - 10}
                              width={20}
                              height={20}
                              fill="transparent"
                            />
                            {display.map((e, i) => {
                              const CIcon = getCategoryIcon(e.category)
                              const color = getCategoryColor(e.category)
                              const xOff = i * 7 - (display.length - 1) * 3.5
                              const cx = plotX + xOff
                              const cy = dotY - (i % 2) * 5
                              return (
                                <CIcon
                                  key={e.id}
                                  size={iconSize}
                                  x={cx - iconSize / 2}
                                  y={cy - iconSize / 2}
                                  color={color}
                                  strokeWidth={2.5}
                                />
                              )
                            })}
                            {overflow > 0 && (
                              <text
                                x={plotX + 9}
                                y={dotY - 4}
                                fontSize={8}
                                fill={CHART.tickFill}
                              >
                                +{overflow}
                              </text>
                            )}
                          </g>
                        )
                      })}
                    </g>
                  )
                }} />
              </LineChart>
            </ChartViewport>

            {hoveredCluster && (
              <div
                className="rug-tooltip"
                style={{
                  left: Math.max(4, hoveredCluster.x - 100),
                  top: 4,
                }}
              >
                <div className="rug-tooltip-date">
                  {new Date(hoveredCluster.date + 'T00:00:00').toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric' })}
                </div>
                {hoveredCluster.events.slice(0, 8).map((e) => (
                  <div key={e.id} className="rug-tooltip-row">
                    {(() => { const CIcon = getCategoryIcon(e.category); return <span className="rug-tooltip-icon"><CIcon size={12} /></span> })()}
                    <div className="rug-tooltip-body">
                      <div className="rug-tooltip-cat">{e.title}</div>
                      {e.detail && <div className="rug-tooltip-detail">{e.detail}</div>}
                    </div>
                  </div>
                ))}
                {hoveredCluster.events.length > 8 && (
                  <div className="rug-tooltip-row" style={{ opacity: 0.5 }}>
                    +{hoveredCluster.events.length - 8} more events
                  </div>
                )}
              </div>
            )}
          </div>

          <ToggleLegend items={[
            { key: 'score', icon: Gauge, label: 'Score', tooltip: 'Lifespan Score — weighted composite of all visible metrics (0–100)', color: CORRELATION_COLORS.score, checked: true, onChange: () => {} },
            ...(anomalies?.ready ? [{
              key: 'anomaly',
              icon: Zap,
              label: 'Pattern Shift',
              tooltip: 'Pattern Shift — detects weeks where your metrics deviate from your personal baseline',
              color: CORRELATION_COLORS.anomaly,
              checked: showAnomaly,
              onChange: (v) => setShowAnomaly(v),
            }] : []),
          ]} />

          <ToggleLegend items={(() => {
            const grouped = {}
            metricTypes.forEach((mt) => {
              const cat = data?.metrics?.[mt]?.category || 'body'
              if (!grouped[cat]) grouped[cat] = []
              grouped[cat].push(mt)
            })
            const out = []
            Object.keys(grouped).forEach((cat) => {
              const catMeta = getCategory(cat)
              const list = grouped[cat]
              const anyChecked = list.some((mt) => toggled[mt])
              const isOpen = !!openCats[cat]
              out.push({
                key: `g-${cat}`,
                icon: catMeta.icon,
                label: catMeta.label,
                color: catMeta.color,
                checked: anyChecked,
                onChange: () => {
                  const target = !anyChecked
                  const next = {}
                  list.forEach((mt) => { next[mt] = target })
                  setToggled((p) => ({ ...p, ...next }))
                },
                tooltip: `${catMeta.label} · ${list.length} series`,
                expandable: true,
                expanded: isOpen,
                onExpand: () => setOpenCats((p) => ({ ...p, [cat]: !p[cat] })),
              })
              if (isOpen) {
                list.forEach((mt) => {
                  out.push({
                    key: `i-${mt}`,
                    icon: catMeta.icon,
                    label: data?.metrics?.[mt]?.label || mt,
                    color: seriesColors[mt] || catMeta.color,
                    checked: toggled[mt] || false,
                    onChange: (v) => setToggled((p) => ({ ...p, [mt]: v })),
                    tooltip: `${data?.metrics?.[mt]?.label || mt} · ${catMeta.label}`,
                    enter: true,
                  })
                })
              }
            })
            return out
          })()} />

          {docCategories.length > 0 && (
            <ToggleLegend items={docCategories.map((cat) => {
              const CatIcon = getCategoryIcon(cat)
              const catMeta = getCategory(cat)
              return {
                key: cat,
                icon: CatIcon,
                tooltip: catMeta?.label || cat.replace(/_/g, ' '),
                color: getCategoryColor(cat),
                checked: docToggles[cat] || false,
                onChange: (v) => setDocToggles((p) => ({ ...p, [cat]: v })),
              }
            })} />
          )}
        </div>
        </ChartSection>
      )}
    </>
  )

  return (
    <PageShell embedded={embedded} pageClass="correlation">{content}</PageShell>
  )
}
