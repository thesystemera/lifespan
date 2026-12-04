import { useState, useMemo, memo } from 'react'
import {
  LineChart, Line, XAxis, YAxis, CartesianGrid,
  ResponsiveContainer, AreaChart, Area, BarChart, Bar, Tooltip,
} from 'recharts'
import { Moon, HeartPulse, Activity, Footprints, Flame, Zap, Maximize2, CalendarDays, Spline } from 'lucide-react'
import { createCSSInjector, CHART, CHART_MARGIN, CHART_TICK, SMOOTH_OPTIONS, DATE_RANGE_OPTIONS, dateRangeLabel, SLEEP_COLORS, HR_COLORS, VITALITY_COLORS, NORM_COLORS } from '../design-language/theme'
import { ANIM, DURATION, initMotion } from '../design-language/motion'
import DlTooltip from '../design-language/Tooltip'
import StepSelector from '../design-language/StepSelector'
import SignalBadge from '../design-language/SignalBadge'
import { chartTooltipProps, ChartViewport, StaleDataHint, timeXAxisProps } from '../design-language/ChartShell'
import { CompositionBar, RangeBar } from '../design-language/CompositionBar'
import HealthGauge from '../design-language/HealthGauge'
import NightDetailModal from '../design-language/NightDetailModal'
import { NormLegend, expandDomainForNorm, expandDomainForSeriesNorms, renderNormBands, renderNormLines, renderSeriesNormLines } from '../design-language/NormChartOverlay'
import {
  CHART_SERIES_COLORS, getDisplayValue, getDisplayName, computeTrend, formatDetailValue, MULTI_LINE_CONFIG,
} from '../utils/metrics'
import { getDomain, fmtAxisNumber, fmtChartDate, niceDomain, niceTicks } from '../utils/chartMath'

const SECTION_ICONS = {
  sleep_daily: Moon,
  heart_rate_daily: HeartPulse,
  vitality_daily: Zap,
  steps_daily: Footprints,
  calories_daily: Flame,
  activity_summary: Activity,
}

function avgKey(data, key) {
  let sum = 0, n = 0
  for (let i = 0; i < data.length; i++) {
    const v = data[i][key]
    if (typeof v === 'number' && !isNaN(v)) { sum += v; n++ }
  }
  return n > 0 ? sum / n : null
}

function xRange(data) {
  if (!data?.length) return [undefined, undefined]
  return [data[0]?.date, data[data.length - 1]?.date]
}

const CSS =`
.metric-tile{--mt-pad:.9rem;--mt-divider:1px solid color-mix(in srgb, var(--tile-color, #5eead4) 12%, var(--border))}
.metric-tile.expanded{padding-bottom:0}
.metric-tile.expanded .tile-header{padding-bottom:.5rem}
.rich-row{display:flex;flex-wrap:wrap;align-items:center;gap:.5rem .9rem}
.rich-row > *{min-width:0}
.rich-stat{display:flex;flex-direction:column;gap:.1rem;line-height:1.15}
.rich-stat-label{font-size:.58rem;text-transform:uppercase;letter-spacing:.06em;color:var(--text-muted);white-space:nowrap}
.rich-stat-val{font-size:1.08rem;font-weight:650;color:var(--text);font-variant-numeric:tabular-nums;white-space:nowrap}
.rich-stat-sub{font-size:.65rem;color:var(--text-muted);font-variant-numeric:tabular-nums;font-weight:400;margin-left:.2rem}
.metric-hero{display:flex;align-items:center;gap:1rem;padding:.4rem var(--mt-pad) .8rem;border-bottom:var(--mt-divider)}
.metric-hero .hero-stack{display:flex;flex-direction:column;gap:.15rem;flex:0 0 auto;min-width:80px}
.metric-hero .hero-comp{flex:1;min-width:0;display:flex;flex-direction:column;gap:.45rem}
.metric-section{padding:.85rem var(--mt-pad) .75rem}
.metric-section + .metric-section{border-top:var(--mt-divider)}
.metric-section .section-title{margin:0 0 .65rem;font-size:.65rem;text-transform:uppercase;letter-spacing:.1em;color:var(--text-muted);font-weight:600;display:flex;align-items:center;gap:.4rem}
.metric-section .section-title svg{opacity:.7}
.metric-section .section-title .chart-stale-hint{margin-left:auto}
.metric-section .norm-chart-legend{display:flex;flex-wrap:wrap;align-items:center;gap:.55rem;margin:-.35rem 0 .65rem;font-size:.62rem;color:var(--text-secondary);font-weight:650}
.norm-legend-item{display:inline-flex;align-items:center;gap:.28rem;white-space:nowrap}
.norm-legend-item span{width:18px;height:7px;border-radius:2px;border:1px solid currentColor;display:inline-block}
.norm-legend-item.optimal{color:${NORM_COLORS.optimalLegend}}
.norm-legend-item.optimal span{background:color-mix(in srgb,${NORM_COLORS.optimalFill} 34%,transparent)}
.norm-legend-item.median{color:${NORM_COLORS.populationLine}}
.norm-legend-item.median span{height:0;border-top:2px dashed currentColor;background:transparent}
.metric-section .stat-strip{display:flex;flex-wrap:wrap;gap:.55rem 1.1rem;margin-top:.65rem;padding-top:.6rem;border-top:1px dashed color-mix(in srgb, var(--text-muted) 22%, transparent)}
.metric-footer{border-top:var(--mt-divider);padding:.45rem var(--mt-pad);display:flex;justify-content:flex-end;gap:.7rem;flex-wrap:wrap}
.norm-sidebar{flex:0 1 auto;min-width:180px;max-width:380px;padding-left:1.25rem;margin-left:.25rem;border-left:1px solid color-mix(in srgb,var(--tile-color,#5eead4) 14%,transparent);animation:${ANIM.fadeIn} ${DURATION.glacial}ms ease .15s backwards;line-height:1.55}
.norm-sidebar .ns-summary{font-size:.68rem;font-style:italic;color:var(--tile-color,#5eead4);opacity:.55;margin:0 0 .45rem}
.norm-sidebar .ns-row{display:flex;gap:.4rem;font-size:.64rem;color:var(--text-muted);margin:0 0 .15rem}
.norm-sidebar .ns-label{text-transform:uppercase;letter-spacing:.05em;font-size:.56rem;opacity:.45;flex-shrink:0;min-width:52px}
.norm-sidebar .ns-value{font-variant-numeric:tabular-nums;opacity:.65}
.tile-vit-headline{display:flex;align-items:center;gap:.9rem;width:100%;padding:.4rem var(--mt-pad) .8rem;border-bottom:var(--mt-divider)}
.tile-vit-headline.no-border{border-bottom:none;padding-bottom:.4rem}
.tile-vit-headline .gauge-wrap{flex:0 0 38%}
.tile-vit-headline.size-lg .gauge-wrap{flex:0 0 42%}
.tile-vit-headline .vit-sub-list{flex:1;display:flex;flex-direction:column;gap:.3rem;min-width:0}
.tile-vit-sub{display:flex;align-items:center;gap:.5rem;font-size:.72rem}
.tile-vit-sub-label{flex:0 0 56px;color:var(--text-muted);text-transform:uppercase;letter-spacing:.04em;font-size:.6rem}
.tile-vit-sub-bar{flex:1;display:block;height:6px;border-radius:3px;background:rgba(255,255,255,.06);overflow:hidden;position:relative;min-width:30px}
.tile-vit-sub-fill{display:block;height:100%;border-radius:3px;transition:width ${DURATION.slow}ms ease}
.tile-vit-sub-val{font-variant-numeric:tabular-nums;font-weight:600;color:var(--text);min-width:24px;text-align:right}
.sleep-timeline{width:100%;display:flex;flex-direction:column;gap:.45rem}
.sleep-timeline-bar{position:relative;width:100%;height:74px;background:rgba(0,0,0,.25);border:1px solid var(--border);border-radius:6px;overflow:hidden;padding:0;display:block;text-align:left}
.sleep-timeline-bar.clickable{cursor:pointer;transition:border-color ${DURATION.quick}ms, box-shadow ${DURATION.quick}ms}
.sleep-timeline-bar.clickable:hover{border-color:var(--border-visible);box-shadow:0 0 0 1px color-mix(in srgb, var(--tile-color, #5eead4) 35%, transparent)}
.sleep-timeline-bar::before,.sleep-timeline-bar::after{content:'';position:absolute;left:0;right:0;height:1px;background:rgba(255,255,255,.04);pointer-events:none}
.sleep-timeline-bar::before{top:25%}
.sleep-timeline-bar::after{top:75%}
.sleep-timeline-seg{position:absolute;border-radius:2px;transition:opacity ${DURATION.quick}ms;display:block}
.sleep-timeline-bar.clickable:hover .sleep-timeline-seg{opacity:.85}
.sleep-timeline-axis{display:flex;justify-content:space-between;font-size:.65rem;color:var(--text-muted);font-variant-numeric:tabular-nums;padding:0 .15rem}
.sleep-timeline-expand{position:absolute;top:6px;right:6px;display:flex;align-items:center;justify-content:center;width:22px;height:22px;border-radius:4px;background:rgba(0,0,0,.4);color:var(--text-muted);opacity:0;transition:opacity ${DURATION.quick}ms, color ${DURATION.quick}ms;pointer-events:none}
.sleep-timeline-bar.clickable:hover .sleep-timeline-expand{opacity:1;color:var(--text)}
@media(max-width:768px){.metric-tile{--mt-pad:0.5rem}}
@media (prefers-reduced-motion:reduce){.norm-sidebar,.tile-vit-sub-fill,.sleep-timeline-bar,.sleep-timeline-seg,.sleep-timeline-expand{animation:none;transition:none}}
`

