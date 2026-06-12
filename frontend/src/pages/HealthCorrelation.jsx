import { useEffect, useState, useMemo, useCallback } from 'react'
import {
  ResponsiveContainer, LineChart, Line, XAxis, YAxis,
  CartesianGrid, Tooltip, Customized, ReferenceLine,
} from 'recharts'
import { Gauge, Zap } from 'lucide-react'
import { logger } from '../services/logger'
import api from '../services/api'
import { useDataVersion } from '../context/ProcessingContext'
import { getCategoryIcon, getCategoryColor, getCategory, CHART, CHART_MARGIN, CHART_TICK, CHART_TOOLTIP_STYLE, SMOOTH_OPTIONS, DATE_RANGE_OPTIONS } from '../design-language/theme'
import ChipSelector from '../design-language/ChipSelector'
import ChartSection from '../design-language/ChartSection'
import ToggleLegend from '../design-language/ToggleLegend'
import PageShell from '../components/PageShell'
import LoadingState from '../design-language/LoadingState'
import EmptyState from '../design-language/EmptyState'

const METRIC_COLORS = [
  '#5eead4', '#f472b6', '#fbbf24', '#60a5fa', '#a78bfa',
  '#fb923c', '#34d399', '#f87171', '#38bdf8', '#c084fc',
]

const VALENCE_COLORS = {
  positive: '#34d399',
  negative: '#f472b6',
  mixed: '#fbbf24',
  neutral: '#60a5fa',
}


