import { useRef, useCallback, useEffect, useMemo, useState } from 'react'
import {
  mutationKey,
  useDataVersion,
  useProcessingActions,
  useProcessingDocument,
  useProcessingVisuals,
} from '../context/ProcessingContext'
import { CloseButton } from './BaseModal'
import api from '../services/api'
import { logger } from '../services/logger'
import { getCategory, createCSSInjector } from './theme'
import { DURATION, EASING, initMotion } from './motion'
import ScratchPadVisualCard, { getScratchPadVisual } from './ScratchPadVisual'
import useDragReorder from '../hooks/useDragReorder'

const CSS = `
.scratchpad-panel{position:fixed;left:0;top:0;bottom:0;width:var(--scratchpad-width,460px);max-width:92vw;background:rgba(7,11,20,.92);-webkit-backdrop-filter:blur(24px);backdrop-filter:blur(24px);border-right:1px solid var(--border);z-index:10001;display:flex;flex-direction:column;transform:translateX(-100%);transition:transform ${DURATION.slow}ms ${EASING.easeOut};box-shadow:8px 0 40px rgba(0,0,0,.5);pointer-events:none}
.scratchpad-panel.open{transform:translateX(0);pointer-events:auto}
.sp-resize-handle{position:absolute;top:0;right:-4px;bottom:0;width:10px;cursor:col-resize;z-index:6;touch-action:none}
.sp-resize-handle::after{content:'';position:absolute;top:50%;right:4px;transform:translateY(-50%);width:3px;height:48px;border-radius:3px;background:var(--border-visible);opacity:.45;transition:opacity var(--transition),background var(--transition),height var(--transition)}
.sp-resize-handle:hover::after,.sp-resize-handle.dragging::after{opacity:1;background:var(--accent);height:72px}
.sp-resizing .scratchpad-panel{transition:none;user-select:none}
.sp-header{display:flex;align-items:center;justify-content:space-between;padding:1rem 1.25rem;border-bottom:1px solid var(--border);flex-shrink:0}
.sp-heading{font-size:1rem;font-weight:600;color:var(--text);display:flex;align-items:center;gap:.5rem;margin:0}
.sp-icon{font-size:1.1rem}
.sp-badge{background:var(--accent);color:#070b14;font-size:.7rem;font-weight:700;padding:1px 7px;border-radius:10px;line-height:1.5}
.sp-header-actions{display:flex;gap:.5rem;align-items:center}
.sp-body{flex:1;overflow-y:auto;padding:1rem 1.25rem;display:flex;flex-direction:column;gap:1rem}
.sp-empty{color:var(--text-muted);font-size:.85rem;text-align:center;padding:3rem 1rem}
.sp-fab{position:fixed;left:1rem;bottom:50%;transform:translateY(50%);background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);padding:.6rem 1rem;color:var(--text);font-size:.85rem;cursor:pointer;box-shadow:0 4px 24px rgba(0,0,0,.4);-webkit-backdrop-filter:blur(16px);backdrop-filter:blur(16px);transition:background var(--transition);z-index:1199}
.sp-fab:hover{background:rgba(30,40,65,.85)}
.sp-fab-count{background:var(--accent);color:#070b14;font-size:.65rem;font-weight:700;padding:0 5px;border-radius:8px;margin-left:.3rem}
@media (max-width: 768px) {
  .scratchpad-panel{width:100vw;max-width:100vw}
  .sp-fab{left:calc(1rem + env(safe-area-inset-left, 0px))}
}
@media (prefers-reduced-motion:reduce){.scratchpad-panel,.sp-fab{transition:none}}
`

const inject = createCSSInjector(CSS)

function visualFromDocument(doc) {
  const visual = getScratchPadVisual(doc?.extracted_data)
  if (!visual) return null
  return {
    ...visual,
    document_id: doc.id,
    document_type: doc.document_type,
    expires_at: doc.extracted_data?._expires_at,
    document: doc,
  }
}

function isExpiredVisual(visual) {
  if (!visual?.expires_at) return false
  const expiresAt = Date.parse(visual.expires_at)
  return Number.isFinite(expiresAt) && expiresAt <= Date.now()
}