const inject = createCSSInjector(CSS)


function fmtMin(m) {
  if (m == null) return '—'
  const h = Math.floor(m / 60)
  const mm = Math.round(m % 60)
  if (h === 0) return `${mm}m`
  return mm === 0 ? `${h}h` : `${h}h ${mm}m`
}

function TooltipBox({ items, x, y }) {
  if (!items || items.length === 0) return null
  return (
    <div className="tile-tooltip" style={{ left: x, top: y }}>
      {items.map((item, i) => (
        <div key={i} className="tooltip-row">
          <span className="tooltip-label">{item.label}</span>
          <span className="tooltip-val">{item.value}</span>
        </div>
      ))}
    </div>
  )
}

function SleepStagesPanel({ pv, size }) {
  if (!pv || typeof pv !== 'object') return null
  const segments = [
    { key: 'deep', label: 'Deep', value: pv.deep_minutes || 0, color: SLEEP_COLORS.deep },
    { key: 'rem', label: 'REM', value: pv.rem_minutes || 0, color: SLEEP_COLORS.rem },
    { key: 'light', label: 'Light', value: pv.light_minutes || 0, color: SLEEP_COLORS.light },
    { key: 'awake', label: 'Awake', value: pv.awake_minutes || 0, color: SLEEP_COLORS.awake },
  ]
  if (segments.every((s) => !s.value)) return null
  return <CompositionBar segments={segments} formatValue={fmtMin} size={size === 'full' ? 'lg' : 'md'} />
}

function HRRichPanel({ pv }) {
  if (!pv || typeof pv !== 'object') return null
  const { min, max, avg, resting } = pv
  if (min == null || max == null) return null
  const lo = Math.max(40, Math.floor(min - 5))
  const hi = Math.min(220, Math.ceil(max + 5))
  return (
    <>
      <RangeBar min={min} max={max} avg={avg ?? resting} lo={lo} hi={hi} />
      <div className="rich-row">
        {resting != null && (
          <div className="rich-stat"><span className="rich-stat-label">Resting</span><span className="rich-stat-val" style={{ color: HR_COLORS.resting }}>{Math.round(resting)}</span></div>
        )}
        {avg != null && (
          <div className="rich-stat"><span className="rich-stat-label">Avg</span><span className="rich-stat-val">{Math.round(avg)}</span></div>
        )}
        {pv.active_avg != null && (
          <div className="rich-stat"><span className="rich-stat-label">Active</span><span className="rich-stat-val">{Math.round(pv.active_avg)}</span></div>
        )}
        {pv.readings_count != null && (
          <div className="rich-stat"><span className="rich-stat-label">Readings</span><span className="rich-stat-val">{pv.readings_count}</span></div>
        )}
      </div>
    </>
  )
}

