import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { BookmarkPlus, Check, ChevronDown, ChevronRight, ExternalLink, Search, ShoppingCart, Star } from 'lucide-react'
import api from '../services/api'
import PageShell from '../components/PageShell'
import AutocompleteInput from '../design-language/AutocompleteInput'
import { Tile, TileGrid } from '../design-language/Tile'
import { colorFromString, createCSSInjector } from '../design-language/theme'
import SignalBadge from '../design-language/SignalBadge'
import LoadingState from '../design-language/LoadingState'
import EmptyState from '../design-language/EmptyState'
import ErrorState from '../design-language/ErrorState'
import { useDataVersion, useProcessingActions, useProcessingSections } from '../context/ProcessingContext'
import useImagePalette from '../hooks/useImagePalette'
import { logger } from '../services/logger'

const RANKING_MODES = [
  { id: 'overall', label: 'Overall' },
  { id: 'best_value', label: 'Best value' },
  { id: 'best_reviewed', label: 'Best reviewed' },
  { id: 'lowest_price', label: 'Lowest price' },
  { id: 'relevance', label: 'Closest match' },
]

const CSS = `
.shopping-page{display:flex;flex-direction:column;gap:.85rem}
.shopping-controls{padding:.85rem 1rem}
.shopping-form{display:grid;grid-template-columns:minmax(0,1fr) minmax(180px,220px) auto;gap:.55rem;align-items:center}
.shopping-form .autocomplete-wrap{min-width:0}
.shopping-form .autocomplete-wrap input{width:100%;min-width:0}
.shopping-form button,.shopping-icon-button{display:inline-flex;align-items:center;justify-content:center;gap:.35rem;white-space:nowrap}
.shopping-rank-select{width:100%;min-width:0}
.shopping-stack{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:.65rem;align-items:stretch}
.shopping-stack-card{padding:.78rem .9rem}
.shopping-stack-card.expanded,.shopping-stack-card.search-result{grid-column:1/-1}
.shopping-stack-card.clickable{cursor:pointer}
.shopping-stack-card.clickable:focus-visible{outline:2px solid var(--accent);outline-offset:3px}
.shopping-stack-card.in-cart{border-color:color-mix(in srgb,var(--success) 50%,transparent);box-shadow:var(--shadow),0 0 18px color-mix(in srgb,var(--success) 16%,transparent),inset 0 1px 0 rgba(255,255,255,.045)}
.shopping-stack-card[data-category]::before,.shopping-saved-card[data-category]::before{background:linear-gradient(90deg,transparent 0%,var(--tile-color) 18%,var(--tile-color-2,var(--tile-color)) 82%,transparent 100%)}
.shopping-card-bg{position:absolute;inset:0;z-index:0;background-repeat:no-repeat;background-position:right center;background-size:auto 132%;opacity:.62;pointer-events:none;-webkit-mask-image:radial-gradient(125% 140% at 120% 50%,#000 36%,rgba(0,0,0,.45) 60%,transparent 84%);mask-image:radial-gradient(125% 140% at 120% 50%,#000 36%,rgba(0,0,0,.45) 60%,transparent 84%)}
.shopping-card-tint{position:absolute;inset:0;z-index:0;background:linear-gradient(100deg,color-mix(in srgb,var(--tile-color,#5eead4) 26%,rgba(8,12,22,.97)) 0%,color-mix(in srgb,var(--tile-color,#5eead4) 16%,rgba(8,12,22,.88)) 50%,color-mix(in srgb,var(--tile-color-2,var(--tile-color,#5eead4)) 8%,transparent) 100%);pointer-events:none}
.shopping-stack-head{position:relative;z-index:1;display:grid;grid-template-columns:minmax(0,1fr) auto;gap:.75rem;align-items:start}
.shopping-stack-title{display:flex;align-items:center;gap:.45rem;color:var(--tile-color,var(--text));font-weight:750;min-width:0}
.shopping-stack-title span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.shopping-sub{font-size:.76rem;color:var(--text-secondary);margin-top:.14rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;text-shadow:0 1px 8px rgba(0,0,0,.55)}
.shopping-stack-actions{display:flex;align-items:center;gap:.4rem;flex-wrap:wrap;justify-content:flex-end}
.shopping-sync{font-size:.76rem;color:var(--text-muted);margin:.55rem .25rem 0}
.shopping-pick{position:relative;z-index:1;margin-top:.65rem}
.shopping-pick::before,.shopping-saved-body::before{content:'';position:absolute;z-index:-1;inset:-.4rem -.7rem;background:radial-gradient(135% 130% at 0% 38%,rgba(6,10,18,.66) 0%,rgba(6,10,18,.36) 46%,transparent 74%);border-radius:var(--radius);pointer-events:none}
.shopping-product-main{min-width:0}
.shopping-product-title{margin:0;color:var(--text);font-size:.95rem;font-weight:700;line-height:1.3;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;max-width:60%;text-shadow:0 1px 10px rgba(0,0,0,.5)}
.shopping-hero{display:flex;align-items:baseline;gap:.6rem;flex-wrap:wrap;margin:.45rem 0 0}
.shopping-price{font-size:1.45rem;font-weight:750;line-height:1.1;letter-spacing:-.01em;color:#fff;font-variant-numeric:tabular-nums;text-shadow:0 1px 14px rgba(0,0,0,.55)}
.shopping-stars{display:inline-flex;align-items:center;gap:.25rem;font-size:.82rem;font-weight:650;font-variant-numeric:tabular-nums;color:var(--text-secondary)}
.shopping-stars svg{flex-shrink:0;margin-top:-1px}
.shopping-stars[data-tone="review-high"]{color:var(--success)}
.shopping-stars[data-tone="review-mid"]{color:var(--warning)}
.shopping-review-count{color:var(--text-muted);font-weight:400;font-size:.72rem}
.shopping-decision{display:flex;flex-wrap:wrap;gap:.35rem;margin:.45rem 0 0}
.shopping-specs{font-size:.72rem;color:var(--text-secondary);line-height:1.45;margin-top:.4rem;max-width:58%;text-shadow:0 1px 8px rgba(0,0,0,.55)}
.shopping-reason{font-size:.8rem;line-height:1.45;color:var(--text-secondary);margin:.6rem 0 0;max-width:58%}
.shopping-product-actions{display:flex;gap:.6rem;align-items:center;flex-wrap:wrap;margin-top:.65rem}
.shopping-link{display:inline-flex;align-items:center;gap:.28rem;color:var(--accent);font-size:.78rem;text-decoration:none}
.shopping-link:hover{text-decoration:underline}
.shopping-empty{position:relative;z-index:1;font-size:.82rem;color:var(--text-muted);line-height:1.45;margin:.55rem 0 0}
.shopping-status{font-size:.78rem;line-height:1.45;color:var(--text-muted);margin:0}
.shopping-options{position:relative;z-index:1;display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:.55rem;margin-top:.75rem;padding-top:.75rem;border-top:1px solid var(--border)}
.shopping-option{position:relative;overflow:hidden;border:1px solid color-mix(in srgb,var(--tile-color,#5eead4) 32%,var(--border));border-radius:10px;padding:.7rem;isolation:isolate}
.shopping-option .shopping-pick{margin-top:0}
.shopping-option-label{position:relative;z-index:1;font-size:.72rem;color:var(--text-muted);font-weight:700;margin-bottom:.45rem}
.shopping-section-title{display:flex;align-items:center;gap:.45rem;font-size:.95rem;font-weight:700;color:var(--text);margin:.4rem .15rem -.2rem}
.shopping-section-title svg{color:var(--tile-color,var(--accent))}
.shopping-stats{padding:.9rem 1.1rem}
.shopping-stats-grid{position:relative;z-index:1;display:flex;flex-wrap:wrap;gap:1.6rem;align-items:flex-end}
.shopping-stat{display:flex;flex-direction:column;gap:.12rem}
.shopping-stat-label{font-size:.62rem;text-transform:uppercase;letter-spacing:.06em;color:var(--text-muted);font-weight:600}
.shopping-stat-value{font-size:1.5rem;font-weight:750;color:var(--text);font-variant-numeric:tabular-nums;line-height:1.1}
.shopping-stat-value.accent{color:var(--tile-color,var(--accent))}
.shopping-saved-card{padding:.7rem .85rem;min-height:120px}
.shopping-saved-body{position:relative;z-index:1;min-width:0;max-width:74%}
.shopping-saved-title{margin:0;color:var(--text);font-size:.9rem;font-weight:700;line-height:1.3;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;max-width:74%;text-shadow:0 1px 10px rgba(0,0,0,.5)}
.shopping-saved-card .shopping-price{font-size:1.15rem}
.shopping-open-hint{position:absolute;top:.45rem;right:.45rem;z-index:1;color:var(--text-muted);opacity:0;transition:opacity var(--transition)}
.shopping-saved-card:hover .shopping-open-hint{opacity:.85}
@media(max-width:1100px){.shopping-stack{grid-template-columns:1fr}}
@media(max-width:900px){.shopping-form{grid-template-columns:1fr}.shopping-stack-head{grid-template-columns:1fr}.shopping-stack-actions{justify-content:flex-start}}
@media(max-width:560px){.shopping-options{grid-template-columns:1fr}.shopping-product-title,.shopping-specs,.shopping-reason,.shopping-saved-title{max-width:100%}}
`
const inject = createCSSInjector(CSS)

