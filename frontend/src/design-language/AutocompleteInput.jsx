import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import api from '../services/api'
import { logger } from '../services/logger'
import { createCSSInjector, getCategoryColor } from './theme'
import SignalBadge from './SignalBadge'
import { ANIM, DURATION, initMotion } from './motion'

const CSS = `
.autocomplete-wrap{position:relative;flex:1;min-width:140px}
.autocomplete-wrap input{width:100%;box-sizing:border-box}
.autocomplete-spinner{position:absolute;right:.6rem;top:50%;transform:translateY(-50%);width:12px;height:12px;border:2px solid var(--border);border-top-color:var(--accent);border-radius:50%;animation:${ANIM.spin} .6s linear infinite}
.autocomplete-dropdown{position:fixed;margin-top:0;background:var(--surface);border:1px solid var(--border-visible);border-radius:var(--radius-md);box-shadow:0 12px 32px rgba(0,0,0,.42);z-index:10000;max-height:min(420px,calc(100vh - var(--autocomplete-top,0px) - 12px));overflow-y:auto;animation:${ANIM.slideDown} ${DURATION.quick}ms ease}
.autocomplete-item{padding:.6rem .75rem;cursor:pointer;border-bottom:1px solid var(--border);border-left:3px solid transparent;transition:background .1s,border-left-color .15s}
.autocomplete-item:last-child{border-bottom:none}
.autocomplete-item.has-rating{background:color-mix(in srgb,var(--item-rating) 8%,transparent)}
.autocomplete-item.active,.autocomplete-item:hover{background:var(--surface-raised)}
.autocomplete-item.has-rating.active,.autocomplete-item.has-rating:hover{background:color-mix(in srgb,var(--item-rating) 14%,var(--surface-raised))}
.autocomplete-item-header{display:flex;align-items:center;gap:.5rem;min-width:0}
.autocomplete-name{font-size:.88rem;font-weight:600;color:var(--text);min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.autocomplete-item-header .signal-badge{flex-shrink:0}
.autocomplete-aliases{font-size:.7rem;color:var(--text-muted);margin-top:.15rem;font-style:italic;line-height:1.35}
.autocomplete-summary{font-size:.75rem;color:var(--text-secondary);margin-top:.2rem;line-height:1.4;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.autocomplete-meta{padding:.35rem .75rem;font-size:.65rem;color:var(--text-muted);border-top:1px solid var(--border);text-align:right}
@media(max-width:560px){.autocomplete-dropdown{left:12px!important;right:12px!important;width:auto!important;min-width:0!important}}
`
const inject = createCSSInjector(CSS)

