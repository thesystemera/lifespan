import { ReferenceArea, ReferenceLine } from 'recharts'
import { NORM_COLORS } from './theme'

const POPULATION_FILL = NORM_COLORS.populationFill
const OPTIMAL_FILL = NORM_COLORS.optimalFill
const POPULATION_LINE = NORM_COLORS.populationLine
const OPTIMAL_LINE = NORM_COLORS.optimalLine

function optimalBounds(norm) {
  if (!norm) return null
  const lo = typeof norm.optimal_lo === 'number' && !isNaN(norm.optimal_lo) ? norm.optimal_lo : null
  const hi = typeof norm.optimal_hi === 'number' && !isNaN(norm.optimal_hi) ? norm.optimal_hi : null
  if (lo == null && hi == null) return null
  let kind = 'range'
  if (lo == null) kind = 'max'
  else if (hi == null) kind = 'min'
  else if (lo === hi) kind = 'target'
  return { lo, hi, kind }
}

function getNormDomainValues(norm) {
  if (!norm) return []
  const p = norm.percentiles || {}
  const opt = optimalBounds(norm)
  return [
    p.p5, p.p10, p.p25, p.p50, p.p75, p.p90, p.p95,
    opt?.lo, opt?.hi,
  ].filter((v) => typeof v === 'number' && !isNaN(v))
}

export function expandDomainForNorm(domain, norm) {
  const values = getNormDomainValues(norm)
  if (!values.length || !Array.isArray(domain)) return domain
  const low = typeof domain[0] === 'number' ? domain[0] : Math.min(...values)
  const high = typeof domain[1] === 'number' ? domain[1] : Math.max(...values)
  const min = Math.min(low, ...values)
  const max = Math.max(high, ...values)
  const pad = Math.max((max - min) * 0.04, 1)
  return [Math.max(0, min - pad), max + pad]
}

function areaBounds(x1, x2) {
  return x1 != null && x2 != null ? { x1, x2 } : {}
}

function normElements({ norm, domain, layer = 'all', x1, x2 }) {
  if (!norm) return []
  const p = norm.percentiles || {}
  const p25 = p.p25 ?? p.p10
  const p75 = p.p75 ?? p.p90
  const p50 = p.p50
  const opt = optimalBounds(norm)
  const yMin = Array.isArray(domain) && typeof domain[0] === 'number' ? domain[0] : undefined
  const yMax = Array.isArray(domain) && typeof domain[1] === 'number' ? domain[1] : undefined
  const ok = (v) => typeof v === 'number' && !isNaN(v)
  const showBands = layer === 'all' || layer === 'bands'
  const showLines = layer === 'all' || layer === 'lines'
  const nodes = []

  if (showBands && ok(p25) && ok(p75) && p25 !== p75) {
    nodes.push(
      <ReferenceArea
        key="population-iqr"
        {...areaBounds(x1, x2)}
        y1={Math.min(p25, p75)}
        y2={Math.max(p25, p75)}
        fill={POPULATION_FILL}
        fillOpacity={0.26}
        stroke={POPULATION_LINE}
        strokeOpacity={0.5}
        strokeWidth={1.5}
      />,
    )
  }
  if (showBands && opt?.kind === 'range' && ok(opt.lo) && ok(opt.hi) && opt.lo !== opt.hi) {
    nodes.push(
      <ReferenceArea
        key="optimal-range"
        {...areaBounds(x1, x2)}
        y1={Math.min(opt.lo, opt.hi)}
        y2={Math.max(opt.lo, opt.hi)}
        fill={OPTIMAL_FILL}
        fillOpacity={0.34}
        stroke={OPTIMAL_LINE}
        strokeOpacity={0.82}
        strokeWidth={2}
      />,
    )
  }
  if (showBands && opt?.kind === 'max' && ok(opt.hi) && ok(yMin)) {
    nodes.push(
      <ReferenceArea
        key="optimal-max"
        {...areaBounds(x1, x2)}
        y1={yMin}
        y2={opt.hi}
        fill={OPTIMAL_FILL}
        fillOpacity={0.3}
        stroke={OPTIMAL_LINE}
        strokeOpacity={0.82}
        strokeWidth={2}
      />,
    )
  }
  if (showBands && opt?.kind === 'min' && ok(opt.lo) && ok(yMax)) {
    nodes.push(
      <ReferenceArea
        key="optimal-min"
        {...areaBounds(x1, x2)}
        y1={opt.lo}
        y2={yMax}
        fill={OPTIMAL_FILL}
        fillOpacity={0.3}
        stroke={OPTIMAL_LINE}
        strokeOpacity={0.82}
        strokeWidth={2}
      />,
    )
  }
  if (showLines && ok(p50)) {
    nodes.push(
      <ReferenceLine
        key="population-median"
        y={p50}
        stroke={POPULATION_LINE}
        strokeDasharray="8 4"
        strokeOpacity={0.95}
        strokeWidth={2.25}
        label={{ value: 'Median', fill: POPULATION_LINE, fontSize: 11, fontWeight: 700, position: 'right' }}
      />,
    )
  }
  if (showLines && opt?.kind === 'target' && ok(opt.lo)) {
    nodes.push(
      <ReferenceLine
        key="optimal-target"
        y={opt.lo}
        stroke={OPTIMAL_LINE}
        strokeDasharray="9 4"
        strokeOpacity={1}
        strokeWidth={2.5}
        label={{ value: 'Optimal', fill: OPTIMAL_LINE, fontSize: 11, fontWeight: 700, position: 'right' }}
      />,
    )
  }
  if (showLines && opt?.kind !== 'target' && ok(opt?.lo)) {
    nodes.push(
      <ReferenceLine key="optimal-low" y={opt.lo} stroke={OPTIMAL_LINE} strokeDasharray="9 4" strokeOpacity={0.9} strokeWidth={2.25} />,
    )
  }
  if (showLines && opt?.kind !== 'target' && ok(opt?.hi)) {
    nodes.push(
      <ReferenceLine
        key="optimal-high"
        y={opt.hi}
        stroke={OPTIMAL_LINE}
        strokeDasharray="9 4"
        strokeOpacity={0.9}
        strokeWidth={2.25}
        label={{ value: 'Optimal', fill: OPTIMAL_LINE, fontSize: 11, fontWeight: 700, position: 'right' }}
      />,
    )
  }

  return nodes
}