function providerLabel(product) {
  if (!product?.provider) return 'Provider'
  return product.provider === 'iherb' ? 'iHerb' : product.provider
}

function formatMoney(amount, currency) {
  if (amount == null) return 'Price unknown'
  try {
    return new Intl.NumberFormat(undefined, { style: 'currency', currency: currency || 'USD' }).format(amount)
  } catch {
    return `${currency || ''} ${Number(amount).toFixed(2)}`.trim()
  }
}

function formatUnitMoney(amount, currency) {
  if (amount == null) return null
  const digits = Number(amount) < 0.1 ? 3 : 2
  try {
    return new Intl.NumberFormat(undefined, { style: 'currency', currency: currency || 'USD', minimumFractionDigits: digits, maximumFractionDigits: digits }).format(amount)
  } catch {
    return `${currency || ''} ${Number(amount).toFixed(digits)}`.trim()
  }
}

function formatUnitCost(value, currency) {
  const perGram = value?.price_per_gram
  const perServing = value?.price_per_serving
  if (perGram != null && perGram < 50) return `${formatUnitMoney(perGram, currency)}/g`
  if (perServing != null) return `${formatMoney(perServing, currency)}/serving`
  if (perGram != null) return `${formatUnitMoney(perGram, currency)}/g`
  return null
}

