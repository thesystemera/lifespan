import { Children, cloneElement, isValidElement, memo, useEffect, useMemo, useRef, useState } from 'react'
import { GripVertical, Trash2, Loader, RefreshCw, Pencil, Pause, Play } from 'lucide-react'
import Tooltip from './Tooltip'
import { ANIM, DURATION, EASING, initMotion } from './motion'
import { getCategory, createCSSInjector } from './theme'
import useDragReorder from '../hooks/useDragReorder'

const CSS = `
.tile{background:rgba(20,28,50,.55);-webkit-backdrop-filter:blur(8px);backdrop-filter:blur(8px);border:1px solid var(--border);border-radius:var(--radius);overflow:hidden;position:relative;min-height:0;aspect-ratio:1/1;box-shadow:var(--shadow),inset 0 1px 0 rgba(255,255,255,.045);transition:border-color var(--transition),box-shadow var(--transition),transform ${DURATION.quick}ms ${EASING.easeOut},opacity ${DURATION.quick}ms ${EASING.easeOut};animation:${ANIM.cardEnter} ${DURATION.slow}ms ${EASING.easeOut} both;will-change:transform}
.tile[data-category]{border-color:color-mix(in srgb,var(--tile-color,#5eead4) 40%,rgba(255,255,255,.06));background:linear-gradient(145deg,color-mix(in srgb,var(--tile-color,#5eead4) 22%,rgba(18,25,45,.30)) 0%,color-mix(in srgb,var(--tile-color,#5eead4) 6%,rgba(12,18,35,.55)) 100%);--text-secondary:color-mix(in srgb,var(--tile-color,#5eead4) 45%,#d2d9e0);--text-muted:color-mix(in srgb,var(--tile-color,#5eead4) 36%,#aab4bf)}
.tile[data-category]::before{content:'';position:absolute;top:0;left:0;right:0;height:2px;background:linear-gradient(90deg,transparent 0%,var(--tile-color) 20%,var(--tile-color) 80%,transparent 100%);opacity:.55;transition:opacity var(--transition),height ${DURATION.normal}ms;border-radius:var(--radius) var(--radius) 0 0;z-index:1}
.tile[data-category]:hover::before{opacity:1;height:3px}
.tile[data-category] h4,.tile[data-category] .tile-header h4,.tile[data-category] .trigger-name{color:var(--tile-color)}
.tile-inner{position:relative;z-index:1;height:100%;display:flex;flex-direction:column;min-height:0;padding-block:var(--tile-chrome-top-space,0) var(--tile-chrome-bottom-space,0)}
.tile-backdrop{position:absolute;inset:0;z-index:0;pointer-events:none}
.tile-backdrop-split{position:absolute;z-index:0;pointer-events:none;top:var(--bd-top,50%);left:var(--bd-left,50%);width:var(--bd-size,64%);aspect-ratio:1;overflow:visible;transform:translate(-50%,-50%) rotate(var(--bd-rotate,-8deg));transition:transform ${DURATION.glacial}ms ${EASING.easeOut}}
.tile-backdrop-split::before{content:'';position:absolute;inset:-30%;background:radial-gradient(circle at center,color-mix(in srgb,var(--tile-color,#5eead4) 20%,transparent) 0%,transparent 65%);opacity:0.6;transition:opacity ${DURATION.glacial}ms ${EASING.ease}}
.tile-backdrop-back,.tile-backdrop-front{position:absolute;inset:0;width:100%;height:100%;display:block}
.tile-backdrop-back{color:var(--tile-color,#5eead4);opacity:0.14;transition:opacity var(--transition)}
.tile-backdrop-front{color:#fff;opacity:0.06;transform:translate(var(--bd-split,-7%),var(--bd-split,-7%));transition:opacity var(--transition),transform ${DURATION.glacial}ms ${EASING.easeOut}}
.tile.w-quarter .tile-backdrop-split{--bd-size:84%}
.tile.w-half .tile-backdrop-split{--bd-size:54%}
.tile.w-full .tile-backdrop-split{--bd-size:72%}
.tile.w-max .tile-backdrop-split{--bd-size:36%}
.tile:hover .tile-backdrop-split{transform:translate(-50%,-50%) rotate(var(--bd-rotate,-8deg)) scale(1.1)}
.tile:hover .tile-backdrop-split::before{opacity:1}
.tile:hover .tile-backdrop-back{opacity:0.22}
.tile:hover .tile-backdrop-front{opacity:0.09;transform:translate(var(--bd-split-hover,-13%),var(--bd-split-hover,-13%))}
@media(prefers-reduced-motion:reduce){.tile-backdrop-split,.tile-backdrop-back,.tile-backdrop-front,.tile-backdrop-split::before{transition:none}.tile:hover .tile-backdrop-split{transform:translate(-50%,-50%) rotate(var(--bd-rotate,-8deg))}}
.tile-watermark{position:absolute;right:-3%;bottom:-5%;width:var(--wm-size,42%);aspect-ratio:1;opacity:.09;pointer-events:none;z-index:0;transform:rotate(-8deg);transition:opacity ${DURATION.slow}ms,transform ${DURATION.slow}ms ${EASING.easeSoft}}
.tile-watermark svg{width:100%;height:100%;display:block}
.tile.w-quarter .tile-watermark{--wm-size:58%}
.tile.w-half .tile-watermark{--wm-size:36%}
.tile.w-full .tile-watermark{--wm-size:50%}
.tile.w-max .tile-watermark{--wm-size:28%}
.tile-watermarked:hover .tile-watermark{opacity:.16;transform:rotate(-5deg) scale(1.04)}
.tile:hover{border-color:var(--border-visible);box-shadow:var(--shadow-lg),inset 0 1px 0 rgba(255,255,255,.045);transform:scale(1.01)}
.tile[data-category]:hover{border-color:color-mix(in srgb,var(--tile-color,#5eead4) 55%,rgba(255,255,255,.06));box-shadow:var(--shadow-lg),0 0 22px color-mix(in srgb,var(--tile-color,#5eead4) 16%,transparent),inset 0 1px 0 rgba(255,255,255,.045)}
.tile.tile-clickable{cursor:pointer}
.tile.tile-clickable:active{transform:scale(.995)}
.tile.tile-clickable:focus-visible{outline:none;box-shadow:var(--shadow-lg),0 0 0 2px color-mix(in srgb,var(--tile-color,#5eead4) 55%,transparent)}
.tile.tile-drop-target{border-color:var(--accent);box-shadow:0 0 0 1px rgba(94,234,212,.35),var(--shadow-lg)}
.tile.tile-drop-target::after{content:'';position:absolute;inset:7px;border:1px dashed rgba(94,234,212,.6);border-radius:calc(var(--radius) - 4px);pointer-events:none;z-index:3;animation:${ANIM.dropTargetPulse} 1s ease-in-out infinite}
.tile.tile-dragging{opacity:.55;transform:scale(.98)}
.tile.tile-pending{opacity:.52;filter:saturate(.65);pointer-events:none}
.tile.tile-pending:hover{transform:none;box-shadow:none}
.tile-pending-badge{border:1px solid color-mix(in srgb,var(--tile-color,var(--accent)) 45%,var(--border));background:rgba(12,18,35,.82);color:var(--text);border-radius:999px;padding:.18rem .48rem;font-size:.68rem;font-weight:600;letter-spacing:.02em;box-shadow:var(--shadow-sm)}
.tile.tile-entering{animation:${ANIM.cardEnter} ${DURATION.slow}ms ${EASING.easeOut} both}
.tile.tile-present{animation:none}
.tile.tile-leaving{animation:${ANIM.tileExit} ${DURATION.slow}ms ${EASING.easeSoft} forwards;pointer-events:none}
.tile.w-half{grid-column:span 2;min-height:0;aspect-ratio:2/1}
.tile.w-full{grid-column:span 2;grid-row:span 2;min-height:0;aspect-ratio:1/1}
.tile.w-max{grid-column:1/-1;grid-row:span 2;aspect-ratio:auto}
.tile-grid-hoverable{display:flex;flex-wrap:nowrap;align-items:stretch}
.tile-grid-hoverable>.tile{flex:1 1 0%;min-width:0;transition:flex-grow ${DURATION.slow}ms ${EASING.easeSoft},border-color var(--transition),box-shadow var(--transition),transform ${DURATION.quick}ms ${EASING.easeOut}}
.tile-grid-hoverable>.tile:hover{transform:none}
.tile-grid-hoverable>.tile.w-half{flex-grow:2;flex-shrink:0}
.tile-grid-hoverable>.tile.w-full{flex-grow:2;flex-shrink:0}
.tile-grid-hoverable>.tile.w-max{flex-basis:100%;flex-grow:0;flex-shrink:0}
.tile-grid-hoverable>.tile.tile-hovered:not(.w-half):not(.w-full):not(.w-max){flex-grow:3;flex-shrink:0}
.tile-position-container{position:absolute;z-index:4;display:flex;gap:.22rem;align-items:center;opacity:0;transition:opacity var(--transition);pointer-events:none}
.tile-position-container[data-position="top-left"]{top:.25rem;left:.25rem}
.tile-position-container[data-position="top-right"]{top:.25rem;right:.25rem}
.tile-position-container[data-position="bottom-left"]{bottom:.25rem;left:.25rem}
.tile-position-container[data-position="bottom-right"]{bottom:.25rem;right:.25rem}
.tile:hover .tile-position-container,.tile:focus-within .tile-position-container{opacity:1;pointer-events:auto}
.tile-position-container[data-visible="true"]{opacity:1;pointer-events:auto}
.tile-action-wrap{display:inline-flex;transition:opacity var(--transition)}
.tile:hover .tile-action-wrap,.tile:focus-within .tile-action-wrap{opacity:1;pointer-events:auto}
.tile-action-btn{background:var(--surface-raised);border:1px solid var(--border);color:var(--text-muted);cursor:pointer;font-size:.8rem;padding:.2rem .4rem;border-radius:var(--radius-sm);line-height:1;display:inline-flex;align-items:center;transition:color var(--transition),background var(--transition)}
.tile-action-btn:hover{color:var(--text);background:rgba(18,25,45,.88)}
.tile-action-btn.tile-action-danger:hover{color:var(--danger)}
.tile-action-btn[data-grab="true"]{cursor:grab}
.tile-action-btn[data-grab="true"]:active{cursor:grabbing}
.tile-action-btn:disabled{cursor:not-allowed;opacity:.35;color:var(--text-muted)}
.tile-action-btn:disabled:hover{background:var(--surface-raised);color:var(--text-muted)}
.tile-action-btn svg{vertical-align:middle}
.tile-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(var(--tile-min,280px),1fr));grid-auto-rows:minmax(160px,auto);gap:var(--tile-gap,.875rem);grid-auto-flow:dense;align-items:stretch}
.tile-grid .tile:nth-child(1){animation-delay:0s}
.tile-grid .tile:nth-child(2){animation-delay:.06s}
.tile-grid .tile:nth-child(3){animation-delay:.12s}
.tile-grid .tile:nth-child(4){animation-delay:.18s}
.tile-grid .tile:nth-child(5){animation-delay:.24s}
.btn-delete-icon{background:none;border:none;color:var(--text-muted);cursor:pointer;padding:.25rem;font-size:.9rem;line-height:1;border-radius:var(--radius-sm);transition:opacity ${DURATION.quick}ms,color ${DURATION.quick}ms}
.btn-delete-icon:hover{color:var(--danger)}
.btn-delete-icon:disabled{cursor:not-allowed;opacity:.35;color:var(--text-muted)}
.btn-delete-icon svg{vertical-align:middle}
.accordion-icon{vertical-align:middle;margin-right:.15rem}
.spinner-icon{animation:${ANIM.spin} 1.5s linear infinite}
@media (prefers-reduced-motion:reduce){.tile,.tile.tile-entering,.tile.tile-leaving{animation:none;transition:border-color var(--transition),box-shadow var(--transition)}.tile:hover{transform:none}.tile-watermark{transition:none}.tile-watermarked:hover .tile-watermark{transform:rotate(-8deg)}}
.tile-spectrum-edge{position:absolute;left:0;top:0;bottom:0;width:7px;background:linear-gradient(to top,hsl(0,85%,42%) 0%,hsl(30,90%,48%) 25%,hsl(52,95%,48%) 50%,hsl(140,55%,42%) 75%,hsl(160,80%,38%) 100%);z-index:2}
.tile-spectrum-edge .tile-spectrum-dot{position:absolute;left:50%;width:13px;height:13px;border-radius:50%;background:#fff;border:2px solid rgba(0,0,0,.5);transform:translate(-50%,50%);z-index:3;transition:bottom .8s ease}
@media(max-width:768px){.tile-grid{grid-template-columns:repeat(2,1fr);--tile-gap:0.6rem}.tile{aspect-ratio:1;min-height:0}.tile.w-half,.tile.w-full,.tile.w-max{grid-column:1/-1;aspect-ratio:auto}.tile.w-full,.tile.w-max{grid-row:span 2}.tile-grid-compact{grid-template-columns:repeat(4,1fr);grid-auto-rows:auto;--tile-gap:0.4rem}.tile-grid-hoverable>.tile{flex-basis:calc(50% - 0.3rem);aspect-ratio:1;min-height:0}.tile-grid-hoverable>.tile.w-half,.tile-grid-hoverable>.tile.w-full,.tile-grid-hoverable>.tile.w-max{flex:0 0 100%;aspect-ratio:auto}.tile-grid-hoverable>.tile.tile-hovered:not(.w-half):not(.w-full):not(.w-max){flex:0 0 100%;aspect-ratio:auto}}
`