export default function ScratchPad({ mobile }) {
  inject()
  initMotion()
  const { visuals, clearVisuals, removeVisual, scratchPadOpen, toggleScratchPad } = useProcessingVisuals()
  const { mutateAction } = useProcessingActions()
  const { setOpenDocument } = useProcessingDocument()
  const documentsVersion = useDataVersion('documents')
  const [storedVisuals, setStoredVisuals] = useState([])
  const open = mobile ? true : scratchPadOpen
  const touchStart = useRef(null)
  const [resizing, setResizing] = useState(false)

  useEffect(() => {
    const saved = parseInt(localStorage.getItem('scratchpad-width') || '', 10)
    if (!Number.isFinite(saved)) return
    const max = Math.min(window.innerWidth * 0.8, 860)
    document.documentElement.style.setProperty('--scratchpad-width', `${Math.max(340, Math.min(saved, max))}px`)
  }, [])

  const startResize = useCallback((e) => {
    e.preventDefault()
    setResizing(true)
    document.documentElement.classList.add('sp-resizing')
    const clamp = (px) => Math.max(340, Math.min(px, Math.min(window.innerWidth * 0.8, 860)))
    let raf = 0
    let lastX = 0
    const onMove = (ev) => {
      lastX = ev.clientX
      if (raf) return
      raf = requestAnimationFrame(() => {
        raf = 0
        document.documentElement.style.setProperty('--scratchpad-width', `${clamp(lastX)}px`)
      })
    }
    const onUp = (ev) => {
      if (raf) cancelAnimationFrame(raf)
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      document.documentElement.classList.remove('sp-resizing')
      setResizing(false)
      localStorage.setItem('scratchpad-width', String(clamp(ev.clientX)))
    }
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
  }, [])

  useEffect(() => {
    let cancelled = false
    api.get('/documents/', { params: { document_type: 'scratchpad' } })
      .then((res) => {
        if (cancelled) return
        setStoredVisuals((res.data || []).map(visualFromDocument).filter(Boolean))
      })
      .catch((err) => logger.warn('Scratch pad load failed', err))
    return () => { cancelled = true }
  }, [documentsVersion])

  const visibleVisuals = useMemo(() => {
    const seen = new Set()
    return [...visuals, ...storedVisuals].filter((visual) => {
      if (isExpiredVisual(visual)) return false
      const key = visual.document_id || visual._id || visual._key
      if (!key || seen.has(key)) return false
      seen.add(key)
      return true
    })
  }, [storedVisuals, visuals])

  const { sortByOrder, getReorderProps } = useDragReorder('scratchpad-order')
  const ordered = useMemo(() => sortByOrder(visibleVisuals.map((item, index) => ({
    item,
    key: String(item.document_id || item._id || item._key || index),
    index,
  }))), [sortByOrder, visibleVisuals])
  const orderedKeys = useMemo(() => ordered.map((entry) => entry.key), [ordered])

  const openVisual = useCallback(async (visual) => {
    if (visual.document) {
      setOpenDocument(visual.document)
      return
    }
    if (!visual.document_id) return
    try {
      const res = await api.get(`/documents/${visual.document_id}`)
      setOpenDocument(res.data)
    } catch (err) {
      logger.warn('Scratch pad document open failed', err)
    }
  }, [setOpenDocument])

  const removeScratchPadVisual = useCallback(async (visual) => {
    const localId = visual._id || visual._key || visual.document_id
    removeVisual(localId)
    if (!visual.document_id) return
    setStoredVisuals((prev) => prev.filter((item) => item.document_id !== visual.document_id))
    try {
      await mutateAction({
        key: mutationKey('document', visual.document_id),
        entity: 'document',
        id: visual.document_id,
        action: 'delete',
        label: 'scratch pad file',
        scopes: ['documents', 'sources'],
        request: () => api.delete(`/documents/${visual.document_id}`),
        toast: false,
      })
    } catch (err) {
      logger.warn('Scratch pad remove failed', err)
    }
  }, [mutateAction, removeVisual])

  const clearScratchPad = useCallback(async () => {
    const docs = visibleVisuals.filter((visual) => visual.document_id)
    clearVisuals()
    setStoredVisuals([])
    await Promise.allSettled(docs.map((visual) => removeScratchPadVisual(visual)))
  }, [clearVisuals, removeScratchPadVisual, visibleVisuals])

  const onTouchStart = useCallback((e) => {
    if (e.touches.length === 1) {
      touchStart.current = { x: e.touches[0].clientX, y: e.touches[0].clientY }
    }
  }, [])

  const onTouchEnd = useCallback((e) => {
    if (!touchStart.current || !open) return
    const dx = (e.changedTouches[0]?.clientX || 0) - touchStart.current.x
    const dy = Math.abs((e.changedTouches[0]?.clientY || 0) - touchStart.current.y)
    if (dx > 80 && Math.abs(dx) > dy * 2) toggleScratchPad()
    touchStart.current = null
  }, [open, toggleScratchPad])

  if (mobile) {
    return (
      <div style={{ position: 'absolute', inset: 0, display: 'flex', flexDirection: 'column', background: 'var(--bg)', paddingTop: 'env(safe-area-inset-top,0px)', paddingBottom: 'env(safe-area-inset-bottom,0px)' }}>
        <div className="sp-header" style={{ borderBottom: '1px solid var(--border)' }}>
          <h3 className="sp-heading">
            {(() => { const SpIcon = getCategory('scratchpad').icon; return <span className="sp-icon"><SpIcon size={18} /></span> })()} Scratch Pad
            <span className="sp-badge">{visibleVisuals.length}</span>
          </h3>
          {visibleVisuals.length > 0 && (
            <div className="sp-header-actions">
              <button className="btn-ghost btn-small" onClick={clearScratchPad}>Clear</button>
            </div>
          )}
        </div>
        <div className="sp-body">
          {visibleVisuals.length === 0 ? (
            <p className="sp-empty">No visuals yet. Ask the AI to show you something!</p>
          ) : (
            ordered.map(({ item: v, key }) => (
              <ScratchPadVisualCard
                key={key}
                visual={v}
                onOpen={() => openVisual(v)}
                onRemove={() => removeScratchPadVisual(v)}
                reorder={getReorderProps(key, orderedKeys)}
              />
            ))
          )}
        </div>
      </div>
    )
  }

  return (
    <div
      className={`scratchpad-panel${open ? ' open' : ''}`}
      onTouchStart={onTouchStart}
      onTouchEnd={onTouchEnd}
    >
      {open && <div className={`sp-resize-handle${resizing ? ' dragging' : ''}`} onPointerDown={startResize} aria-hidden="true" />}
      <div className="sp-header">
        <h3 className="sp-heading">
          {(() => { const SpIcon = getCategory('scratchpad').icon; return <span className="sp-icon"><SpIcon size={18} /></span> })()} Scratch Pad
          <span className="sp-badge">{visibleVisuals.length}</span>
        </h3>
        <div className="sp-header-actions">
          {visibleVisuals.length > 0 && (
            <button className="btn-ghost btn-small" onClick={clearScratchPad}>Clear</button>
          )}
          <CloseButton onClick={toggleScratchPad} />
        </div>
      </div>

      {open && (
        <div className="sp-body">
          {visibleVisuals.length === 0 ? (
            <p className="sp-empty">No visuals yet. Ask the AI to show you something!</p>
          ) : (
            ordered.map(({ item: v, key }) => (
              <ScratchPadVisualCard
                key={key}
                visual={v}
                onOpen={() => openVisual(v)}
                onRemove={() => removeScratchPadVisual(v)}
                reorder={getReorderProps(key, orderedKeys)}
              />
            ))
          )}
        </div>
      )}

      {!open && visibleVisuals.length > 0 && (
        <button className="sp-fab" onClick={toggleScratchPad}>
          {(() => { const SpIcon = getCategory('scratchpad').icon; return <><SpIcon size={18} /> <span className="sp-fab-count">{visibleVisuals.length}</span></> })()}
        </button>
      )}
    </div>
  )
}