function formatActiveAmount(mg) {
  if (mg == null) return null
  const value = Number(mg)
  if (!Number.isFinite(value)) return null
  if (value >= 1000) return `${(value / 1000).toLocaleString(undefined, { maximumFractionDigits: 1 })}g active`
  return `${value.toLocaleString(undefined, { maximumFractionDigits: 0 })}mg active`
}

function formatDose(product) {
  const dose = product?.dose_amount_mg
  if (dose == null) return null
  return `${dose}mg`
}

function formatSupply(supply) {
  if (!supply) return 'Supply unknown'
  if (supply.status === 'out') return 'Ran out'
  if (supply.remaining_days != null) return `${supply.remaining_days}d left`
  return 'Supply unknown'
}

function reviewTone(score, confidence) {
  if (score == null) return 'meta'
  if (score >= 4.55 && confidence >= 0.45) return 'review-high'
  if (score >= 4.25) return 'review-mid'
  return 'review-low'
}

function Badge({ tone = 'meta', children }) {
  return <SignalBadge tone={tone}>{children}</SignalBadge>
}

function candidateProduct(candidate) {
  return candidate?.product || candidate?.ranking_snapshot?.product || candidate?.top_candidate?.product || null
}

function ProductFacts({ product, value, match }) {
  const rating = product?.rating ?? value?.review_score
  const ratingTone = reviewTone(rating, value?.review_confidence ?? 0)
  const unitCost = formatUnitCost(value, product?.currency)
  const active = formatActiveAmount(value?.estimated_total_mg)
  const outOfStock = product?.availability?.includes?.('out')
  const servings = value?.servings || product?.serving_count
  const specs = [
    servings && `${servings} ${product?.serving_unit || 'servings'}`,
    formatDose(product),
    product?.product_form,
    ...(product?.forms || []),
    match?.requested_form && `stack: ${match.requested_form}`,
  ].filter(Boolean)

  return (
    <>
      <div className="shopping-hero">
        <span className="shopping-price">{formatMoney(product?.price_amount, product?.currency)}</span>
        {rating != null && (
          <span className="shopping-stars" data-tone={ratingTone}>
            <Star size={13} fill="currentColor" /> {rating}
            {product?.review_count ? <span className="shopping-review-count">({product.review_count})</span> : null}
          </span>
        )}
      </div>
      {(unitCost || active || outOfStock) && (
        <div className="shopping-decision">
          {unitCost && <SignalBadge tone="value">{unitCost}</SignalBadge>}
          {active && <SignalBadge tone="value">{active}</SignalBadge>}
          {outOfStock && <SignalBadge tone="warn">{product.availability}</SignalBadge>}
        </div>
      )}
      {specs.length > 0 && <div className="shopping-specs">{specs.join(' · ')}</div>}
    </>
  )
}