const inject = createCSSInjector(CSS)

const TILE_STAGGER_MS = 620
const TILE_EXIT_MS = DURATION.slow
const TILE_ACTION_POSITIONS = ['top-left', 'top-right', 'bottom-left', 'bottom-right']

export const DeleteButton = memo(function DeleteButton({ className = '', label, tooltip, title, ...rest }) {
  inject()
  initMotion()
  const btn = (
    <button
      className={`btn-delete-icon ${className}`.trim()}
      {...rest}
    ><Trash2 size={14} />{label ? ` ${label}` : ''}</button>
  )
  return tooltip || title ? <Tooltip content={tooltip || title}>{btn}</Tooltip> : btn
})

function backdropSeed() {
  const r = () => Math.random()
  const rotate = -18 + Math.floor(r() * 36)
  const splitRest = -(5 + Math.floor(r() * 7))
  const splitHover = Math.round(splitRest * 2)
  const leftPct = 30 + Math.floor(r() * 38)
  const topPct = 28 + Math.floor(r() * 38)
  return {
    '--bd-rotate': `${rotate}deg`,
    '--bd-left': `${leftPct}%`,
    '--bd-top': `${topPct}%`,
    '--bd-split': `${splitRest}%`,
    '--bd-split-hover': `${splitHover}%`,
  }
}