function anomalyFlagText(detail) {
  const key = detail?.key || ''
  const label = detail?.label || key.replace(/_/g, ' ')
  const movement = detail?.movement ? ` ${detail.movement}` : ''
  const percentile = detail?.norm?.percentile
  const context = percentile != null
    ? `${Math.round(percentile)}th pct`
    : detail?.interpretation
  return context ? `${label}${movement} - ${context}` : `${label}${movement}`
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
  const correlationVersion = useDataVersion(['metrics', 'documents', 'correlation', 'norms'])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const [corrRes, tlRes, anomRes] = await Promise.all([
        api.get('/health/metrics/correlation', { params: { days, smooth } }),
        api.get('/documents/timeline', { params: { days } }),
        api.get('/health/metrics/anomalies', { params: { days } }),
      ])
      const d = corrRes.data
      setData(d)
      const allTypes = Object.keys(d.metrics || {})
      setToggled((prev) => {
        const next = { ...prev }
        allTypes.forEach((t) => { if (!(t in next)) next[t] = true })
        return next
      })

      // Build doc toggles from actual categories in timeline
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
      logger.error('Failed to load correlation data', err)
      setData(null)
      setTimeline(null)
      const detail = err.response?.data?.detail
      const msg = typeof detail === 'string' ? detail : Array.isArray(detail) ? detail.map((d) => d.msg).join(', ') : 'Failed to load correlation data.'
      setError(msg)
    } finally {
      setLoading(false)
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
      const rawComposite = []
      Object.keys(dateMap).sort().forEach((d) => {
        let weightedSum = 0
        let totalWeight = 0
        visible.forEach(([_mt, info]) => {
          const pt = info.daily?.find((p) => p.date === d)
          if (pt?.score != null) {
            const w = info.weight ?? 1
            weightedSum += pt.score * w
            totalWeight += w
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

    return Object.values(dateMap).sort(
      (a, b) => new Date(a.date) - new Date(b.date),
    )
  }, [data, toggled, smooth, showAnomaly, anomalies])


  const metricTypes = useMemo(
    () => Object.keys(data?.metrics || {}),
    [data],
  )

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
        <EmptyState>
          <p><strong>Could not load correlation data</strong></p>
          <p>{error}</p>
          <button className="btn-primary" onClick={() => { setError(''); load(); }} style={{ marginTop: '0.75rem' }}>Retry</button>
        </EmptyState>
      ) : !data || metricTypes.length === 0 ? (
        <EmptyState>
          <p>Not enough daily data yet. Upload wearable exports or add metrics to see correlations.</p>
        </EmptyState>
      ) : (
        <ChartSection
          title="Correlation"
          controls={<>
            <ChipSelector options={DATE_RANGE_OPTIONS} value={days} onChange={setDays} />
            <ChipSelector options={SMOOTH_OPTIONS} value={smooth} onChange={setSmooth} />
          </>}
        >
          <div>
          <div style={{ position: 'relative' }}>
            <ResponsiveContainer width="100%" height={380}>
              <LineChart
                data={chartData}
                margin={{ ...CHART_MARGIN, top: 24, bottom: 0 }}
                onMouseLeave={() => setHoveredCluster(null)}
              >
                <CartesianGrid strokeDasharray="3 3" stroke={CHART.gridStroke} />
                <XAxis
                  dataKey="date"
                  tick={CHART_TICK}
                  tickFormatter={(d) => {
                    const parts = d.split('-')
                    const month = parseInt(parts[1], 10)
                    if (month === 1) return parts[0]
                    return ['', 'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
                            'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][month]
                  }}
                  interval="preserveStartEnd"
                />
                <YAxis
                  domain={[0, 100]}
                  tick={CHART_TICK}
                  width={36}
                />
                <Tooltip
                  contentStyle={CHART_TOOLTIP_STYLE}
                  formatter={(value, name) => {
                    if (name === 'Lifespan Score') return [`${Number(value).toFixed(1)}`, name]
                    return [`${Number(value).toFixed(1)}`, data?.metrics?.[name]?.label || name]
                  }}
                />

                <Line
                  type="monotone"
                  dataKey="_composite"
                  name="Lifespan Score"
                  stroke="#ffffff"
                  strokeWidth={3}
                  dot={false}
                  connectNulls
                />

                {showAnomaly && anomalies?.timeline?.length > 0 && (
                  <Line
                    type="monotone"
                    dataKey="_anomaly"
                    name="Pattern Shift"
                    stroke="#c084fc"
                    strokeWidth={3}
                    dot={false}
                    connectNulls
                  />
                )}

                {metricTypes.filter((mt) => toggled[mt]).map((mt, i) => (
                  <Line
                    key={mt}
                    type="monotone"
                    dataKey={mt}
                    name={mt}
                    stroke={METRIC_COLORS[i % METRIC_COLORS.length]}
                    strokeWidth={1}
                    strokeOpacity={0.35}
                    dot={false}
                    connectNulls
                  />
                ))}

                {showAnomaly && anomalies?.anomalies?.map((a) => (
                  <ReferenceLine
                    key={a.week_start}
                    x={a.week_start}
                    stroke={VALENCE_COLORS[a.valence] || VALENCE_COLORS.neutral}
                    strokeWidth={1}
                    strokeOpacity={0.45}
                    strokeDasharray="3 3"
                  />
                ))}

                <Customized component={({ xAxisMap: _xAxisMap, offset, width }) => {
                  if (!width || !rugClusters.length) return null

                  // Calculate x manually from date range so we handle dates
                  // that fall between chart data points (xScale only knows
                  // about dates present in the chartData domain).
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
                        const dotY = offset.top - 10  // icons sit above the plot area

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
                                fill="#94a3b8"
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
            </ResponsiveContainer>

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
            { key: 'score', icon: Gauge, tooltip: 'Lifespan Score — weighted composite of all visible metrics (0–100)', color: '#ffffff', checked: true, onChange: () => {} },
            ...(anomalies?.ready ? [{
              key: 'anomaly',
              icon: Zap,
              tooltip: 'Pattern Shift — detects weeks where your metrics deviate from your personal baseline',
              color: '#c084fc',
              checked: showAnomaly,
              onChange: (v) => setShowAnomaly(v),
            }] : []),
            ...metricTypes.map((mt, i) => {
              const catMeta = getCategory(data?.metrics?.[mt]?.category || mt)
              const CatIcon = catMeta?.icon
              const metricLabel = data?.metrics?.[mt]?.label || mt
              const tooltip = catMeta ? `${metricLabel}  ·  ${catMeta.label}` : metricLabel
              return {
                key: mt,
                icon: CatIcon,
                tooltip,
                color: METRIC_COLORS[i % METRIC_COLORS.length],
                checked: toggled[mt] || false,
                onChange: (v) => setToggled((p) => ({ ...p, [mt]: v })),
              }
            }),
          ]} />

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

      {anomalies && anomalies.anomalies?.length > 0 && anomalies.ready && (
        <div style={{ marginTop: '0.75rem' }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '0.5rem' }}>
            <span style={{ fontSize: '0.8rem', fontWeight: 600, color: 'var(--text-secondary)' }}>Pattern Anomalies</span>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem' }}>
            {anomalies.anomalies.slice(0, 5).map(a => (
              <div key={a.week_start} style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', fontSize: '0.78rem', color: 'var(--text-secondary)' }}>
                <span style={{ minWidth: '5.5rem', color: 'var(--text-primary)' }}>{a.week_start}</span>
                <span style={{ width: 6, height: 6, borderRadius: '50%', background: VALENCE_COLORS[a.valence] || VALENCE_COLORS.neutral }} />
                <span>{(a.flag_details?.length ? a.flag_details : (a.flags || []).map(f => ({ key: f }))).map(anomalyFlagText).join(', ')}</span>
                {a.similar_to_week && <span style={{ color: 'var(--text-muted)', marginLeft: 'auto' }}>Matches {a.similar_to_week}</span>}
              </div>
            ))}
          </div>
        </div>
      )}
    </>
  )

  return (
    <PageShell embedded={embedded} pageClass="correlation">{content}</PageShell>
  )
}