function ProductBackdrop({ src }) {
  return (
    <>
      {src && <div className="shopping-card-bg" style={{ backgroundImage: `url("${src}")` }} aria-hidden="true" />}
      <div className="shopping-card-tint" aria-hidden="true" />
    </>
  )
}

function ProductPick({ candidate, onSave, saving, saved = false, compact = false, label }) {
  const product = candidateProduct(candidate)
  if (!product) return null
  const value = candidate.value || candidate.ranking_snapshot?.value || {}
  const match = candidate.match || candidate.ranking_snapshot?.match || {}
  const reason = candidate.reason || candidate.ranking_snapshot?.reason || ''

  return (
    <div className="shopping-pick">
      {label && <div className="shopping-option-label">{label}</div>}
      <div className="shopping-product-main">
        <h4 className="shopping-product-title">{product.title}</h4>
        <div className="shopping-sub">{providerLabel(product)} {product.locale || ''}{product.brand ? ` - ${product.brand}` : ''}</div>
        <ProductFacts product={product} value={value} match={match} />
        {!compact && reason && <p className="shopping-reason">{reason}</p>}
      </div>
      <div className="shopping-product-actions">
        {product.canonical_url && (
          <a className="shopping-link" href={product.canonical_url} target="_blank" rel="noreferrer" onClick={(e) => e.stopPropagation()}>
            View <ExternalLink size={13} />
          </a>
        )}
        {saved ? (
          <SignalBadge tone="success" icon={Check}>In cart</SignalBadge>
        ) : onSave && (
          <button className="btn-ghost btn-small" type="button" onClick={(e) => { e.stopPropagation(); onSave() }} disabled={saving}>
            <BookmarkPlus size={14} /> {saving ? 'Saving' : 'Save'}
          </button>
        )}
      </div>
    </div>
  )
}

function OptionCard({ candidate, label, onSave, saving, saved }) {
  const product = candidateProduct(candidate)
  const fallback = colorFromString(product?.title || product?.brand || label)
  const palette = useImagePalette(product?.image_url, fallback)
  return (
    <div className="shopping-option" style={{ '--tile-color': palette.primary, '--tile-color-2': palette.secondary }}>
      <ProductBackdrop src={product?.image_url} />
      <ProductPick candidate={candidate} compact label={label} onSave={onSave} saving={saving} saved={saved} />
    </div>
  )
}