function VitalityPanel({ pv, display, size = 'sm' }) {
  if (!pv || typeof pv !== 'object') return null
  const score = pv.total ?? display.value
  const subs = [
    { key: 'activity', label: 'Activity', value: pv.activity, color: VITALITY_COLORS.activity },
    { key: 'sleep', label: 'Sleep', value: pv.sleep, color: VITALITY_COLORS.sleep },
    { key: 'shr', label: 'SHR', value: pv.shr, color: VITALITY_COLORS.shr },
    { key: 'shrv', label: 'SHRV', value: pv.shrv, color: VITALITY_COLORS.shrv },
  ].filter((s) => typeof s.value === 'number')
  return (
    <div className={`tile-vit-headline size-${size}`}>
      <div className="gauge-wrap">
        <HealthGauge pct={score} label="Vitality" size={size === 'lg' ? 'large' : 'small'} />
      </div>
      <div className="vit-sub-list">
        {subs.map((s) => (
          <div key={s.key} className="tile-vit-sub">
            <span className="tile-vit-sub-label">{s.label}</span>
            <span className="tile-vit-sub-bar"><span className="tile-vit-sub-fill" style={{ width: `${Math.max(0, Math.min(100, s.value))}%`, background: s.color }} /></span>
            <span className="tile-vit-sub-val">{Math.round(s.value)}</span>
          </div>
        ))}
      </div>
    </div>
  )
}

function StepsRichPanel({ pv }) {
  if (!pv || typeof pv !== 'object') return null
  return (
    <div className="rich-row">
      {pv.total_distance_m != null && (
        <div className="rich-stat"><span className="rich-stat-label">Distance</span><span className="rich-stat-val">{(pv.total_distance_m / 1000).toFixed(1)}<span className="rich-stat-sub"> km</span></span></div>
      )}
      {pv.total_calories != null && (
        <div className="rich-stat"><span className="rich-stat-label">Calories</span><span className="rich-stat-val">{Math.round(pv.total_calories)}<span className="rich-stat-sub"> kcal</span></span></div>
      )}
      {pv.device_count != null && pv.device_count > 1 && (
        <div className="rich-stat"><span className="rich-stat-label">Sources</span><span className="rich-stat-val">{pv.device_count}</span></div>
      )}
    </div>
  )
}

function CaloriesRichPanel({ pv }) {
  if (!pv || typeof pv !== 'object') return null
  const segments = [
    { key: 'rest', label: 'Rest', value: pv.rest || 0, color: CHART_SERIES_COLORS.indigo },
    { key: 'active', label: 'Active', value: pv.active || 0, color: CHART_SERIES_COLORS.amber },
    { key: 'tef', label: 'TEF', value: pv.tef || 0, color: CHART_SERIES_COLORS.green },
  ]
  if (segments.every((s) => !s.value)) return null
  return <CompositionBar segments={segments} formatValue={(v) => `${Math.round(v)} kcal`} />
}

function buildHalfPanel(metricType, pv, display) {
  if (!pv || typeof pv !== 'object') return null
  switch (metricType) {
    case 'sleep_daily': return <SleepStagesPanel pv={pv} size="half" />
    case 'heart_rate_daily': return <HRRichPanel pv={pv} />
    case 'vitality_daily': return <VitalityPanel pv={pv} display={display} size="half" />
    case 'steps_daily': return <StepsRichPanel pv={pv} />
    case 'calories_daily': return <CaloriesRichPanel pv={pv} />
    default: return null
  }
}

function SectionTitle({ icon: Icon, hint, children }) {
  return (
    <h5 className="section-title">
      {Icon && <Icon size={13} />}
      <span>{children}</span>
      {hint}
    </h5>
  )
}

function lastPointDate(data) {
  if (!data?.length) return null
  const last = data[data.length - 1]
  return last.fullDate || last.date || null
}

function commonXAxis(data) {
  return {
    dataKey: 'date',
    padding: { left: 10, right: 14 },
    ...timeXAxisProps(data),
  }
}

function commonYAxis(extra = {}) {
  const ticks = niceTicks(extra.domain, extra.tickCount || 5)
  return {
    tick: CHART_TICK,
    width: 54,
    tickFormatter: fmtAxisNumber,
    tickCount: 5,
    ticks,
    axisLine: { stroke: 'rgba(148, 163, 184, 0.45)' },
    tickLine: { stroke: 'rgba(148, 163, 184, 0.35)' },
    tickMargin: 8,
    ...extra,
  }
}

const tooltipFmt = (v, name) => [typeof v === 'number' ? fmtAxisNumber(v) : v, name]

function SleepTimeline({ timeline, onExpand }) {
  if (!Array.isArray(timeline) || timeline.length === 0) return null
  const start = timeline[0].t
  const last = timeline[timeline.length - 1]
  const end = last.t + (last.d || 0) * 60
  const span = Math.max(end - start, 1)
  const fmtClock = (sec) => {
    const d = new Date(sec * 1000)
    const hh = d.getHours().toString().padStart(2, '0')
    const mm = d.getMinutes().toString().padStart(2, '0')
    return `${hh}:${mm}`
  }
  const STAGE_Y = { deep: 3, light: 2, rem: 1, awake: 0 }
  return (
    <div className="sleep-timeline">
      <button
        type="button"
        className={`sleep-timeline-bar${onExpand ? ' clickable' : ''}`}
        onClick={onExpand ? (e) => { e.stopPropagation(); onExpand() } : undefined}
        aria-label={onExpand ? 'Open night detail' : undefined}
      >
        {timeline.map((seg, i) => {
          const leftPct = ((seg.t - start) / span) * 100
          const widthPct = ((seg.d || 0) * 60 / span) * 100
          const y = STAGE_Y[seg.s] ?? 0
          return (
            <DlTooltip key={i} content={`${fmtClock(seg.t)} · ${seg.s} · ${seg.d}m`}>
              <span
                className="sleep-timeline-seg"
                style={{
                  left: `${leftPct}%`,
                  width: `${Math.max(widthPct, 0.2)}%`,
                  background: SLEEP_COLORS[seg.s] || 'var(--text-muted)',
                  bottom: `${y * 22}%`,
                  height: '24%',
                }}
              />
            </DlTooltip>
          )
        })}
        {onExpand && <span className="sleep-timeline-expand"><Maximize2 size={12} /></span>}
      </button>
      <div className="sleep-timeline-axis">
        <span>{fmtClock(start)}</span>
        <span>{fmtClock(start + span / 2)}</span>
        <span>{fmtClock(end)}</span>
      </div>
    </div>
  )
}

