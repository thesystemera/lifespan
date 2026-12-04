import { useState, useEffect } from 'react'
import api from '../services/api'
import Tooltip from './Tooltip'
import { logger } from '../services/logger'
import { getCategory as getCategoryMeta, createCSSInjector } from './theme'
import { ANIM, initMotion } from './motion'

const CSS = `
.doc-thumb{border-radius:var(--radius-sm);overflow:hidden;flex-shrink:0;position:relative;background:var(--surface);border:1px solid var(--border);display:flex;align-items:center;justify-content:center}
.doc-thumb-sm{border-radius:8px}
.doc-thumb-md{border-radius:10px}
.doc-thumb-lg{border-radius:12px}
.doc-thumb-img{width:100%;height:100%;object-fit:cover;display:block}
.doc-thumb-img.contain{object-fit:contain;background:rgba(0,0,0,.2)}
.doc-thumb-skeleton{width:100%;height:100%;background:linear-gradient(90deg,var(--surface) 25%,var(--surface-raised) 50%,var(--surface) 75%);background-size:200% 100%;animation:${ANIM.shimmer} 1.4s infinite ease-in-out}
.doc-thumb-fallback{display:flex;align-items:center;justify-content:center;background:var(--surface)}
.doc-thumb-status{position:absolute;right:4px;bottom:4px;width:18px;height:18px;border-radius:50%;display:flex;align-items:center;justify-content:center;background:rgba(6,16,28,.84);border:1px solid rgba(255,255,255,.14)}
.doc-thumb-status::after{content:'';width:7px;height:7px;border-radius:50%;background:var(--accent);box-shadow:0 0 10px var(--accent)}
`

const inject = createCSSInjector(CSS)


const SIZE_MAP = {
  sm: { px: 40, cls: 'doc-thumb-sm' },
  md: { px: 100, cls: 'doc-thumb-md' },
  lg: { px: 280, cls: 'doc-thumb-lg' },
}

const THUMB_CACHE_LIMIT = 150
const thumbCache = new Map()
const thumbInflight = new Map()

function evictThumbs() {
  for (const [key, entry] of thumbCache) {
    if (thumbCache.size <= THUMB_CACHE_LIMIT) return
    if (entry.refs > 0) continue
    URL.revokeObjectURL(entry.url)
    thumbCache.delete(key)
  }
}

function peekThumb(key) {
  const entry = key ? thumbCache.get(key) : null
  if (!entry) return null
  thumbCache.delete(key)
  thumbCache.set(key, entry)
  return entry.url
}

function retainThumb(key) {
  const entry = thumbCache.get(key)
  if (!entry) return null
  entry.refs += 1
  peekThumb(key)
  evictThumbs()
  return entry.url
}

function releaseThumb(key) {
  const entry = thumbCache.get(key)
  if (!entry) return
  entry.refs = Math.max(0, entry.refs - 1)
  evictThumbs()
}

function loadThumb(key, fetchUrl) {
  if (thumbCache.has(key)) return Promise.resolve()
  const pending = thumbInflight.get(key)
  if (pending) return pending
  const request = api.get(fetchUrl, { responseType: 'blob' })
    .then((res) => {
      thumbCache.set(key, { url: URL.createObjectURL(res.data), refs: 0 })
    })
    .finally(() => thumbInflight.delete(key))
  thumbInflight.set(key, request)
  return request
}

function thumbKey(fetchUrl, doc) {
  return fetchUrl ? `${fetchUrl}|${doc?.updated_at || ''}` : null
}

export default function DocThumbnail({ document: doc, size = 'md', fill = false, fit = 'cover', poll = false, className = '' }) {
  inject()
  initMotion()
  const previewUrl = doc?._previewUrl || doc?.preview_url || null
  const apiPath = doc?.thumbnail_url || (doc?.id ? `/documents/${doc.id}/thumbnail` : null)
  const fetchUrl = apiPath ? `${apiPath}?size=${size}` : null
  const cacheKey = thumbKey(fetchUrl, doc)
  const [cachedUrl] = useState(() => peekThumb(cacheKey))
  const [state, setState] = useState(cachedUrl ? 'loaded' : previewUrl ? 'preview' : 'loading')
  const [blobUrl, setBlobUrl] = useState(cachedUrl || previewUrl)
  const cfg = SIZE_MAP[size] || SIZE_MAP.md

  useEffect(() => {
    if (previewUrl && !peekThumb(cacheKey)) {
      setBlobUrl(previewUrl)
      setState('preview')
    }
    if (!fetchUrl) {
      setState(previewUrl ? 'preview' : 'error')
      return
    }

    let cancelled = false
    let timer = null
    let attempts = 0
    let retainedKey = null

    const fetchThumb = () => {
      loadThumb(cacheKey, fetchUrl)
        .then(() => {
          if (cancelled) return
          const url = retainThumb(cacheKey)
          if (!url) {
            fetchThumb()
            return
          }
          retainedKey = cacheKey
          setBlobUrl(url)
          setState('loaded')
        })
        .catch((err) => {
          if (cancelled) return
          if (poll && attempts < 24) {
            attempts += 1
            setState(previewUrl ? 'preview' : 'loading')
            timer = setTimeout(fetchThumb, attempts < 6 ? 600 : 1200)
            return
          }
          logger.warn('DocThumbnail fetch failed', {
            url: fetchUrl,
            docId: doc?.id,
            docType: doc?.document_type,
            status: err.response?.status,
          })
          setState(previewUrl ? 'preview' : 'error')
        })
    }

    fetchThumb()

    return () => {
      cancelled = true
      if (timer) clearTimeout(timer)
      if (retainedKey) releaseThumb(retainedKey)
    }
  }, [cacheKey, fetchUrl, doc?.id, doc?.document_type, previewUrl, poll])

  if ((!apiPath && !previewUrl) || state === 'error') {
    return <FallbackIcon doc={doc} size={fill ? undefined : cfg.px} fill={fill} className={className} />
  }

  return (
    <div
      className={`doc-thumb ${cfg.cls} ${className}`.trim()}
      style={fill ? { width: '100%', height: '100%' } : { width: cfg.px, height: cfg.px }}
    >
      {state === 'loading' && <div className="doc-thumb-skeleton" />}
      {(state === 'loaded' || state === 'preview') && blobUrl && (
        <img src={blobUrl} alt="" className={`doc-thumb-img ${fit === 'contain' ? 'contain' : ''}`.trim()} />
      )}
      {state === 'preview' && apiPath && <span className="doc-thumb-status" aria-hidden="true" />}
    </div>
  )
}

function FallbackIcon({ doc, size, fill, className = '' }) {
  const docType = doc?.document_type || 'other'
  const meta = getCategoryMeta(docType)
  const Icon = meta.icon
  const resolvedSize = size || 100
  const fontSize = resolvedSize > 100 ? `${resolvedSize * 0.35}px` : `${resolvedSize * 0.5}px`

  return (
    <div
      className={`doc-thumb doc-thumb-fallback ${className}`.trim()}
      style={fill ? { width: '100%', height: '100%', fontSize } : { width: resolvedSize, height: resolvedSize, fontSize }}
    >
      <Tooltip content={meta.label}>
        <Icon size={fontSize ? parseInt(fontSize) || 20 : 20} />
      </Tooltip>
    </div>
  )
}