function shortlistSummary(saved) {
  const priced = saved
    .map((rec) => rec.product)
    .filter((product) => product?.price_amount != null)
  if (priced.length === 0) return null
  const currency = priced[0].currency || 'USD'
  if (priced.some((product) => (product.currency || currency) !== currency)) return null
  const total = priced.reduce((sum, product) => sum + Number(product.price_amount || 0), 0)
  return formatMoney(total, currency)
}

function openProduct(url) {
  if (url) window.open(url, '_blank', 'noopener,noreferrer')
}

function ShortlistItem({ rec, onRemove, removing, className = '', ...tileRest }) {
  const product = rec.product || {}
  const snapshot = rec.ranking_snapshot || {}
  const value = snapshot.value || {}
  const match = snapshot.match || { requested_form: rec.requested_form }
  const fallback = colorFromString(rec.canonical_name || rec.item_name || rec.supplement_name || product.title)
  const palette = useImagePalette(product.image_url, fallback)
  const url = product.canonical_url

  return (
    <Tile
      category="purchase_shortlist"
      className={`shopping-saved-card ${className}`.trim()}
      style={{ '--tile-color': palette.primary, '--tile-color-2': palette.secondary }}
      backdrop={<ProductBackdrop src={product.image_url} />}
      onClick={url ? () => openProduct(url) : undefined}
      onRemove={() => onRemove(rec)}
      pendingState={removing ? 'Removing' : ''}
      pendingLabel="Removing"
      {...tileRest}
    >
      <div className="shopping-saved-body">
        <h4 className="shopping-saved-title">{product.title || rec.item_name || rec.supplement_name}</h4>
        <div className="shopping-sub">{rec.item_name || rec.supplement_name}{product.brand ? ` - ${product.brand}` : ''}</div>
        <ProductFacts product={product} value={value} match={match} />
      </div>
      {url && <ExternalLink className="shopping-open-hint" size={14} />}
    </Tile>
  )
}

function ShoppingStats({ saved, total }) {
  const rated = saved.map((rec) => rec.product?.rating).filter((r) => typeof r === 'number')
  const avgRating = rated.length ? (rated.reduce((sum, r) => sum + r, 0) / rated.length).toFixed(1) : null
  return (
    <Tile category="purchase_shortlist" className="shopping-stats" watermark backdrop={<ProductBackdrop />}>
      <div className="shopping-stats-grid">
        <div className="shopping-stat">
          <span className="shopping-stat-label">In cart</span>
          <span className="shopping-stat-value">{saved.length}</span>
        </div>
        {total && (
          <div className="shopping-stat">
            <span className="shopping-stat-label">Total</span>
            <span className="shopping-stat-value accent">{total}</span>
          </div>
        )}
        {avgRating && (
          <div className="shopping-stat">
            <span className="shopping-stat-label">Avg rating</span>
            <span className="shopping-stat-value">{avgRating}</span>
          </div>
        )}
      </div>
    </Tile>
  )
}

function stackRowLabel(row) {
  const item = row.stack_item || row
  return [item.canonical_name, item.form, item.dose_mg && `${item.dose_mg}mg`].filter(Boolean).join(' - ')
}

function rowKey(row) {
  if (row._search_result) return `search:${row.criteria?.canonical_key || row.query || row.criteria?.item_name || criteria?.supplement_name}`
  return row.stack_item?.id || row.criteria?.canonical_key || row.query || row.stack_item?.item_name || stack_item?.supplement_name
}

function rowTitle(row) {
  if (row._search_result) return `Search: ${row.criteria?.canonical_name || row.criteria?.item_name || criteria?.supplement_name || row.query || 'Supplement'}`
  return row.stack_item?.item_name || stack_item?.supplement_name || row.criteria?.item_name || criteria?.supplement_name || row.query || 'Supplement'
}