const ExpandedSleep = memo(function ExpandedSleep({ data, chartKey, smoothWindow, onChangeSmooth, dateRange, onChangeDateRange, pv, recordedAt, norm, metricUnit }) {
  const [modalOpen, setModalOpen] = useState(false)
  const avgs = useMemo(() => ({
    deep: avgKey(data, 'deep_minutes'),
    rem: avgKey(data, 'rem_minutes'),
    light: avgKey(data, 'light_minutes'),
    awake: avgKey(data, 'awake_minutes'),
  }), [data])
  const xAxis = useMemo(() => commonXAxis(data), [data])
  const [x1, x2] = useMemo(() => xRange(data), [data])
  const yDomain = useMemo(() => {
    let max = 0
    for (const d of data) {
      const total = (d.deep_minutes || 0) + (d.light_minutes || 0) + (d.rem_minutes || 0) + (d.awake_minutes || 0)
      if (total > max) max = total
    }
    return expandDomainForNorm(niceDomain([0, max || 1]), norm, metricUnit)
  }, [data, norm, metricUnit])
  const timeline = pv?.timeline
  return (
    <>
      {Array.isArray(timeline) && timeline.length > 0 && (
        <div className="metric-section">
          <SectionTitle icon={Moon}>Last night — stage timeline</SectionTitle>
          <SleepTimeline timeline={timeline} onExpand={() => setModalOpen(true)} />
        </div>
      )}
      {modalOpen && <NightDetailModal pv={pv} recordedAt={recordedAt} onClose={() => setModalOpen(false)} />}
      <div className="metric-section">
        <SectionTitle icon={Moon} hint={<StaleDataHint lastDate={lastPointDate(data)} />}>Sleep stages — {dateRangeLabel(dateRange)}</SectionTitle>
        <NormLegend norm={norm} />
        <ChartViewport tall>
          <AreaChart data={data} stackOffset="none" margin={CHART_MARGIN}>
              <defs>
                {Object.entries(SLEEP_COLORS).map(([k, c]) => (
                  <linearGradient key={k} id={`sleep-grad-${chartKey}-${k}`} x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor={c} stopOpacity={0.85} />
                    <stop offset="100%" stopColor={c} stopOpacity={0.45} />
                  </linearGradient>
                ))}
              </defs>
              <CartesianGrid strokeDasharray="3 3" stroke={CHART.gridStroke} />
              <XAxis {...xAxis} />
              <YAxis {...commonYAxis({ domain: yDomain, tickFormatter: (v) => `${Math.round(v / 60)}h` })} />
              <Tooltip {...chartTooltipProps({ labelFormatter: fmtChartDate, formatter: (v, name) => [fmtMin(v), name] })} />
              {renderNormBands(norm, metricUnit, yDomain, x1, x2)}
              <Area type="monotone" dataKey="deep_minutes" name="Deep" stackId="1" stroke={SLEEP_COLORS.deep} fill={`url(#sleep-grad-${chartKey}-deep)`} isAnimationActive={false} />
              <Area type="monotone" dataKey="rem_minutes" name="REM" stackId="1" stroke={SLEEP_COLORS.rem} fill={`url(#sleep-grad-${chartKey}-rem)`} isAnimationActive={false} />
              <Area type="monotone" dataKey="light_minutes" name="Light" stackId="1" stroke={SLEEP_COLORS.light} fill={`url(#sleep-grad-${chartKey}-light)`} isAnimationActive={false} />
              <Area type="monotone" dataKey="awake_minutes" name="Awake" stackId="1" stroke={SLEEP_COLORS.awake} fill={`url(#sleep-grad-${chartKey}-awake)`} isAnimationActive={false} />
              {renderNormLines(norm, metricUnit, yDomain)}
          </AreaChart>
        </ChartViewport>
        <div className="stat-strip">
          <div className="rich-stat"><span className="rich-stat-label" style={{ color: SLEEP_COLORS.deep }}>Deep avg</span><span className="rich-stat-val">{avgs.deep != null ? fmtMin(avgs.deep) : '—'}</span></div>
          <div className="rich-stat"><span className="rich-stat-label" style={{ color: SLEEP_COLORS.rem }}>REM avg</span><span className="rich-stat-val">{avgs.rem != null ? fmtMin(avgs.rem) : '—'}</span></div>
          <div className="rich-stat"><span className="rich-stat-label" style={{ color: SLEEP_COLORS.light }}>Light avg</span><span className="rich-stat-val">{avgs.light != null ? fmtMin(avgs.light) : '—'}</span></div>
          <div className="rich-stat"><span className="rich-stat-label" style={{ color: SLEEP_COLORS.awake }}>Awake avg</span><span className="rich-stat-val">{avgs.awake != null ? fmtMin(avgs.awake) : '—'}</span></div>
          {pv?.efficiency != null && <div className="rich-stat"><span className="rich-stat-label">Efficiency</span><span className="rich-stat-val">{pv.efficiency.toFixed(0)}%</span></div>}
          {pv?.stage_transitions != null && <div className="rich-stat"><span className="rich-stat-label">Transitions</span><span className="rich-stat-val">{pv.stage_transitions}</span></div>}
        </div>
      </div>
      <div className="metric-footer">
        <StepSelector options={DATE_RANGE_OPTIONS} value={dateRange} onChange={onChangeDateRange} icon={CalendarDays} />
        <StepSelector options={SMOOTH_OPTIONS} value={smoothWindow} onChange={onChangeSmooth} icon={Spline} />
      </div>
    </>
  )
})