export const Tile = memo(function Tile({
  id,
  width = 'quarter',
  category,
  onRemove,
  onRefresh,
  refreshLabel = 'Refresh',
  refreshTooltip = '',
  refreshLoading = false,
  refreshDisabled = false,
  refreshVisible = true,
  onEdit,
  editLabel = 'Edit',
  editTooltip = '',
  editDisabled = false,
  onPauseToggle,
  paused = false,
  pauseLabel = 'Pause',
  resumeLabel = 'Resume',
  pauseTooltip = '',
  resumeTooltip = '',
  pauseDisabled = false,
  actions,
  dragHandleProps,
  watermark = false,
  pendingState = '',
  pendingLabel = '',
  edgeSpectrum = null,
  spectrumTitle = '',
  backdrop = null,
  backdropVariant = '',
  className = '',
  style: styleProp,
  children,
  ...rest
}) {
  inject()
  initMotion()
  const catMeta = category ? getCategory(category) : null

  const blSeed = useRef(null)
  const splitStyle = useMemo(() => {
    const variant = backdropVariant || (category && !backdrop ? 'split' : '')
    if (variant !== 'split' || !category) return null
    if (!blSeed.current) {
      blSeed.current = backdropSeed()
    }
    return blSeed.current
  }, [backdropVariant, category, backdrop])

  const cls = [
    'tile',
    `w-${width}`,
    category ? `cat-${category}` : '',
    watermark ? 'tile-watermarked' : '',
    pendingState ? 'tile-pending' : '',
    typeof rest.onClick === 'function' ? 'tile-clickable' : '',
    className,
  ].filter(Boolean).join(' ')

  const actionBuckets = useMemo(() => {
    const collected = []
    if (dragHandleProps) {
      collected.push({
        icon: GripVertical,
        position: 'top-left',
        label: 'Reorder tile',
        tooltip: 'Reorder tile',
        onClick: () => {},
        grab: true,
        props: dragHandleProps,
      })
    }
    if (onRefresh) {
      collected.push({
        icon: RefreshCw,
        position: 'top-right',
        label: refreshLabel,
        tooltip: refreshTooltip || refreshLabel,
        onClick: onRefresh,
        visible: refreshVisible,
        disabled: refreshDisabled,
        loading: refreshLoading,
      })
    }
    if (onPauseToggle) {
      const label = paused ? resumeLabel : pauseLabel
      collected.push({
        icon: paused ? Play : Pause,
        position: 'top-right',
        label,
        tooltip: paused ? (resumeTooltip || label) : (pauseTooltip || label),
        onClick: onPauseToggle,
        disabled: pauseDisabled,
      })
    }
    if (onEdit) {
      collected.push({
        icon: Pencil,
        position: 'top-right',
        label: editLabel,
        tooltip: editTooltip || editLabel,
        onClick: onEdit,
        disabled: editDisabled,
      })
    }
    if (Array.isArray(actions)) {
      actions.forEach((action) => {
        if (action) collected.push({ position: 'top-right', ...action })
      })
    }
    if (onRemove) {
      collected.push({
        icon: Trash2,
        position: 'top-right',
        label: 'Remove',
        tooltip: 'Remove',
        onClick: onRemove,
        danger: true,
        disabled: !!pendingState,
      })
    }
    return collected.reduce((buckets, action) => {
      const position = TILE_ACTION_POSITIONS.includes(action.position) ? action.position : 'top-right'
      buckets[position].push(action)
      return buckets
    }, Object.fromEntries(TILE_ACTION_POSITIONS.map((position) => [position, []])))
  }, [
    actions,
    dragHandleProps,
    editDisabled,
    editLabel,
    editTooltip,
    onEdit,
    onPauseToggle,
    onRefresh,
    onRemove,
    pauseDisabled,
    pauseLabel,
    pauseTooltip,
    paused,
    pendingState,
    refreshDisabled,
    refreshLabel,
    refreshLoading,
    refreshTooltip,
    refreshVisible,
    resumeLabel,
    resumeTooltip,
  ])

  const style = useMemo(() => {
    const topCount = actionBuckets['top-left'].length || actionBuckets['top-right'].length
    const bottomCount = actionBuckets['bottom-left'].length || actionBuckets['bottom-right'].length || pendingState
    return {
      ...(catMeta ? { '--tile-color': catMeta.color } : {}),
      ...styleProp,
      '--tile-chrome-top-space': topCount ? '2.15rem' : '0px',
      '--tile-chrome-bottom-space': bottomCount ? '2.15rem' : '0px',
    }
  }, [actionBuckets, catMeta, pendingState, styleProp])

  const clickable = typeof rest.onClick === 'function'
  const handleKeyDown = clickable ? (e) => {
    if (e.target !== e.currentTarget) return
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault()
      rest.onClick(e)
    }
  } : undefined

  const renderAction = (action, index, position) => {
    const Icon = action.icon
    const actionProps = action.props || {}
    const btn = (
      <button
        className={`tile-action-btn${action.danger ? ' tile-action-danger' : ''}`.trim()}
        type="button"
        aria-label={action.label}
        disabled={action.disabled}
        data-grab={action.grab ? 'true' : undefined}
        {...actionProps}
        onClick={(e) => {
          e.stopPropagation()
          actionProps.onClick?.(e)
          action.onClick?.()
        }}
        key={`${position}-${index}`}
      >
        {action.loading ? <Loader size={13} className="spinner-icon" /> : <Icon size={13} />}
      </button>
    )
    const tooltip = action.tooltip || action.label
    const content = tooltip ? <Tooltip content={tooltip}>{btn}</Tooltip> : btn
    return (
      <span
        className="tile-action-wrap"
        data-visible={action.visible ? 'true' : undefined}
        key={`${position}-${index}`}
      >
        {content}
      </span>
    )
  }

  return (
    <div className={cls} data-tile-id={id} style={style} data-category={category || undefined} aria-busy={pendingState ? 'true' : undefined} tabIndex={clickable ? 0 : undefined} onKeyDown={handleKeyDown} {...rest}>
      {edgeSpectrum != null && (
        <div className="tile-spectrum-edge" title={spectrumTitle}>
          <span className="tile-spectrum-dot" style={{ bottom: `${edgeSpectrum}%` }} />
        </div>
      )}
      {backdrop && <div className="tile-backdrop" aria-hidden="true">{backdrop}</div>}
      {splitStyle && catMeta && (
        <div className="tile-backdrop-split" style={splitStyle} aria-hidden="true">
          <catMeta.icon className="tile-backdrop-back" />
          <catMeta.icon className="tile-backdrop-front" />
        </div>
      )}
      {!splitStyle && watermark && catMeta && (
        <div className="tile-watermark" aria-hidden="true">
          <catMeta.icon />
        </div>
      )}
      {TILE_ACTION_POSITIONS.map((position) => {
        const bucket = actionBuckets[position]
        const showPendingBadge = position === 'bottom-right' && pendingState
        const alwaysVisible = showPendingBadge || bucket.some((action) => action.visible)
        if (!bucket.length && !showPendingBadge) return null
        return (
          <div
            className="tile-position-container"
            data-position={position}
            data-visible={alwaysVisible ? 'true' : undefined}
            key={position}
          >
            {bucket.map((action, index) => renderAction(action, index, position))}
            {showPendingBadge && (
              <div className="tile-pending-badge">{pendingLabel || pendingState}</div>
            )}
          </div>
        )
      })}
      <div className="tile-inner">
        {children}
      </div>
    </div>
  )
})