function ShoppingRow({ row, expanded, onToggle, onSave, savingId, syncing, savedIds }) {
  const item = row.stack_item || {}
  const top = row.top_candidate
  const alternatives = (row.candidates || []).filter((candidate) => {
    const product = candidateProduct(candidate)
    return product && product.provider_product_id !== top?.product?.provider_product_id
  })
  const key = rowKey(row)
  const canExpand = alternatives.length > 0
  const topSaved = !!savedIds?.has(top?.product?.provider_product_id)
  const fallback = colorFromString(
    item.canonical_name || row.criteria?.canonical_name || item.item_name || item.supplement_name || row.criteria?.item_name || criteria?.supplement_name || row.query,
  )
  const palette = useImagePalette(top?.product?.image_url, fallback)
  const handleKeyDown = (event) => {
    if (!canExpand) return
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault()
      onToggle()
    }
  }

  return (
    <Tile
      width={expanded || row._search_result ? 'full' : 'quarter'}
      category="shopping"
      className={`shopping-stack-card ${expanded ? 'expanded' : ''} ${row._search_result ? 'search-result' : ''} ${canExpand ? 'clickable' : ''} ${topSaved ? 'in-cart' : ''}`.trim()}
      style={{ '--tile-color': palette.primary, '--tile-color-2': palette.secondary }}
      backdrop={<ProductBackdrop src={top?.product?.image_url} />}
      onClick={canExpand ? onToggle : undefined}
      onKeyDown={handleKeyDown}
      role={canExpand ? 'button' : undefined}
      tabIndex={canExpand ? 0 : undefined}
      aria-expanded={canExpand ? expanded : undefined}
    >
      <div className="shopping-stack-head">
        <div>
          <div className="shopping-stack-title"><ShoppingCart size={16} /> <span>{rowTitle(row)}</span></div>
          <div className="shopping-sub">{stackRowLabel(row) || row.message || 'Catalog candidate'}</div>
        </div>
        <div className="shopping-stack-actions">
          {topSaved && <SignalBadge tone="success" icon={Check}>In cart</SignalBadge>}
          {item.supply && <Badge tone={item.supply.status === 'out' ? 'warn' : 'meta'}>{formatSupply(item.supply)}</Badge>}
          {syncing && !top && <Badge>Updating</Badge>}
          {canExpand && (
            <SignalBadge tone="meta" icon={expanded ? ChevronDown : ChevronRight}>
              {alternatives.length} alternatives
            </SignalBadge>
          )}
        </div>
      </div>

      {top ? (
        <ProductPick
          candidate={top}
          compact={!expanded && !row._search_result}
          onSave={() => onSave(top, key, row)}
          saving={savingId === `${key}:${top.product?.provider_product_id}`}
          saved={topSaved}
        />
      ) : (
        <p className="shopping-empty">{row.message || 'No cached provider pick for this supplement yet.'}</p>
      )}

      {expanded && alternatives.length > 0 && (
        <div className="shopping-options">
          {alternatives.map((candidate) => {
            const product = candidateProduct(candidate)
            return (
              <OptionCard
                key={product?.provider_product_id || candidate.rank}
                candidate={candidate}
                label={`Option ${candidate.rank || ''}`.trim()}
                onSave={() => onSave(candidate, key, row)}
                saving={savingId === `${key}:${product?.provider_product_id}`}
                saved={!!savedIds?.has(product?.provider_product_id)}
              />
            )
          })}
        </div>
      )}
    </Tile>
  )
}