const ExpandedHR = memo(function ExpandedHR({ data, smoothWindow, onChangeSmooth, dateRange, onChangeDateRange, norm, metricUnit }) {
  const stats = useMemo(() => ({
    r: avgKey(data, 'resting'), a: avgKey(data, 'avg'),
    mx: avgKey(data, 'max'), mn: avgKey(data, 'min'),
    hasRange: data.some((d) => d.min != null && d.max != null),
  }), [data])
  const xAxis = useMemo(() => commonXAxis(data), [data])
  const [x1, x2] = useMemo(() => xRange(data), [data])
  const yDomain = useMemo(() => {
    const base = niceDomain(getDomain(data, ['min', 'avg', 'max', 'resting'], 'heart_rate_daily'))
    return expandDomainForNorm(base, norm, metricUnit)
  }, [data, norm, metricUnit])
  return (
    <>
      <div className="metric-section">
        <SectionTitle icon={HeartPulse} hint={<StaleDataHint lastDate={lastPointDate(data)} />}>Heart rate — {dateRangeLabel(dateRange)}</SectionTitle>
        <NormLegend norm={norm} />
        <ChartViewport tall>
          <AreaChart data={data} margin={CHART_MARGIN}>
              <defs>
                <linearGradient id="hr-range-grad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor={HR_COLORS.max} stopOpacity={0.25} />
                  <stop offset="100%" stopColor={HR_COLORS.min} stopOpacity={0.25} />
                </linearGradient>
              </defs>
              <CartesianGrid strokeDasharray="3 3" stroke={CHART.gridStroke} />
              <XAxis {...xAxis} />
              <YAxis {...commonYAxis({ domain: yDomain })} />
              <Tooltip {...chartTooltipProps({ labelFormatter: fmtChartDate, formatter: tooltipFmt })} />
              {renderNormBands(norm, metricUnit, yDomain, x1, x2)}
              {stats.hasRange && <Area type="monotone" dataKey="max" stackId="band" stroke="none" fill="url(#hr-range-grad)" isAnimationActive={false} />}
              {stats.hasRange && <Area type="monotone" dataKey="min" stackId="band" stroke="none" fill={CHART.tooltipBg} isAnimationActive={false} />}
              <Line type="monotone" dataKey="avg" name="Avg" stroke={HR_COLORS.avg} strokeWidth={2} dot={false} isAnimationActive={false} />
              <Line type="monotone" dataKey="resting" name="Resting" stroke={HR_COLORS.resting} strokeWidth={2} dot={false} connectNulls isAnimationActive={false} />
              <Line type="monotone" dataKey="max" name="Max" stroke={HR_COLORS.max} strokeWidth={1} strokeDasharray="3 3" dot={false} isAnimationActive={false} />
              <Line type="monotone" dataKey="min" name="Min" stroke={HR_COLORS.min} strokeWidth={1} strokeDasharray="3 3" dot={false} isAnimationActive={false} />
              {renderNormLines(norm, metricUnit, yDomain)}
          </AreaChart>
        </ChartViewport>
        <div className="stat-strip">
          {stats.r != null && <div className="rich-stat"><span className="rich-stat-label" style={{ color: HR_COLORS.resting }}>Resting avg</span><span className="rich-stat-val">{Math.round(stats.r)}</span></div>}
          {stats.a != null && <div className="rich-stat"><span className="rich-stat-label" style={{ color: HR_COLORS.avg }}>Daily avg</span><span className="rich-stat-val">{Math.round(stats.a)}</span></div>}
          {stats.mx != null && <div className="rich-stat"><span className="rich-stat-label" style={{ color: HR_COLORS.max }}>Avg max</span><span className="rich-stat-val">{Math.round(stats.mx)}</span></div>}
          {stats.mn != null && <div className="rich-stat"><span className="rich-stat-label" style={{ color: HR_COLORS.min }}>Avg min</span><span className="rich-stat-val">{Math.round(stats.mn)}</span></div>}
        </div>
      </div>
      <div className="metric-footer">
        <StepSelector options={DATE_RANGE_OPTIONS} value={dateRange} onChange={onChangeDateRange} icon={CalendarDays} />
        <StepSelector options={SMOOTH_OPTIONS} value={smoothWindow} onChange={onChangeSmooth} icon={Spline} />
      </div>
    </>
  )
})

const ExpandedVitality = memo(function ExpandedVitality({ data, smoothWindow, onChangeSmooth, dateRange, onChangeDateRange, norm, metricUnit }) {
  const stats = useMemo(() => ({
    activity: avgKey(data, 'activity'), sleep: avgKey(data, 'sleep'),
    shr: avgKey(data, 'shr'), shrv: avgKey(data, 'shrv'),
  }), [data])
  const xAxis = useMemo(() => commonXAxis(data), [data])
  const [x1, x2] = useMemo(() => xRange(data), [data])
  return (
    <>
      <div className="metric-section">
        <SectionTitle icon={Zap} hint={<StaleDataHint lastDate={lastPointDate(data)} />}>Vitality &amp; sub-scores — {dateRangeLabel(dateRange)}</SectionTitle>
        <NormLegend norm={norm} />
        <ChartViewport tall>
          <AreaChart data={data} margin={CHART_MARGIN}>
              <defs>
                <linearGradient id="vit-grad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor={CHART_SERIES_COLORS.green} stopOpacity={0.45} />
                  <stop offset="100%" stopColor={CHART_SERIES_COLORS.green} stopOpacity={0.04} />
                </linearGradient>
              </defs>
              <CartesianGrid strokeDasharray="3 3" stroke={CHART.gridStroke} />
              <XAxis {...xAxis} />
              <YAxis {...commonYAxis({ domain: [0, 100], width: 36 })} />
              <Tooltip {...chartTooltipProps({ labelFormatter: fmtChartDate, formatter: tooltipFmt })} />
              {renderNormBands(norm, metricUnit, [0, 100], x1, x2)}
              <Area type="monotone" dataKey="total" name="Total" stroke={CHART_SERIES_COLORS.green} strokeWidth={2.5} fill="url(#vit-grad)" isAnimationActive={false} />
              <Line type="monotone" dataKey="activity" name="Activity" stroke={VITALITY_COLORS.activity} strokeWidth={1.5} dot={false} connectNulls isAnimationActive={false} />
              <Line type="monotone" dataKey="sleep" name="Sleep" stroke={VITALITY_COLORS.sleep} strokeWidth={1.5} dot={false} connectNulls isAnimationActive={false} />
              <Line type="monotone" dataKey="shr" name="SHR" stroke={VITALITY_COLORS.shr} strokeWidth={1.5} dot={false} connectNulls isAnimationActive={false} />
              <Line type="monotone" dataKey="shrv" name="SHRV" stroke={VITALITY_COLORS.shrv} strokeWidth={1.5} dot={false} connectNulls isAnimationActive={false} />
              {renderNormLines(norm, metricUnit, [0, 100])}
          </AreaChart>
        </ChartViewport>
        <div className="stat-strip">
          {['activity', 'sleep', 'shr', 'shrv'].map((k) => (
            <div key={k} className="rich-stat">
              <span className="rich-stat-label" style={{ color: VITALITY_COLORS[k] }}>{k.toUpperCase()} avg</span>
              <span className="rich-stat-val">{stats[k] != null ? Math.round(stats[k]) : '—'}</span>
            </div>
          ))}
        </div>
      </div>
      <div className="metric-footer">
        <StepSelector options={DATE_RANGE_OPTIONS} value={dateRange} onChange={onChangeDateRange} icon={CalendarDays} />
        <StepSelector options={SMOOTH_OPTIONS} value={smoothWindow} onChange={onChangeSmooth} icon={Spline} />
      </div>
    </>
  )
})

