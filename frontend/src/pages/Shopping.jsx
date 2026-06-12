import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { BookmarkPlus, ChevronDown, ChevronRight, ExternalLink, Search, ShoppingCart, Star, Trash2 } from 'lucide-react'
import api from '../services/api'
import PageShell from '../components/PageShell'
import AutocompleteInput from '../design-language/AutocompleteInput'
import { Tile } from '../design-language/Tile'
import { createCSSInjector } from '../design-language/theme'
import LoadingState from '../design-language/LoadingState'
import EmptyState from '../design-language/EmptyState'
import ErrorState from '../design-language/ErrorState'
import { useDataVersion, useProcessingActions, useProcessingSections } from '../context/ProcessingContext'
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
.shopping-stack{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:.65rem;align-items:start}
.shopping-stack-card{padding:.78rem .9rem}
.shopping-stack-card.expanded,.shopping-stack-card.search-result{grid-column:1/-1}
.shopping-stack-card.clickable{cursor:pointer}
.shopping-stack-card.clickable:focus-visible{outline:2px solid var(--accent);outline-offset:3px}
.shopping-stack-head{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:.75rem;align-items:start}
.shopping-stack-title{display:flex;align-items:center;gap:.45rem;color:var(--text);font-weight:750;min-width:0}
.shopping-stack-title span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.shopping-sub{font-size:.76rem;color:var(--text-muted);margin-top:.14rem}
.shopping-stack-actions{display:flex;align-items:center;gap:.4rem;flex-wrap:wrap;justify-content:flex-end}
.shopping-expand-hint{display:inline-flex;align-items:center;gap:.25rem;color:var(--text-secondary);font-size:.76rem;border:1px solid var(--border);border-radius:999px;padding:.18rem .48rem;background:rgba(255,255,255,.025)}
.shopping-sync{font-size:.76rem;color:var(--text-muted);margin:.55rem .25rem 0}
.shopping-top-pick{display:grid;grid-template-columns:56px minmax(0,1fr);gap:.65rem;align-items:start;margin-top:.65rem}
.shopping-stack-card.expanded .shopping-top-pick,.shopping-stack-card.search-result .shopping-top-pick{grid-template-columns:64px minmax(0,1fr)}
.shopping-thumb{width:56px;height:56px;border-radius:8px;border:1px solid var(--border);background:rgba(255,255,255,.04);object-fit:cover}
.shopping-stack-card.expanded .shopping-thumb,.shopping-stack-card.search-result .shopping-thumb{width:64px;height:64px}
.shopping-thumb-empty{display:flex;align-items:center;justify-content:center;color:var(--text-muted)}
.shopping-product-main{min-width:0}
.shopping-product-title{margin:0;color:var(--accent);font-size:.9rem;line-height:1.3;overflow-wrap:anywhere}
.shopping-meta{display:flex;flex-wrap:wrap;gap:.35rem;margin:.55rem 0 0}
.shopping-badge{display:inline-flex;align-items:center;gap:.22rem;border-radius:999px;padding:.16rem .45rem;font-size:.68rem;font-weight:700;line-height:1.25;max-width:100%;overflow:hidden;text-overflow:ellipsis}
.shopping-badge-value{background:rgba(20,184,166,.18);color:#5eead4}
.shopping-badge-review-high{background:rgba(34,197,94,.18);color:#86efac}
.shopping-badge-review-mid{background:rgba(234,179,8,.18);color:#fde047}
.shopping-badge-review-low{background:rgba(249,115,22,.18);color:#fdba74}
.shopping-badge-meta{background:rgba(148,163,184,.14);color:var(--text-secondary)}
.shopping-badge-warn{background:rgba(239,68,68,.17);color:#fca5a5}
.shopping-reason{font-size:.8rem;line-height:1.45;color:var(--text-secondary);margin:.6rem 0 0}
.shopping-product-actions{display:flex;gap:.35rem;align-items:center;flex-wrap:wrap;justify-content:flex-start;grid-column:2}
.shopping-link{display:inline-flex;align-items:center;gap:.28rem;color:var(--accent);font-size:.78rem;text-decoration:none}
.shopping-link:hover{text-decoration:underline}
.shopping-empty{font-size:.82rem;color:var(--text-muted);line-height:1.45;margin:.55rem 0 0}
.shopping-status{font-size:.78rem;line-height:1.45;color:var(--text-muted);margin:0}
.shopping-options{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:.55rem;margin-top:.75rem;padding-top:.75rem;border-top:1px solid var(--border)}
.shopping-option{border:1px solid var(--border);border-radius:8px;padding:.7rem;background:rgba(255,255,255,.025)}
.shopping-option .shopping-top-pick{grid-template-columns:52px minmax(0,1fr);margin-top:0}
.shopping-option .shopping-thumb{width:52px;height:52px}
.shopping-option .shopping-product-actions{justify-content:flex-start;margin-top:.55rem}
.shopping-option-label{font-size:.72rem;color:var(--text-muted);font-weight:700;margin-bottom:.45rem}
.shopping-shortlist{padding:.9rem 1rem}
.shopping-shortlist-summary{display:flex;flex-wrap:wrap;gap:.35rem;margin-top:.45rem}
.shopping-saved-list{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:.55rem;margin-top:.75rem}
.shopping-saved-row{display:grid;grid-template-columns:52px minmax(0,1fr) auto;gap:.65rem;align-items:start;border:1px solid var(--border);border-radius:8px;padding:.65rem;background:rgba(255,255,255,.025)}
.shopping-saved-main{min-width:0}
.shopping-saved-title{margin:0;color:var(--text);font-size:.86rem;line-height:1.3;overflow-wrap:anywhere}
.shopping-saved-actions{display:flex;align-items:center;gap:.35rem;flex-wrap:wrap;justify-content:flex-end}
.shopping-saved-actions .btn-ghost{padding:.35rem .55rem}
@media(max-width:1100px){.shopping-stack{grid-template-columns:1fr}.shopping-stack-card{grid-column:1/-1}}
@media(max-width:900px){.shopping-form{grid-template-columns:1fr}.shopping-stack-head{grid-template-columns:1fr}.shopping-stack-actions{justify-content:flex-start}.shopping-top-pick{grid-template-columns:56px minmax(0,1fr)}.shopping-product-actions{grid-column:1/-1;justify-content:flex-start}}
@media(max-width:560px){.shopping-top-pick,.shopping-option .shopping-top-pick,.shopping-saved-row{grid-template-columns:1fr}.shopping-thumb{display:none}.shopping-saved-actions{justify-content:flex-start}}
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
  const digits = Number(amount) < 1 ? 4 : 2
  try {
    return new Intl.NumberFormat(undefined, { style: 'currency', currency: currency || 'USD', minimumFractionDigits: digits, maximumFractionDigits: digits }).format(amount)
  } catch {
    return `${currency || ''} ${Number(amount).toFixed(digits)}`.trim()
  }
}

function formatUnitCost(value, currency) {
  if (value?.price_per_gram != null) return `${formatUnitMoney(value.price_per_gram, currency)}/g`
  if (value?.price_per_serving != null) return `${formatMoney(value.price_per_serving, currency)}/serving`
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
  const dose = product?.facts?.dose?.amount_mg ?? product?.dose_amount_mg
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
  return <span className={`shopping-badge shopping-badge-${tone}`}>{children}</span>
}

function candidateProduct(candidate) {
  return candidate?.product || candidate?.ranking_snapshot?.product || candidate?.top_candidate?.product || null
}

function productBadges(product, value, match) {
  const facts = product?.facts || {}
  const reviewScore = value?.review_score
  return [
    { tone: 'value', content: formatMoney(product?.price_amount, product?.currency) },
    { tone: 'value', content: formatUnitCost(value, product?.currency) },
    { tone: 'value', content: formatActiveAmount(value?.estimated_total_mg) },
    { tone: 'meta', content: (value?.servings || facts.serving?.count || product?.serving_count) && `${value?.servings || facts.serving?.count || product?.serving_count} ${facts.serving?.unit || product?.serving_unit || 'servings'}` },
    { tone: 'meta', content: formatDose(product) },
    { tone: 'meta', content: facts.delivery || product?.product_form },
    ...(facts.forms || product?.forms || []).map((form) => ({ tone: 'meta', content: form })),
    { tone: product?.availability?.includes?.('out') ? 'warn' : 'meta', content: product?.availability },
    { tone: reviewTone(reviewScore, value?.review_confidence), content: reviewScore && `review ${reviewScore}` },
    { tone: reviewTone(reviewScore, value?.review_confidence), content: product?.rating && <><Star size={11} /> {product.rating}{product.review_count ? ` (${product.review_count})` : ''}</> },
    { tone: 'meta', content: match?.requested_form && `Stack: ${match.requested_form}` },
  ].filter((badge) => badge.content)
}

function ProductPick({ candidate, onSave, saving, compact = false, label }) {
  const product = candidateProduct(candidate)
  if (!product) return null
  const value = candidate.value || candidate.ranking_snapshot?.value || {}
  const match = candidate.match || candidate.ranking_snapshot?.match || {}
  const reason = candidate.reason || candidate.ranking_snapshot?.reason || ''
  const badges = productBadges(product, value, match)

  return (
    <>
      {label && <div className="shopping-option-label">{label}</div>}
      <div className="shopping-top-pick">
        {product.image_url ? (
          <img className="shopping-thumb" src={product.image_url} alt="" loading="lazy" />
        ) : (
          <div className="shopping-thumb shopping-thumb-empty"><ShoppingCart size={18} /></div>
        )}
        <div className="shopping-product-main">
          <h4 className="shopping-product-title">{product.title}</h4>
          <div className="shopping-sub">{providerLabel(product)} {product.locale || ''}{product.brand ? ` - ${product.brand}` : ''}</div>
          <div className="shopping-meta">
            {badges.map((badge, index) => <Badge tone={badge.tone} key={index}>{badge.content}</Badge>)}
          </div>
          {!compact && reason && <p className="shopping-reason">{reason}</p>}
        </div>
        <div className="shopping-product-actions">
          {product.canonical_url && (
            <a className="shopping-link" href={product.canonical_url} target="_blank" rel="noreferrer" onClick={(e) => e.stopPropagation()}>
              View <ExternalLink size={13} />
            </a>
          )}
          {onSave && (
            <button className="btn-ghost btn-small" type="button" onClick={(e) => { e.stopPropagation(); onSave() }} disabled={saving}>
              <BookmarkPlus size={14} /> {saving ? 'Saving' : 'Save'}
            </button>
          )}
        </div>
      </div>
    </>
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

function ShortlistItem({ rec, onRemove, removing }) {
  const product = rec.product || {}
  const snapshot = rec.ranking_snapshot || {}
  const value = snapshot.value || {}
  const match = snapshot.match || { requested_form: rec.requested_form }
  const badges = productBadges(product, value, match)

  return (
    <div className="shopping-saved-row">
      {product.image_url ? (
        <img className="shopping-thumb" src={product.image_url} alt="" loading="lazy" />
      ) : (
        <div className="shopping-thumb shopping-thumb-empty"><BookmarkPlus size={18} /></div>
      )}
      <div className="shopping-saved-main">
        <h4 className="shopping-saved-title">{product.title || rec.supplement_name}</h4>
        <div className="shopping-sub">{rec.supplement_name}{product.brand ? ` - ${product.brand}` : ''}</div>
        <div className="shopping-meta">
          {badges.map((badge, index) => <Badge tone={badge.tone} key={index}>{badge.content}</Badge>)}
        </div>
      </div>
      <div className="shopping-saved-actions">
        {product.canonical_url && (
          <a className="shopping-link" href={product.canonical_url} target="_blank" rel="noreferrer">
            View <ExternalLink size={13} />
          </a>
        )}
        <button className="btn-ghost btn-small" type="button" onClick={() => onRemove(rec)} disabled={removing}>
          <Trash2 size={14} /> {removing ? 'Removing' : 'Remove'}
        </button>
      </div>
    </div>
  )
}

function stackRowLabel(row) {
  const item = row.stack_item || row
  return [item.canonical_name, item.form, item.dose_mg && `${item.dose_mg}mg`].filter(Boolean).join(' - ')
}

function rowKey(row) {
  if (row._search_result) return `search:${row.criteria?.canonical_key || row.query || row.criteria?.supplement_name}`
  return row.stack_item?.id || row.criteria?.canonical_key || row.query || row.stack_item?.supplement_name
}

function rowTitle(row) {
  if (row._search_result) return `Search: ${row.criteria?.canonical_name || row.criteria?.supplement_name || row.query || 'Supplement'}`
  return row.stack_item?.supplement_name || row.criteria?.supplement_name || row.query || 'Supplement'
}

function ShoppingRow({ row, expanded, onToggle, onSave, savingId, syncing }) {
  const item = row.stack_item || {}
  const top = row.top_candidate
  const alternatives = (row.candidates || []).filter((candidate) => {
    const product = candidateProduct(candidate)
    return product && product.provider_product_id !== top?.product?.provider_product_id
  })
  const key = rowKey(row)
  const canExpand = alternatives.length > 0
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
      className={`shopping-stack-card ${expanded ? 'expanded' : ''} ${row._search_result ? 'search-result' : ''} ${canExpand ? 'clickable' : ''}`.trim()}
      watermark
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
          {item.supply && <Badge tone={item.supply.status === 'out' ? 'warn' : 'meta'}>{formatSupply(item.supply)}</Badge>}
          {syncing && !top && <Badge>Updating</Badge>}
          {canExpand && (
            <span className="shopping-expand-hint">
              {expanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />} {alternatives.length} alternatives
            </span>
          )}
        </div>
      </div>

      {top ? (
        <ProductPick
          candidate={top}
          compact={!expanded && !row._search_result}
          onSave={() => onSave(top, key)}
          saving={savingId === `${key}:${top.product?.provider_product_id}`}
        />
      ) : (
        <p className="shopping-empty">{row.message || 'No cached provider pick for this supplement yet.'}</p>
      )}

      {expanded && alternatives.length > 0 && (
        <div className="shopping-options">
          {alternatives.map((candidate) => {
            const product = candidateProduct(candidate)
            return (
              <div className="shopping-option" key={product?.provider_product_id || candidate.rank}>
                <ProductPick
                  candidate={candidate}
                  compact
                  label={`Option ${candidate.rank || ''}`.trim()}
                  onSave={() => onSave(candidate, key)}
                  saving={savingId === `${key}:${product?.provider_product_id}`}
                />
              </div>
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
  const autoFetchKeysRef = useRef(new Set())
  const shoppingVersion = useDataVersion(['shopping', 'supplements', 'stack'])
  const { markDataChanged } = useProcessingActions()
  const { notifySectionData } = useProcessingSections()

  useEffect(() => {
    modeRef.current = rankingMode
  }, [rankingMode])

  const load = useCallback(({ cachedOnly = true, mode = 'overall', background = false } = {}) => {
    if (background) setSyncingCatalog(true)
    setError('')
    return api.get('/procurement/next-purchases', { params: { limit: 25, cached_only: cachedOnly, ranking_mode: mode }, timeout: cachedOnly ? 30000 : 300000 })
      .then((res) => {
        if (modeRef.current === mode) setNextData(res.data)
      })
      .catch((err) => {
        logger.error('Shopping load failed', err)
        setError('Could not load shopping recommendations.')
      })
      .finally(() => {
        setLoading(false)
        if (background) setSyncingCatalog(false)
      })
  }, [])

  useEffect(() => { load({ cachedOnly: true, mode: rankingMode }) }, [load, rankingMode, shoppingVersion])

  const saved = nextData?.saved_recommendations || []
  const savedTotal = useMemo(() => shortlistSummary(saved), [saved])
  const stackRows = nextData?.recommendations || []
  const searchedRow = searchResult ? { ...searchResult, stack_item: null, _search_result: true } : null
  const visibleRows = useMemo(() => searchedRow ? [searchedRow, ...stackRows] : stackRows, [searchedRow, stackRows])
  const stackSignature = useMemo(() => (nextData?.stack_items || [])
    .map((item) => [item.id, item.canonical_name || item.supplement_name, item.form, item.dose_mg].filter(Boolean).join(':'))
    .join('|'), [nextData])
  const cachedTopCount = useMemo(() => stackRows.filter((row) => row.top_candidate).length, [stackRows])
  const missingTopCount = Math.max(0, (nextData?.stack_items || []).length - cachedTopCount)

  useEffect(() => {
    notifySectionData('section-shopping', saved.length > 0 || visibleRows.length > 0 || (nextData?.stack_items || []).length > 0)
  }, [nextData, notifySectionData, saved.length, visibleRows.length])

  useEffect(() => {
    if (!stackSignature || missingTopCount === 0 || syncingCatalog) return
    const key = `${rankingMode}:${stackSignature}:${cachedTopCount}`
    if (autoFetchKeysRef.current.has(key)) return
    autoFetchKeysRef.current.add(key)
    load({ cachedOnly: false, mode: rankingMode, background: true })
  }, [cachedTopCount, load, missingTopCount, rankingMode, stackSignature, syncingCatalog])

  const resolveSupplement = async () => {
    const typed = query.trim()
    if (!typed) return null
    if (selectedSuggestion && [selectedSuggestion.name, selectedSuggestion.canonical].some((value) => value && value.toLowerCase() === typed.toLowerCase())) {
      return selectedSuggestion
    }
    const res = await api.get('/search/autocomplete', { params: { q: typed, category: 'supplements', limit: 1 } })
    const suggestion = (res.data.suggestions || [])[0]
    if (!suggestion?.canonical) return null
    setSelectedSuggestion(suggestion)
    setQuery(suggestion.name || suggestion.canonical)
    return suggestion
  }

  const searchSupplement = async (event) => {
    event?.preventDefault?.()
    setSearchingCatalog(true)
    setError('')
    try {
      const suggestion = await resolveSupplement()
      if (!suggestion) {
        setError('Pick a supplement match before searching the catalog.')
        return
      }
      const supplement = suggestion.canonical || suggestion.name
      const res = await api.get('/procurement/best-value', {
        params: { supplement, ranking_mode: rankingMode, refresh: false, require_known: true },
        timeout: 180000,
      })
      setSearchResult(res.data)
    } catch (err) {
      logger.error('Shopping search failed', err)
      setError('Could not search product data.')
    } finally {
      setSearchingCatalog(false)
    }
  }

  const saveCandidate = async (candidate, sourceKey = 'search') => {
    const product = candidateProduct(candidate)
    if (!product) return
    const match = candidate.match || {}
    const key = `${sourceKey}:${product.provider_product_id}`
    setSavingId(key)
    try {
      await api.post('/procurement/recommendations', {
        provider_product_id: product.provider_product_id,
        locale: product.locale || nextData?.locale,
        supplement_name: match.canonical_name || searchResult?.criteria?.supplement_name || candidate.supplement_name || product.title,
        canonical_name: match.canonical_name || searchResult?.criteria?.canonical_name,
        canonical_key: match.canonical_key || searchResult?.criteria?.canonical_key,
        requested_form: match.requested_form || candidate.requested_form,
        reason: candidate.reason,
        ranking_snapshot: candidate,
      })
      markDataChanged?.(['shopping'])
      load({ cachedOnly: true, mode: rankingMode })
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

      {error && <ErrorState>{error}</ErrorState>}
      {loading ? (
        <LoadingState>Loading shopping...</LoadingState>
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
                />
              )
            }) : (
              <EmptyState><p>No active stack items to shop for yet.</p></EmptyState>
            )}
          </div>

          <Tile width="full" category="purchase_shortlist" className="shopping-shortlist" watermark>
            <div className="shopping-stack-head">
              <div>
                <div className="shopping-stack-title"><BookmarkPlus size={16} /> <span>Purchase Shortlist</span></div>
                <div className="shopping-sub">{saved.length} saved</div>
                <div className="shopping-shortlist-summary">
                  {savedTotal && <Badge tone="value">Total {savedTotal}</Badge>}
                  {saved.length > 0 && <Badge>{saved.length} item{saved.length === 1 ? '' : 's'}</Badge>}
                </div>
              </div>
            </div>
            {saved.length === 0 ? (
              <p className="shopping-empty">No saved product picks yet.</p>
            ) : (
              <div className="shopping-saved-list">
                {saved.map((rec) => (
                  <ShortlistItem
                    key={rec.id}
                    rec={rec}
                    onRemove={removeRecommendation}
                    removing={removingId === rec.id}
                  />
                ))}
              </div>
            )}
          </Tile>
        </>
      )}
    </div>
  )

  return <PageShell embedded={embedded} pageClass="shopping">{content}</PageShell>
}