export default function Shopping({ embedded }) {
  inject()
  const [nextData, setNextData] = useState(null)
  const [searchResult, setSearchResult] = useState(null)
  const [selectedSuggestion, setSelectedSuggestion] = useState(null)
  const [expandedRows, setExpandedRows] = useState({})
  const [loading, setLoading] = useState(true)
  const [syncingCatalog, setSyncingCatalog] = useState(false)
  const [searchingCatalog, setSearchingCatalog] = useState(false)
  const [savingId, setSavingId] = useState('')
  const [removingId, setRemovingId] = useState('')
  const [error, setError] = useState('')
  const [query, setQuery] = useState('')
  const [rankingMode, setRankingMode] = useState('overall')
  const modeRef = useRef(rankingMode)
  const shoppingVersion = useDataVersion(['shopping', 'supplements', 'stack'])
  const { markDataChanged } = useProcessingActions()
  const { notifySectionData } = useProcessingSections()

  useEffect(() => {
    modeRef.current = rankingMode
  }, [rankingMode])

  const load = useCallback(({ mode = 'overall' } = {}) => {
    setError('')
    return api.get('/procurement/next-purchases', { params: { limit: 25, cached_only: true, ranking_mode: mode }, timeout: 30000 })
      .then((res) => {
        if (modeRef.current !== mode) return
        setNextData(res.data)
        setSyncingCatalog(!!res.data.refresh_scheduled)
      })
      .catch((err) => {
        logger.error('Shopping load failed', err)
        setError('Could not load shopping recommendations.')
      })
      .finally(() => {
        setLoading(false)
      })
  }, [])

  useEffect(() => { load({ mode: rankingMode }) }, [load, rankingMode, shoppingVersion])

  const saved = nextData?.saved_recommendations || []
  const savedTotal = useMemo(() => shortlistSummary(saved), [saved])
  const savedIds = useMemo(
    () => new Set(saved.map((rec) => rec.product?.provider_product_id || rec.provider_product_id).filter(Boolean)),
    [saved],
  )
  const stackRows = nextData?.recommendations || []
  const searchedRow = searchResult ? { ...searchResult, stack_item: null, _search_result: true } : null
  const visibleRows = useMemo(() => searchedRow ? [searchedRow, ...stackRows] : stackRows, [searchedRow, stackRows])

  useEffect(() => {
    notifySectionData('section-shopping', saved.length > 0 || visibleRows.length > 0 || (nextData?.stack_items || []).length > 0)
  }, [nextData, notifySectionData, saved.length, visibleRows.length])

  const searchSupplement = async (event) => {
    event?.preventDefault?.()
    const typed = query.trim()
    if (!typed) return
    setSearchingCatalog(true)
    setError('')
    try {
      const supplement = selectedSuggestion?.canonical || selectedSuggestion?.name || typed
      const res = await api.get('/procurement/best-value', {
        params: { supplement, ranking_mode: rankingMode, refresh: false, require_known: true },
        timeout: 180000,
      })
      setSearchResult(res.data)
      const canonical = res.data?.criteria?.canonical_name
      if (canonical && canonical.toLowerCase() !== typed.toLowerCase()) setQuery(canonical)
    } catch (err) {
      logger.error('Shopping search failed', err)
      setError(err?.response?.status === 422
        ? (err.response.data?.detail || 'Pick a known supplement match before searching the catalog.')
        : 'Could not search product data.')
    } finally {
      setSearchingCatalog(false)
    }
  }

  const saveCandidate = async (candidate, sourceKey = 'search', row = null) => {
    const product = candidateProduct(candidate)
    if (!product) return
    const match = candidate.match || {}
    const criteria = row?.criteria || {}
    const stackItem = row?.stack_item || {}
    const key = `${sourceKey}:${product.provider_product_id}`
    setSavingId(key)
    try {
      await api.post('/procurement/recommendations', {
        provider_product_id: product.provider_product_id,
        provider: product.provider || 'iherb',
        locale: product.locale || nextData?.locale,
        supplement_name: stackItem.item_name || stackItem.supplement_name || criteria.item_name || match.canonical_name || product.title,
        canonical_name: criteria.canonical_name || match.canonical_name,
        canonical_key: criteria.canonical_key || match.canonical_key,
        requested_form: match.requested_form || criteria.requested_form,
        reason: candidate.reason,
        ranking_snapshot: candidate,
      })
      markDataChanged?.(['shopping'])
      load({ mode: rankingMode })
    } catch (err) {
      logger.error('Shopping save failed', err)
      setError('Could not save this pick.')
    } finally {
      setSavingId('')
    }
  }

  const removeRecommendation = async (rec) => {
    if (!rec?.id) return
    setRemovingId(rec.id)
    setError('')
    try {
      await api.delete(`/procurement/recommendations/${rec.id}`)
      setNextData((prev) => ({
        ...(prev || {}),
        saved_recommendations: (prev?.saved_recommendations || []).filter((item) => item.id !== rec.id),
      }))
      markDataChanged?.(['shopping'])
    } catch (err) {
      logger.error('Shopping remove failed', err)
      setError('Could not remove this shortlist item.')
    } finally {
      setRemovingId('')
    }
  }

  const toggleRow = (key) => {
    setExpandedRows((prev) => ({ ...prev, [key]: !prev[key] }))
  }

  const content = (
    <div className="shopping-page">
      {!embedded && (
        <header className="page-header">
          <h2>Shopping</h2>
          <p className="subtitle">Ranked product picks for your supplement stack.</p>
        </header>
      )}

      <div className="card-glass shopping-controls">
        <form className="shopping-form" onSubmit={searchSupplement}>
          <AutocompleteInput
            placeholder="Supplement"
            value={query}
            category="supplements"
            onChange={(val) => {
              setQuery(val)
              setSelectedSuggestion(null)
            }}
            onSelect={(suggestion) => {
              setSelectedSuggestion(suggestion)
              setQuery(suggestion.name || suggestion.canonical)
            }}
          />
          <select
            className="shopping-rank-select"
            value={rankingMode}
            onChange={(e) => {
              setSearchResult(null)
              setRankingMode(e.target.value)
            }}
          >
            {RANKING_MODES.map((mode) => <option value={mode.id} key={mode.id}>{mode.label}</option>)}
          </select>
          <button type="submit" disabled={searchingCatalog || !query.trim()}>
            <Search size={14} /> {searchingCatalog ? 'Searching' : 'Search'}
          </button>
        </form>
        {syncingCatalog && <p className="shopping-sync">Updating stack recommendations in the background.</p>}
      </div>

      {error && (
        <ErrorState actionLabel="Retry recommendations" onAction={() => load({ mode: rankingMode })}>
          {error}
        </ErrorState>
      )}
      {loading ? (
        <LoadingState>Loading shopping...</LoadingState>
      ) : visibleRows.length === 0 && saved.length === 0 ? (
        <EmptyState><p>Add supplements to your stack to get ranked product picks.</p></EmptyState>
      ) : (
        <>
          <div className="shopping-stack">
            {visibleRows.length > 0 ? visibleRows.map((row) => {
              const key = rowKey(row)
              return (
                <ShoppingRow
                  key={key}
                  row={row}
                  expanded={!!expandedRows[key]}
                  onToggle={() => toggleRow(key)}
                  onSave={saveCandidate}
                  savingId={savingId}
                  syncing={syncingCatalog}
                  savedIds={savedIds}
                />
              )
            }) : (
              <EmptyState><p>No active stack items to shop for yet.</p></EmptyState>
            )}
          </div>

          {saved.length > 0 && (
            <>
              <h3 className="shopping-section-title"><BookmarkPlus size={16} /> Purchase Shortlist</h3>
              <ShoppingStats saved={saved} total={savedTotal} />
              <TileGrid minTileWidth="280px" gap="0.65rem" orderKey="shopping:shortlist" reorderable>
                {saved.map((rec) => (
                  <ShortlistItem
                    key={rec.id}
                    rec={rec}
                    onRemove={removeRecommendation}
                    removing={removingId === rec.id}
                  />
                ))}
              </TileGrid>
            </>
          )}
        </>
      )}
    </div>
  )

  return <PageShell embedded={embedded} pageClass="shopping">{content}</PageShell>
}