const ExpandedSteps = memo(function ExpandedSteps({ data, smoothWindow, onChangeSmooth, dateRange, onChangeDateRange, norm, metricUnit }) {
  const stats = useMemo(() => {
    const stepsAvg = avgKey(data, 'total_steps')
    const distAvg = avgKey(data, 'total_distance_m')
    const calAvg = avgKey(data, 'total_calories')
    let goalDays = 0
    for (let i = 0; i < data.length; i++) if ((data[i].total_steps || 0) >= 7000) goalDays++
    return { stepsAvg, distAvg, calAvg, goalDays, total: data.length }
  }, [data])
  const yDomain = useMemo(() => {
    const base = niceDomain(getDomain(data, ['total_steps'], 'steps_daily'))
    return expandDomainForNorm(base, norm, metricUnit)
  }, [data, norm, metricUnit])
  const xAxis = useMemo(() => commonXAxis(data), [data])
  const [x1, x2] = useMemo(() => xRange(data), [data])
  return (
    <>
      <div className="metric-section">
        <SectionTitle icon={Footprints} hint={<StaleDataHint lastDate={lastPointDate(data)} />}>Daily steps — {dateRangeLabel(dateRange)}</SectionTitle>
        <NormLegend norm={norm} />
        <ChartViewport tall>
          <BarChart data={data} margin={CHART_MARGIN}>
              <CartesianGrid strokeDasharray="3 3" stroke={CHART.gridStroke} vertical={false} />
              <XAxis {...xAxis} />
              <YAxis {...commonYAxis({ domain: yDomain, width: 50 })} />
              <Tooltip {...chartTooltipProps({ labelFormatter: fmtChartDate, formatter: (v) => (typeof v === 'number' ? v.toLocaleString() : v) })} />
              {renderNormBands(norm, metricUnit, yDomain, x1, x2)}
              <Bar dataKey="total_steps" name="Steps" fill={CHART_SERIES_COLORS.sky} radius={[3, 3, 0, 0]} isAnimationActive={false} />
              {renderNormLines(norm, metricUnit, yDomain)}
          </BarChart>
        </ChartViewport>
        <div className="stat-strip">
          {stats.stepsAvg != null && <div className="rich-stat"><span className="rich-stat-label">Daily avg</span><span className="rich-stat-val">{Math.round(stats.stepsAvg).toLocaleString()}</span></div>}
          {stats.distAvg != null && <div className="rich-stat"><span className="rich-stat-label">Distance avg</span><span className="rich-stat-val">{(stats.distAvg / 1000).toFixed(1)}<span className="rich-stat-sub">km</span></span></div>}
          {stats.calAvg != null && <div className="rich-stat"><span className="rich-stat-label">Calories avg</span><span className="rich-stat-val">{Math.round(stats.calAvg)}<span className="rich-stat-sub">kcal</span></span></div>}
          {stats.total > 0 && <div className="rich-stat"><span className="rich-stat-label">Goal hit</span><span className="rich-stat-val">{stats.goalDays}<span className="rich-stat-sub">/ {stats.total} days</span></span></div>}
        </div>
      </div>
      <div className="metric-footer">
        <StepSelector options={DATE_RANGE_OPTIONS} value={dateRange} onChange={onChangeDateRange} icon={CalendarDays} />
        <StepSelector options={SMOOTH_OPTIONS} value={smoothWindow} onChange={onChangeSmooth} icon={Spline} />
      </div>
    </>
  )
})


function NormSidebar({ norm }) {
  if (!norm) return null
  const hasSummary = !!norm.summary
  const hasOptimal = !!norm.optimal_range
  const hasMedian = norm.percentiles?.p50 != null
  const hasSource = !!norm.source
  if (!hasSummary && !hasOptimal && !hasMedian && !hasSource) return null
  const unit = norm.unit ? ` ${norm.unit}` : ''
  return (
    <div className="norm-sidebar">
      {hasSummary && <p className="ns-summary">{norm.summary}</p>}
      {hasOptimal && <div className="ns-row"><span className="ns-label">Optimal</span><span className="ns-value">{norm.optimal_range}</span></div>}
      {hasMedian && <div className="ns-row"><span className="ns-label">Median</span><span className="ns-value">{norm.percentiles.p50}{unit}</span></div>}
      {hasSource && <div className="ns-row"><span className="ns-label">Source</span><span className="ns-value">{norm.source}</span></div>}
    </div>
  )
}

