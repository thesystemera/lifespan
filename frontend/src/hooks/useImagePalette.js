import { useEffect, useState } from 'react'

const cache = new Map()

function hueOf(r, g, b) {
  const max = Math.max(r, g, b)
  const min = Math.min(r, g, b)
  const d = max - min
  if (d === 0) return 0
  let h
  if (max === r) h = ((g - b) / d) % 6
  else if (max === g) h = (b - r) / d + 2
  else h = (r - g) / d + 4
  h *= 60
  return h < 0 ? h + 360 : h
}

function hueDistance(a, b) {
  const d = Math.abs(a - b) % 360
  return d > 180 ? 360 - d : d
}

function toHex({ r, g, b, n }) {
  const rr = Math.round(r / n)
  const gg = Math.round(g / n)
  const bb = Math.round(b / n)
  return { hex: `#${[rr, gg, bb].map((x) => x.toString(16).padStart(2, '0')).join('')}`, hue: hueOf(rr, gg, bb) }
}

function extractPalette(img) {
  const size = 36
  const canvas = document.createElement('canvas')
  canvas.width = size
  canvas.height = size
  const ctx = canvas.getContext('2d', { willReadFrequently: true })
  if (!ctx) return null
  ctx.drawImage(img, 0, 0, size, size)
  let data
  try {
    data = ctx.getImageData(0, 0, size, size).data
  } catch {
    return null
  }
  const buckets = new Map()
  for (let i = 0; i < data.length; i += 4) {
    const r = data[i]
    const g = data[i + 1]
    const b = data[i + 2]
    const a = data[i + 3]
    if (a < 128) continue
    const max = Math.max(r, g, b)
    const min = Math.min(r, g, b)
    const light = max / 255
    const sat = max === 0 ? 0 : (max - min) / max
    if (light > 0.9 || light < 0.14 || sat < 0.28) continue
    const key = `${r >> 4}:${g >> 4}:${b >> 4}`
    const bucket = buckets.get(key) || { r: 0, g: 0, b: 0, n: 0, sat: 0 }
    bucket.r += r
    bucket.g += g
    bucket.b += b
    bucket.n += 1
    bucket.sat += sat
    buckets.set(key, bucket)
  }
  const ranked = [...buckets.values()]
    .map((bucket) => ({ ...bucket, score: bucket.n * (bucket.sat / bucket.n) }))
    .sort((a, b) => b.score - a.score)
  if (!ranked.length) return null
  const primary = toHex(ranked[0])
  let secondary = null
  for (let i = 1; i < ranked.length; i++) {
    const candidate = toHex(ranked[i])
    if (hueDistance(candidate.hue, primary.hue) > 35) {
      secondary = candidate
      break
    }
  }
  return { primary: primary.hex, secondary: (secondary || primary).hex }
}

export default function useImagePalette(src, fallback) {
  const [palette, setPalette] = useState(() => {
    if (src && cache.has(src)) return cache.get(src) || { primary: fallback, secondary: fallback }
    return { primary: fallback, secondary: fallback }
  })

  useEffect(() => {
    const fb = { primary: fallback, secondary: fallback }
    if (!src) {
      setPalette(fb)
      return undefined
    }
    if (cache.has(src)) {
      setPalette(cache.get(src) || fb)
      return undefined
    }
    let cancelled = false
    const img = new Image()
    img.crossOrigin = 'anonymous'
    img.onload = () => {
      if (cancelled) return
      const result = extractPalette(img)
      cache.set(src, result)
      setPalette(result || fb)
    }
    img.onerror = () => {
      if (cancelled) return
      cache.set(src, null)
      setPalette(fb)
    }
    img.src = src
    return () => { cancelled = true }
  }, [src, fallback])

  return palette
}