export default function AutocompleteInput({
  value,
  onChange,
  onSelect,
  category = 'supplements',
  placeholder = '',
  required = false,
  className = '',
}) {
  inject()
  initMotion()
  const listboxId = useId()
  const [query, setQuery] = useState(value || '')
  const [suggestions, setSuggestions] = useState([])
  const [isOpen, setIsOpen] = useState(false)
  const [activeIdx, setActiveIdx] = useState(-1)
  const [loading, setLoading] = useState(false)
  const [meta, setMeta] = useState(null)
  const [dropdownStyle, setDropdownStyle] = useState(null)
  const inputRef = useRef(null)
  const wrapRef = useRef(null)
  const dropdownRef = useRef(null)
  const debounceRef = useRef(null)
  const queryIdRef = useRef(0)
  const prevQueryRef = useRef('')
  const prevResultsRef = useRef([])

  useEffect(() => {
    setQuery(value || '')
  }, [value])

  const updateDropdownPosition = useCallback(() => {
    const input = inputRef.current
    if (!input) return
    const rect = input.getBoundingClientRect()
    const viewportWidth = window.innerWidth || document.documentElement.clientWidth
    const preferredWidth = Math.min(Math.max(rect.width, 320), viewportWidth - 24)
    const left = Math.min(Math.max(12, rect.left), Math.max(12, viewportWidth - preferredWidth - 12))
    const top = rect.bottom + 4
    setDropdownStyle({
      top: `${top}px`,
      left: `${left}px`,
      width: `${preferredWidth}px`,
      '--autocomplete-top': `${top}px`,
    })
  }, [])

  useEffect(() => {
    const handleClick = (e) => {
      const insideDropdown = dropdownRef.current && dropdownRef.current.contains(e.target)
      const insideWrap = wrapRef.current && wrapRef.current.contains(e.target)
      if (!insideDropdown && !insideWrap) {
        setIsOpen(false)
      }
    }
    document.addEventListener('mousedown', handleClick)
    return () => document.removeEventListener('mousedown', handleClick)
  }, [])

  useEffect(() => {
    if (!isOpen || suggestions.length === 0) return undefined
    updateDropdownPosition()
    const handleUpdate = () => updateDropdownPosition()
    window.addEventListener('resize', handleUpdate)
    window.addEventListener('scroll', handleUpdate, true)
    return () => {
      window.removeEventListener('resize', handleUpdate)
      window.removeEventListener('scroll', handleUpdate, true)
    }
  }, [isOpen, suggestions.length, updateDropdownPosition])

  const fetchSuggestions = useCallback(async (q) => {
    if (!q || q.length < 3) {
      setSuggestions([])
      setIsOpen(false)
      setMeta(null)
      prevQueryRef.current = ''
      prevResultsRef.current = []
      return
    }

    const qLower = q.toLowerCase()
    const prevQ = prevQueryRef.current
    const prevResults = prevResultsRef.current

    if (prevResults.length > 0 && qLower.startsWith(prevQ) && qLower !== prevQ) {
      const filtered = prevResults.filter((s) =>
        (s.name || '').toLowerCase().includes(qLower) ||
        (s.canonical || '').toLowerCase().includes(qLower) ||
        (s.aliases || []).some((a) => a.toLowerCase().includes(qLower))
      )
      if (filtered.length > 0) {
        setSuggestions(filtered)
        setMeta({ source: 'local', query_ms: 0 })
        updateDropdownPosition()
        setIsOpen(true)
        setActiveIdx(-1)
        return
      }
    }

    const id = ++queryIdRef.current
    setLoading(true)

    try {
      const res = await api.get('/search/suggest', {
        params: { q, category, limit: 5 },
      })
      if (id !== queryIdRef.current) return
      const results = res.data.suggestions || []
      setSuggestions(results)
      setMeta(res.data.meta || null)
      prevQueryRef.current = qLower
      prevResultsRef.current = results
      if (results.length > 0) {
        updateDropdownPosition()
        setIsOpen(true)
        setActiveIdx(-1)
      }
    } catch (err) {
      if (id !== queryIdRef.current) return
      logger.error('Autocomplete fetch failed', err)
      setSuggestions([])
      setIsOpen(false)
    } finally {
      if (id === queryIdRef.current) {
        setLoading(false)
      }
    }
  }, [category, updateDropdownPosition])

  const handleInputChange = (e) => {
    const val = e.target.value
    setQuery(val)
    onChange(val)

    if (debounceRef.current) clearTimeout(debounceRef.current)
    debounceRef.current = setTimeout(() => fetchSuggestions(val), 300)
  }

  const selectSuggestion = (suggestion) => {
    setQuery(suggestion.name)
    onChange(suggestion.name)
    setIsOpen(false)
    setActiveIdx(-1)
    if (onSelect) onSelect(suggestion)
  }

  const handleKeyDown = (e) => {
    if (!isOpen || suggestions.length === 0) return

    switch (e.key) {
      case 'ArrowDown':
        e.preventDefault()
        setActiveIdx((prev) => (prev < suggestions.length - 1 ? prev + 1 : 0))
        break
      case 'ArrowUp':
        e.preventDefault()
        setActiveIdx((prev) => (prev > 0 ? prev - 1 : suggestions.length - 1))
        break
      case 'Enter':
        e.preventDefault()
        if (activeIdx >= 0 && activeIdx < suggestions.length) {
          selectSuggestion(suggestions[activeIdx])
        }
        break
      case 'Escape':
        setIsOpen(false)
        setActiveIdx(-1)
        break
      default:
        break
    }
  }

  const handleFocus = () => {
    if (suggestions.length > 0) {
      updateDropdownPosition()
      setIsOpen(true)
    }
  }

  useEffect(() => {
    return () => {
      if (debounceRef.current) clearTimeout(debounceRef.current)
    }
  }, [])

  const dropdown = isOpen && suggestions.length > 0 && dropdownStyle ? createPortal(
    <div className="autocomplete-dropdown" ref={dropdownRef} style={dropdownStyle} id={listboxId} role="listbox">
      {suggestions.map((s, idx) => {
        const ratingColor = s.scientific_rating ? getCategoryColor('rating_' + s.scientific_rating.toLowerCase()) : null
        return (
          <div
            key={`${s.canonical}-${idx}`}
            id={`${listboxId}-${idx}`}
            role="option"
            aria-selected={idx === activeIdx}
            className={`autocomplete-item ${idx === activeIdx ? 'active' : ''} ${ratingColor ? 'has-rating' : ''}`}
            style={ratingColor ? {
              '--item-rating': ratingColor,
              borderLeft: `3px solid ${ratingColor}`,
            } : {}}
            onMouseDown={(e) => { e.preventDefault(); selectSuggestion(s) }}
            onMouseEnter={() => setActiveIdx(idx)}
          >
            <div className="autocomplete-item-header">
              <span className="autocomplete-name">{s.name}</span>
              {s.scientific_rating && (
                <SignalBadge tone="meta" variant="rating" color={ratingColor} size="sm">
                  {s.scientific_rating}
                </SignalBadge>
              )}
              {!s.in_research_db && (
                <SignalBadge tone="muted" variant="status" size="sm">new</SignalBadge>
              )}
            </div>
            {s.aliases?.length > 0 && (
              <p className="autocomplete-aliases">
                Also: {s.aliases.slice(0, 4).join(', ')}
              </p>
            )}
            {(s.quick_summary || s.description) && (
              <p className="autocomplete-summary">{s.quick_summary || s.description}</p>
            )}
          </div>
        )
      })}
      {meta && (
        <div className="autocomplete-meta">
          {meta.source === 'llm' ? 'AI-generated' : meta.source === 'db_prefix' ? 'From database' : 'Cached'}
          {meta.query_ms != null && ` - ${meta.query_ms}ms`}
        </div>
      )}
    </div>,
    document.body
  ) : null

  return (
    <div className={`autocomplete-wrap ${className}`} ref={wrapRef}>
      <input
        ref={inputRef}
        type="text"
        placeholder={placeholder}
        value={query}
        onChange={handleInputChange}
        onKeyDown={handleKeyDown}
        onFocus={handleFocus}
        required={required}
        autoComplete="off"
        role="combobox"
        aria-autocomplete="list"
        aria-expanded={!!dropdown}
        aria-controls={dropdown ? listboxId : undefined}
        aria-activedescendant={dropdown && activeIdx >= 0 ? `${listboxId}-${activeIdx}` : undefined}
      />
      {loading && <span className="autocomplete-spinner" />}
      {dropdown}
    </div>
  )
}