export function renderNormBands(norm, _metricUnit, domain, x1, x2) {
  return normElements({ norm, domain, layer: 'bands', x1, x2 })
}

export function renderNormLines(norm, _metricUnit, domain) {
  return normElements({ norm, domain, layer: 'lines' })
}

export function renderSeriesNormLines(series, norms, _metricUnit, _domain) {
  if (!series || !norms) return []
  const nodes = []
  for (const s of series) {
    const norm = norms[s.series_key]
    if (!norm) continue
    const opt = optimalBounds(norm)
    if (!opt) continue
    const ok = (v) => typeof v === 'number' && !isNaN(v)
    if (ok(opt.lo)) {
      nodes.push(
        <ReferenceLine
          key={`opt-lo-${s.key}`}
          y={opt.lo}
          stroke={s.color}
          strokeOpacity={0.55}
          strokeDasharray="6 4"
          strokeWidth={1.5}
          label={{ value: `${s.name} ${opt.kind === 'min' ? 'min' : 'opt'}`, fill: s.color, fontSize: 10, fontWeight: 600, position: 'insideRight', offset: 6 }}
        />,
      )
    }
    if (ok(opt.hi) && opt.hi !== opt.lo) {
      nodes.push(
        <ReferenceLine
          key={`opt-hi-${s.key}`}
          y={opt.hi}
          stroke={s.color}
          strokeOpacity={0.55}
          strokeDasharray="6 4"
          strokeWidth={1.5}
          label={{ value: `${s.name} max`, fill: s.color, fontSize: 10, fontWeight: 600, position: 'insideRight', offset: 6 }}
        />,
      )
    }
  }
  return nodes
}

export function expandDomainForSeriesNorms(domain, series, norms) {
  if (!series || !norms) return domain
  let lo = Array.isArray(domain) && typeof domain[0] === 'number' ? domain[0] : null
  let hi = Array.isArray(domain) && typeof domain[1] === 'number' ? domain[1] : null
  for (const s of series) {
    const norm = norms[s.series_key]
    if (!norm) continue
    const values = getNormDomainValues(norm)
    if (!values.length) continue
    for (const v of values) {
      if (lo == null || v < lo) lo = v
      if (hi == null || v > hi) hi = v
    }
  }
  if (lo == null || hi == null) return domain
  const pad = Math.max((hi - lo) * 0.04, 1)
  return [Math.max(0, lo - pad), hi + pad]
}

export default function NormChartOverlay(props) {
  return <>{normElements(props)}</>
}

export function NormLegend({ norm }) {
  if (!norm) return null
  const hasPopulation = !!norm.percentiles?.p50
  const hasOptimal = !!norm.optimal_range && norm.optimal_range.toLowerCase?.() !== 'n/a'
  if (!hasPopulation && !hasOptimal) return null
  return (
    <span className="norm-chart-legend">
      {hasOptimal && <span className="norm-legend-item optimal"><span />Optimal {norm.optimal_range}</span>}
      {hasPopulation && <span className="norm-legend-item median"><span />Median {norm.percentiles.p50}{norm.unit ? ` ${norm.unit}` : ''}</span>}
    </span>
  )
}