export const TileGrid = memo(function TileGrid({
  minTileWidth = '280px',
  gap = '0.875rem',
  className = '',
  orderKey = '',
  reorderable = false,
  motion = true,
  hoverable = false,
  style,
  children,
}) {
  inject()
  initMotion()
  const items = useMemo(() => Children.toArray(children).filter(Boolean), [children])
  const keyedItems = useMemo(() => items.map((child, index) => ({
    child,
    key: String(child?.key ?? index),
    index,
  })), [items])
  const gridRef = useRef(null)
  const flipState = useRef({ ro: null, rects: new Map() })

  useEffect(() => {
    if (!motion || typeof ResizeObserver === 'undefined') return undefined
    if (typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches) return undefined
    const grid = gridRef.current
    if (!grid) return undefined
    const state = flipState.current
    const play = () => {
      const seen = new Set()
      for (const el of grid.children) {
        seen.add(el)
        const left = el.offsetLeft
        const top = el.offsetTop
        const prev = state.rects.get(el)
        state.rects.set(el, { left, top })
        if (!prev) continue
        const dx = prev.left - left
        const dy = prev.top - top
        if (Math.abs(dx) < 1 && Math.abs(dy) < 1) continue
        if (el.classList.contains('tile-dragging') || el.classList.contains('tile-leaving')) continue
        el.getAnimations().forEach((animation) => { if (animation.id === 'ls-flip') animation.cancel() })
        const animation = el.animate([
          { transform: `translate(${dx}px, ${dy}px)` },
          { transform: 'none' },
        ], { duration: 300, easing: EASING.easeSoft })
        animation.id = 'ls-flip'
      }
      for (const el of [...state.rects.keys()]) {
        if (!seen.has(el)) state.rects.delete(el)
      }
    }
    state.ro = new ResizeObserver(play)
    state.ro.observe(grid)
    for (const el of grid.children) state.ro.observe(el)
    play()
    return () => {
      state.ro.disconnect()
      state.ro = null
      state.rects.clear()
    }
  }, [motion])

  useEffect(() => {
    const grid = gridRef.current
    const state = flipState.current
    if (!grid || !state.ro) return
    for (const el of grid.children) state.ro.observe(el)
  })
  const storageKey = orderKey ? `tile-order:${orderKey}` : ''
  const { order, saveOrder, sortByOrder, getReorderProps } = useDragReorder(storageKey)
  const [presence, setPresence] = useState(() => keyedItems.map((item) => ({
    ...item,
    phase: motion ? 'entering' : 'present',
  })))
  const timers = useRef(new Map())
  const mounted = useRef(true)

  useEffect(() => {
    if (!reorderable || order.length === 0) return
    const liveKeys = new Set(keyedItems.map((item) => item.key))
    const next = [
      ...order.filter((key) => liveKeys.has(key)),
      ...keyedItems.map((item) => item.key).filter((key) => !order.includes(key)),
    ]
    if (next.length === order.length && next.every((key, index) => key === order[index])) return
    saveOrder(next)
  }, [keyedItems, order, reorderable, saveOrder])

  useEffect(() => {
    if (!motion) {
      setPresence(keyedItems.map((item) => ({ ...item, phase: 'present' })))
      return
    }
    setPresence((prev) => {
      const incomingByKey = new Map(keyedItems.map((item) => [item.key, item]))
      const prevKeys = new Set(prev.map((item) => item.key))
      const next = prev.map((item) => {
        const incoming = incomingByKey.get(item.key)
        if (incoming) {
          const leaveTimer = timers.current.get(`${item.key}:leave`)
          if (leaveTimer) {
            clearTimeout(leaveTimer)
            timers.current.delete(`${item.key}:leave`)
          }
          return {
            ...item,
            child: incoming.child,
            index: incoming.index,
            phase: item.phase === 'leaving' ? 'entering' : item.phase,
          }
        }
        return item.phase === 'leaving' ? item : { ...item, phase: 'leaving' }
      })
      keyedItems.forEach((item) => {
        if (!prevKeys.has(item.key)) next.push({ ...item, phase: 'entering' })
      })
      return next
    })
  }, [keyedItems, motion])

  useEffect(() => {
    if (presence.some((item) => item.phase === 'entering') && !timers.current.has('enter')) {
      const timer = setTimeout(() => {
        if (!mounted.current) return
        timers.current.delete('enter')
        setPresence((prev) => prev.map((entry) =>
          entry.phase === 'entering' ? { ...entry, phase: 'present' } : entry
        ))
      }, TILE_STAGGER_MS)
      timers.current.set('enter', timer)
    }
    if (presence.some((item) => item.phase === 'leaving') && !timers.current.has('leave')) {
      const timer = setTimeout(() => {
        if (!mounted.current) return
        timers.current.delete('leave')
        setPresence((prev) => prev.filter((entry) => entry.phase !== 'leaving'))
      }, TILE_EXIT_MS)
      timers.current.set('leave', timer)
    }
  }, [presence])

  useEffect(() => () => {
    mounted.current = false
    timers.current.forEach((timer) => clearTimeout(timer))
    timers.current.clear()
  }, [])

  const orderedItems = useMemo(() => {
    const source = motion ? presence : keyedItems.map((item) => ({ ...item, phase: 'present' }))
    if (!reorderable) return [...source].sort((a, b) => a.index - b.index)
    return sortByOrder(source)
  }, [keyedItems, motion, presence, reorderable, sortByOrder])

  const liveKeys = orderedItems.filter((item) => item.phase !== 'leaving').map((item) => item.key)

  const rendered = orderedItems.map((item) => {
    const { child, key } = item
    if (!isValidElement(child)) return child
    const reorder = reorderable ? getReorderProps(key, liveKeys, child.props) : null
    const childClass = [
      child.props.className,
      motion ? `tile-${item.phase || 'present'}` : '',
      reorder?.dragging ? 'tile-dragging' : '',
      reorder?.dropTarget ? 'tile-drop-target' : '',
    ].filter(Boolean).join(' ')
    const injectedProps = {
      className: childClass,
    }
    if (reorder) {
      Object.assign(injectedProps, reorder.dropProps)
      injectedProps.dragHandleProps = reorder.dragHandleProps
    }
    return cloneElement(child, injectedProps)
  })

  return (
    <div
      ref={gridRef}
      className={`tile-grid${hoverable ? ' tile-grid-hoverable' : ''} ${className}`.trim()}
      style={{ ...style, '--tile-min': minTileWidth, '--tile-gap': gap }}
    >
      {rendered}
    </div>
  )
})