const GenericExpanded = memo(function GenericExpanded({ data, metricType, smoothWindow, onChangeSmooth, dateRange, onChangeDateRange, norm, norms, metricUnit }) {
  const series = MULTI_LINE_CONFIG[metricType]
  const yDomain = useMemo(() => {
    const base = niceDomain(
      series ? getDomain(data, series.map((s) => s.key), metricType) : getDomain(data, ['value'], metricType),
    )
    if (series && norms) return expandDomainForSeriesNorms(base, series, norms, metricUnit)
    return expandDomainForNorm(base, norm, metricUnit)
  }, [data, metricType, metricUnit, norm, norms, series])
  const seriesAvgs = useMemo(() => {
    if (!series) return null
    const out = {}
    for (const s of series) out[s.key] = avgKey(data, s.key)
    return out
  }, [data, series])
  const xAxis = useMemo(() => commonXAxis(data), [data])
  const [x1, x2] = useMemo(() => xRange(data), [data])
  const Icon = SECTION_ICONS[metricType] || Activity
  return (
    <>
      <div className="metric-section">
        <SectionTitle icon={Icon} hint={<StaleDataHint lastDate={lastPointDate(data)} />}>{getDisplayName(metricType)} — {dateRangeLabel(dateRange)}</SectionTitle>
        <NormLegend norm={norm} />
        <ChartViewport tall>
          {series ? (
              <LineChart data={data} margin={CHART_MARGIN}>
                <CartesianGrid strokeDasharray="3 3" stroke={CHART.gridStroke} />
                <XAxis {...xAxis} />
                <YAxis {...commonYAxis({ domain: yDomain })} />
                <Tooltip {...chartTooltipProps({ labelFormatter: fmtChartDate, formatter: tooltipFmt })} />
                {series.map((s) => (
                  <Line key={s.key} type="monotone" dataKey={s.key} name={s.name} stroke={s.color} strokeWidth={2} dot={false} connectNulls isAnimationActive={false} />
                ))}
                {renderSeriesNormLines(series, norms, metricUnit, yDomain)}
              </LineChart>
            ) : (
              <AreaChart data={data} margin={CHART_MARGIN}>
                <defs>
                  <linearGradient id={`grad-${metricType}`} x1="0" y1="0" x2="0" y2="1">
                    <stop offset="5%" stopColor={CHART_SERIES_COLORS.sky} stopOpacity={0.35} />
                    <stop offset="95%" stopColor={CHART_SERIES_COLORS.sky} stopOpacity={0} />
                  </linearGradient>
                </defs>
                <CartesianGrid strokeDasharray="3 3" stroke={CHART.gridStroke} />
                <XAxis {...xAxis} />
                <YAxis {...commonYAxis({ domain: yDomain })} />
                <Tooltip {...chartTooltipProps({ labelFormatter: fmtChartDate, formatter: tooltipFmt })} />
                {renderNormBands(norm, metricUnit, yDomain, x1, x2)}
                <Area type="monotone" dataKey="value" stroke={CHART_SERIES_COLORS.sky} fill={`url(#grad-${metricType})`} strokeWidth={2} isAnimationActive={false} />
                {renderNormLines(norm, metricUnit, yDomain)}
              </AreaChart>
          )}
        </ChartViewport>
        {series && seriesAvgs && (
          <div className="stat-strip">
            {series.map((s) => (
              <div key={s.key} className="rich-stat">
                <span className="rich-stat-label" style={{ color: s.color }}>{s.name} avg</span>
                <span className="rich-stat-val">{seriesAvgs[s.key] != null ? fmtAxisNumber(seriesAvgs[s.key]) : '—'}</span>
              </div>
            ))}
          </div>
        )}
      </div>
      <div className="metric-footer">
        <StepSelector options={DATE_RANGE_OPTIONS} value={dateRange} onChange={onChangeDateRange} icon={CalendarDays} />
        <StepSelector options={SMOOTH_OPTIONS} value={smoothWindow} onChange={onChangeSmooth} icon={Spline} />
      </div>
    </>
  )
})

function BloodPressureValue({ pv }) {
  return (
    <>
      <span className="tile-number">{pv.systolic ?? '—'}/{pv.diastolic ?? '—'}</span>
      <span className="tile-unit">mmHg</span>
      {pv.pulse != null && <span className="tile-detail">· {pv.pulse} bpm</span>}
    </>
  )
}

function HRValue({ pv, display }) {
  return (
    <>
      <span className="tile-number">{display.value.toFixed(0)}</span>
      <span className="tile-unit">bpm</span>
      {(pv.resting != null || pv.min != null) && (
        <span className="tile-detail">· resting {Math.round(pv.resting ?? pv.min)}</span>
      )}
    </>
  )
}

function SleepValue({ pv, display }) {
  const mins = pv.duration_minutes ?? display.value
  const hasScore = pv.score != null
  const hours = mins != null ? (mins / 60).toFixed(1) : null
  const sleepDetail = [
    hasScore && hours ? `${hours}h` : null,
    pv.efficiency != null ? `${pv.efficiency.toFixed(0)}%` : null,
  ].filter(Boolean).join(' · ')
  return (
    <>
      <span className="tile-number">{hasScore ? pv.score.toFixed(0) : hours}</span>
      <span className="tile-unit">{hasScore ? 'score' : 'hrs'}</span>
      {sleepDetail && (
        <span className="tile-detail">· {sleepDetail}</span>
      )}
    </>
  )
}

function SleepDailyValue({ pv, display }) {
  const total = (pv.deep_minutes || 0) + (pv.light_minutes || 0) + (pv.rem_minutes || 0) + (pv.awake_minutes || 0)
  return (
    <>
      <span className="tile-number">{total > 0 ? (total / 60).toFixed(1) : display.value.toFixed(1)}</span>
      <span className="tile-unit">hrs</span>
      {pv.deep_minutes != null && (
        <span className="tile-detail">· deep {(pv.deep_minutes / 60).toFixed(1)}h</span>
      )}
    </>
  )
}

function StepsValue({ pv, display }) {
  return (
    <>
      <span className="tile-number">{display.value.toLocaleString()}</span>
      <span className="tile-unit">steps</span>
      {pv.total_distance_m != null && (
        <span className="tile-detail">· {(pv.total_distance_m / 1000).toFixed(1)} km</span>
      )}
    </>
  )
}

