const MONTH_SHORT = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

export function collectNumericKeys(data) {
  const keys = new Set()
  for (let i = 0; i < data.length; i++) {
    const d = data[i]
    for (const k in d) {
      if (typeof d[k] === 'number' && !isNaN(d[k])) keys.add(k)
    }
  }
  return [...keys]
}

export function smoothSMA(data, keys, window) {
  if (window <= 1 || data.length < window) return data
  const k = keys && keys.length ? keys : collectNumericKeys(data)
  return data.map((point, i) => {
    const start = Math.max(0, i - window + 1)
    const slice = data.slice(start, i + 1)
    const smoothed = { ...point }
    k.forEach((key) => {
      const vals = slice.map((d) => d[key]).filter((v) => v != null && !isNaN(v))
      if (vals.length > 0) smoothed[key] = vals.reduce((a, b) => a + b, 0) / vals.length
    })
    return smoothed
  })
}

export function fmtAxisNumber(v) {
  if (v == null || isNaN(v)) return ''
  const abs = Math.abs(v)
  if (abs >= 1e6) return `${(v / 1e6).toFixed(1).replace(/\.0$/, '')}M`
  if (abs >= 10000) return `${Math.round(v / 1000)}k`
  if (abs >= 1000) return `${(v / 1000).toFixed(1).replace(/\.0$/, '')}k`
  if (Number.isInteger(v)) return String(v)
  if (abs >= 10) return v.toFixed(0)
  return v.toFixed(1)
}

export function fmtChartDate(d) {
  if (!d) return ''
  const s = String(d)
  let mo, da
  const iso = s.match(/^(\d{4})-(\d{2})-(\d{2})/)
  if (iso) { mo = iso[2]; da = iso[3] }
  else {
    const dmy = s.match(/^(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})/)
    if (dmy) { mo = dmy[2]; da = dmy[1] }
  }
  if (!mo) return s
  const m = MONTH_SHORT[parseInt(mo, 10) - 1] || mo
  return `${parseInt(da, 10)} ${m}`
}

export function niceXTicks(data, count = 6) {
  if (!data || data.length <= count) return undefined
  return Math.max(1, Math.floor((data.length - 1) / (count - 1)))
}

function niceStep(rawStep) {
  if (!rawStep || rawStep <= 0 || !isFinite(rawStep)) return 1
  const mag = Math.pow(10, Math.floor(Math.log10(rawStep)))
  const norm = rawStep / mag
  if (norm <= 1) return mag
  if (norm <= 2) return 2 * mag
  if (norm <= 2.5) return 2.5 * mag
  if (norm <= 5) return 5 * mag
  return 10 * mag
}

export function niceDomain([min, max], count = 5) {
  if (typeof min !== 'number' || typeof max !== 'number' || isNaN(min) || isNaN(max)) return [min, max]
  if (min === max) {
    if (min === 0) return [0, 1]
    const pad = Math.abs(min) * 0.1
    min -= pad
    max += pad
  }
  const step = niceStep((max - min) / Math.max(1, count - 1))
  let lo = Math.floor(min / step) * step
  let hi = Math.ceil(max / step) * step
  if (min >= 0) lo = Math.max(0, lo)
  if (lo === hi) hi = lo + step
  return [lo, hi]
}

export function niceTicks(domain, count = 5) {
  if (!Array.isArray(domain) || typeof domain[0] !== 'number' || typeof domain[1] !== 'number') return undefined
  const [lo, hi] = domain
  const step = niceStep((hi - lo) / Math.max(1, count - 1))
  const ticks = []
  const start = Math.ceil(lo / step) * step
  for (let v = start; v <= hi + step * 0.25; v += step) {
    const rounded = Math.abs(v) < 1e-9 ? 0 : Number(v.toFixed(6))
    ticks.push(rounded)
    if (ticks.length > 8) break
  }
  return ticks.length >= 2 ? ticks : undefined
}

export function getDomain(data, keys, metricType) {
  const vals = []
  data.forEach((d) => keys.forEach((k) => {
    if (d[k] != null && !isNaN(d[k])) vals.push(d[k])
  }))
  if (vals.length === 0) return [0, 'auto']
  let min = Math.min(...vals)
  let max = Math.max(...vals)
  const pad = Math.max((max - min) * 0.12, 1)

  if (metricType === 'oxygen_saturation') {
    min = Math.max(85, min - 1); max = Math.min(100, max + 0.5)
  } else if (metricType === 'blood_pressure') {
    min = Math.max(40, min - 10); max = max + 10
  } else if (metricType.startsWith('heart_rate')) {
    min = Math.max(30, min - 5); max = max + 5
  } else if (metricType.startsWith('stress')) {
    min = Math.max(0, min - 5); max = Math.min(100, max + 5)
  } else if (metricType.startsWith('sleep') || metricType === 'sleep') {
    min = Math.max(0, min - pad); max = max + pad
  } else if (metricType.startsWith('skin_temperature') || metricType.startsWith('respiratory')) {
    min = min - pad; max = max + pad
  } else {
    min = Math.max(0, min - pad); max = max + pad
  }
  return [min, max]
}