function VitalityValue({ pv, display }) {
  return (
    <>
      <span className="tile-number">{Math.round(pv.total ?? display.value)}</span>
      <span className="tile-unit">/100</span>
    </>
  )
}

function DefaultValue({ display }) {
  return (
    <>
      <span className="tile-number">{typeof display.value === 'number' ? display.value.toFixed(1) : display.value}</span>
      {display.unit && display.unit !== 'mixed' && <span className="tile-unit">{display.unit}</span>}
    </>
  )
}

const VALUE_VIEWS = {
  blood_pressure: BloodPressureValue,
  heart_rate_daily: HRValue,
  sleep: SleepValue,
  sleep_daily: SleepDailyValue,
  steps_daily: StepsValue,
  vitality_daily: VitalityValue,
}

const MetricTile = memo(function MetricTile({ metricType, metric, history, chartData, smoothWindow, onChangeSmooth, dateRange, onChangeDateRange, isExpanded, viewSize, category, norm, norms }) {
  inject()
  initMotion()
  const display = getDisplayValue(metric)
  const name = getDisplayName(metricType)
  const trend = computeTrend(history)
  const pv = metric.record_metadata?.parsed_value
  const data = chartData || []
  const [tooltip, setTooltip] = useState(null)

  const detailItems = []
  if (pv && typeof pv === 'object') {
    Object.entries(pv).forEach(([k, v]) => {
      if (typeof v === 'number') detailItems.push(formatDetailValue(k, v))
    })
  }

  const ValueView = (pv && typeof pv === 'object' && VALUE_VIEWS[metricType] && (metricType !== 'vitality_daily' || viewSize === 'quarter'))
    ? VALUE_VIEWS[metricType]
    : DefaultValue
  const valueDisplay = <ValueView pv={pv} display={display} />

  const richPanel = (viewSize === 'half' || viewSize === 'full') ? buildHalfPanel(metricType, pv, display) : null
  const useVitalityHeadline = metricType === 'vitality_daily' && pv && typeof pv === 'object' && (viewSize === 'half' || viewSize === 'full')
  const useHero = !!richPanel && !useVitalityHeadline

  let expanded = null
  if (isExpanded) {
    if (metricType === 'sleep_daily') expanded = <ExpandedSleep data={data} chartKey={metricType} smoothWindow={smoothWindow} onChangeSmooth={onChangeSmooth} dateRange={dateRange} onChangeDateRange={onChangeDateRange} pv={pv} recordedAt={metric?.recorded_at} norm={norm} metricUnit={display.unit} />
    else if (metricType === 'heart_rate_daily') expanded = <ExpandedHR data={data} smoothWindow={smoothWindow} onChangeSmooth={onChangeSmooth} dateRange={dateRange} onChangeDateRange={onChangeDateRange} pv={pv} norm={norm} metricUnit={display.unit} />
    else if (metricType === 'vitality_daily') expanded = <ExpandedVitality data={data} smoothWindow={smoothWindow} onChangeSmooth={onChangeSmooth} dateRange={dateRange} onChangeDateRange={onChangeDateRange} pv={pv} display={display} norm={norm} metricUnit={display.unit} />
    else if (metricType === 'steps_daily') expanded = <ExpandedSteps data={data} smoothWindow={smoothWindow} onChangeSmooth={onChangeSmooth} dateRange={dateRange} onChangeDateRange={onChangeDateRange} pv={pv} norm={norm} metricUnit={display.unit} />
    else expanded = <GenericExpanded data={data} metricType={metricType} smoothWindow={smoothWindow} onChangeSmooth={onChangeSmooth} dateRange={dateRange} onChangeDateRange={onChangeDateRange} norm={norm} norms={norms} metricUnit={display.unit} />
  }

  return (
    <div
      className={`metric-tile cat-${category} ${isExpanded ? 'expanded' : ''}`}
      onMouseEnter={(e) => {
        if (detailItems.length > 0 && !richPanel && !useVitalityHeadline) {
          const rect = e.currentTarget.getBoundingClientRect()
          setTooltip({ items: detailItems, x: rect.left + 12, y: rect.bottom + 4 })
        }
      }}
      onMouseLeave={() => setTooltip(null)}
    >
      {tooltip && <TooltipBox items={tooltip.items} x={tooltip.x} y={tooltip.y} />}

      <div className="tile-header">
        <h4><DlTooltip content={norm?.summary}>{name}</DlTooltip></h4>
        <div className="tile-header-right">
          {trend && !useVitalityHeadline && (
            <SignalBadge tone={trend.direction === 'up' ? 'success' : trend.direction === 'down' ? 'danger' : 'meta'} size="sm">
              {trend.direction === 'up' ? '+' : trend.direction === 'down' ? '-' : ''}
              {Math.abs(trend.change).toFixed(0)}%
            </SignalBadge>
          )}
        </div>
      </div>

      {useVitalityHeadline ? (
        <VitalityPanel pv={pv} display={display} size={viewSize === 'full' ? 'lg' : 'sm'} />
      ) : useHero ? (
        <div className="metric-hero">
          <div className="hero-stack">{valueDisplay}</div>
          <div className="hero-comp">{richPanel}</div>
          {viewSize === 'full' && <NormSidebar norm={norm} />}
        </div>
      ) : (
        <div className="tile-body">
          <div className="tile-value">{valueDisplay}</div>
          {viewSize === 'full' && <NormSidebar norm={norm} />}
          {history && history.length >= 2 && (
            <div className="tile-sparkline">
              <ResponsiveContainer width="100%" height={viewSize === 'half' ? 88 : 44}>
                <LineChart data={history}>
                  <Line type="monotone" dataKey="value" stroke={CHART_SERIES_COLORS.sky} strokeWidth={2} dot={false} isAnimationActive={false} />
                </LineChart>
              </ResponsiveContainer>
            </div>
          )}
        </div>
      )}

      {expanded && (
        <div className="tile-chart">
          {expanded}
        </div>
      )}
    </div>
  )
})

export default MetricTile
export const METRIC_EXPANDED_WIDTH = 'max'
