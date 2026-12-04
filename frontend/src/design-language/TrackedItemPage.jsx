import { useEffect, useState, useRef } from 'react'
import api from '../services/api'
import { useConfirm } from '../context/ConfirmContext'
import { mutationKey, useDataVersion, useProcessingActions, useProcessingJobs, useProcessingMutations } from '../context/ProcessingContext'
import { Tile, TileGrid } from './Tile'
import useHover from '../hooks/useHover'
import PageShell from '../components/PageShell'
import DocumentViewer from './DocumentViewer'
import AutocompleteInput from './AutocompleteInput'
import { getCategory, getCategoryColor, createCSSInjector } from './theme'
import { logger } from '../services/logger'
import useTriggerTile from '../hooks/useTriggerTile'
import TriggerTile from './TriggerTile'
import LoadingState from './LoadingState'
import EmptyState from './EmptyState'
import ErrorState from './ErrorState'
import SignalBadge from './SignalBadge'
import { initMotion } from './motion'

const CSS = `
.tracked-card{padding:.85rem 1rem}
.tracked-card.stopped{opacity:.55}
.tracked-card-main{display:flex;justify-content:space-between;align-items:flex-start;gap:.75rem}
.tracked-card-info{display:flex;flex-direction:column;gap:.15rem;flex:1;min-width:0}
.tracked-name{font-size:.95rem;color:var(--text)}
.tracked-sci{font-size:.72rem;color:var(--text-muted);font-style:italic}
.tracked-dose{font-size:.78rem;color:var(--text-muted)}
.tracked-notes{font-size:.75rem;color:var(--text-muted);margin-top:.35rem}
.tracked-summary{font-size:.78rem;color:var(--text-secondary);margin-top:.4rem;line-height:1.45;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.prov-inferred{opacity:.6;font-style:italic}
.prov-inferred::before{content:'~';margin-right:.15rem;font-size:.65rem;vertical-align:middle}
.prov-default{opacity:.45;font-style:italic}
.prov-researched{opacity:.85}
.tracked-card-actions{display:flex;gap:.25rem;align-items:center;flex-shrink:0}
`
const injectSupp = createCSSInjector(CSS)

function TrackedItemTile({ className = '', ...props }) {
  const { isHovered, onPointerEnter, onPointerLeave } = useHover()
  return (
    <Tile
      className={`${className}${isHovered ? ' tile-hovered' : ''}`}
      onPointerEnter={onPointerEnter}
      onPointerLeave={onPointerLeave}
      {...props}
    />
  )
}

function trackedRatingCategory(prefix, rating) {
  return prefix + (rating ? rating.toLowerCase() : 'unresearched')
}

function sourceDocumentIds(item) {
  const ids = Array.isArray(item?.source_document_ids) ? [...item.source_document_ids] : []
  if (item?.source_document_id && !ids.some((id) => String(id) === String(item.source_document_id))) {
    ids.push(item.source_document_id)
  }
  return ids
}

function isVisibleAfterDocumentDeletes(item, isEntityDeleted) {
  if (!isEntityDeleted) return true
  const ids = sourceDocumentIds(item)
  if (ids.length === 0) return true
  const deleted = ids.filter((id) => isEntityDeleted('document', id)).length
  if (deleted === 0) return true
  return (item.source_count || ids.length) > deleted
}

export default function TrackedItemPage({ domain, embedded, scorecard }) {
  injectSupp()
  initMotion()
  const [items, setItems] = useState([])
  const [loading, setLoading] = useState(true)
  const [editingId, setEditingId] = useState(null)
  const [form, setForm] = useState(domain.defaultForm)
  const [research, setResearch] = useState({})
  const [researching, setResearching] = useState({})
  const [card, setCard] = useState(null)
  const [viewing, setViewing] = useState(null)
  const [error, setError] = useState('')
  const formRef = useRef(null)
  const lastSuggestionRef = useRef(null)
  const loadRequest = useRef(0)
  const confirm = useConfirm()
  const { markDataChanged, mutateAction } = useProcessingActions()
  const { activeJobs } = useProcessingJobs()
  const { isMutating, getMutationState, filterDeletedEntities, isEntityDeleted } = useProcessingMutations()
  const dataVersion = useDataVersion(domain.dataVersionScopes)
  const insightsVersion = useDataVersion('insights')
  const reportsVersion = useDataVersion('reports')
  const insightTile = useTriggerTile('insight', domain.insightType, insightsVersion)
  const reportTile = useTriggerTile('report', domain.reportType, reportsVersion)
  const protocolTile = useTriggerTile('insight', domain.protocolType || '', insightsVersion)
  const hasProtocol = !!domain.protocolType
  const insightJob = activeJobs.find(j => j.jobType === 'insights')
  const reportJob = activeJobs.find(j => j.jobType === 'report')

  const fetchResearch = async (item) => {
    const name = typeof item === 'string'
      ? item
      : item.canonical_name || item[domain.nameField]
    const key = domain.keyFn(item)
    const current = research[key]
    if (!name || researching[key] || current?._failed) return null
    if (current?.researched_at && !current._quick) return current
    const preview = typeof item !== 'string' ? item.research_preview : null
    if (preview) {
      setResearch((r) => ({ ...r, [key]: { ...preview, _quick: true } }))
    }
    setResearching((r) => ({ ...r, [key]: true }))

    if (!preview) {
      api.get('/search/suggest', { params: { q: name, category: domain.autocompleteCategory, limit: 1 } })
        .then((res) => {
          const suggestions = res.data.suggestions || []
          if (suggestions.length > 0) {
            setResearch((r) => {
              if (r[key]?._failed || (r[key] && !r[key]._quick)) return r
              return { ...r, [key]: { ...suggestions[0], _quick: true } }
            })
          }
        })
        .catch((err) => logger.warn(`${domain.entityLabel} quick suggest failed`, name, err))
    }

    try {
      const res = await api.get(`${domain.apiBase}/research/${encodeURIComponent(name)}`)
      setResearch((r) => ({ ...r, [key]: res.data }))
      return res.data
    } catch (err) {
      logger.error(`${domain.entityLabel} research fetch failed`, name, err)
      setResearch((r) => {
        if (r[key] && !r[key]._quick) return r
        return { ...r, [key]: { _failed: true } }
      })
      return null
    } finally {
      setResearching((r) => ({ ...r, [key]: false }))
    }
  }

  const load = () => {
    const requestId = ++loadRequest.current
    api.get(domain.apiBase)
      .then((res) => {
        if (requestId !== loadRequest.current) return
        const rows = filterDeletedEntities(domain.entity, res.data || [])
          .filter((item) => isVisibleAfterDocumentDeletes(item, isEntityDeleted))
        setItems(rows)
        setError('')
        setResearch((prev) => {
          const next = { ...prev }
          rows.forEach((item) => {
            if (item.research_preview) next[domain.keyFn(item)] = { ...item.research_preview, _quick: true }
          })
          return next
        })
        rows.forEach((item) => {
          if (!item.research_preview?.researched_at) fetchResearch(item)
        })
      })
      .catch((err) => {
        logger.error(`${domain.entityLabelPlural} load failed`, err)
        setError(`Failed to load ${domain.entityLabelPlural}.`)
      })
      .finally(() => setLoading(false))
    if (domain.scorecardKey && scorecard) {
      setCard(scorecard[domain.scorecardKey] || null)
    } else if (domain.scorecardKey) {
      api.get('/health/scorecard')
        .then((res) => setCard(res.data?.[domain.scorecardKey] || null))
        .catch((err) => logger.error(`${domain.entityLabel} scorecard fetch failed`, err))
    }
  }

  useEffect(() => { load() }, [dataVersion]) // eslint-disable-line react-hooks/exhaustive-deps

  const resetForm = () => {
    setForm(domain.defaultForm)
    setEditingId(null)
  }

  const handleSubmit = async (e) => {
    e.preventDefault()
    const payload = domain.formToPayload(form)
    if (!editingId) payload.started_at = new Date().toISOString()
    const isEditing = !!editingId
    const submitKey = mutationKey(domain.entity, editingId || 'form')

    try {
      const res = await mutateAction({
        key: submitKey,
        entity: domain.entity,
        id: editingId || 'form',
        action: isEditing ? 'update' : 'create',
        label: domain.entityLabel.toLowerCase(),
        scopes: domain.markDataChangedScopes,
        request: () => isEditing
          ? api.put(`${domain.apiBase}/${editingId}`, payload)
          : api.post(domain.apiBase, payload),
        onSuccess: (result) => {
          const saved = result.data
          if (saved?.id) {
            setItems((prev) => isEditing
              ? prev.map((item) => item.id === saved.id ? saved : item)
              : [saved, ...prev.filter((item) => item.id !== saved.id)])
          }
        },
      })
      if (!isEditing) {
        const quick = lastSuggestionRef.current
        if (quick && quick.scientific_rating) {
          const quickKey = domain.keyFn(res?.data || payload)
          setResearch((r) => ({ ...r, [quickKey]: { ...quick, _quick: true } }))
        }
        lastSuggestionRef.current = null
      }
      if (res?.data) fetchResearch(res.data)
    } catch (err) {
      if (err?.response?.status === 409) {
        const detail = err.response.data?.detail
        setError(typeof detail === 'object' ? detail.message : (detail || 'Already in your list.'))
        return
      }
      setError(`Failed to save ${domain.entityLabel.toLowerCase()}.`)
      return
    }
    setError('')
    resetForm()
  }

  const handleDelete = async (id) => {
    const ok = await confirm({ message: domain.deleteConfirmMessage })
    if (!ok) return
    try {
      await mutateAction({
        key: mutationKey(domain.entity, id),
        entity: domain.entity,
        id,
        action: 'delete',
        label: domain.entityLabel.toLowerCase(),
        scopes: domain.markDataChangedScopes,
        request: () => api.delete(`${domain.apiBase}/${id}`),
        onSuccess: () => setItems((prev) => prev.filter((item) => item.id !== id)),
      })
    } catch (err) {
      logger.error(`${domain.entityLabel} delete failed`, err)
    }
  }

  const handleToggleStopped = domain.hasToggleStopped ? async (item) => {
    const payload = item.stopped_at
      ? { restart: true }
      : { stopped_at: new Date().toISOString() }
    try {
      await mutateAction({
        key: mutationKey(domain.entity, item.id),
        entity: domain.entity,
        id: item.id,
        action: 'toggle',
        label: domain.entityLabel.toLowerCase(),
        scopes: domain.markDataChangedScopes,
        request: () => api.put(`${domain.apiBase}/${item.id}`, payload),
        onSuccess: (res) => {
          if (res.data?.id) {
            setItems((prev) => prev.map((row) => row.id === res.data.id ? res.data : row))
          }
        },
      })
    } catch (err) {
      logger.error(`${domain.entityLabel} status update failed`, err)
    }
  } : undefined

  const refreshResearch = async (item) => {
    const name = item.canonical_name || item[domain.nameField]
    const key = domain.keyFn(item)
    if (!name || researching[key]) return
    const ok = await confirm({
      title: `Refresh ${domain.entityLabel.toLowerCase()} research?`,
      message: `This will run fresh AI research for ${name} and may cost a real API call. Continue?`,
      confirmLabel: 'Refresh',
    })
    if (!ok) return
    setResearching((r) => ({ ...r, [key]: true }))
    try {
      const res = await api.get(`${domain.apiBase}/research/${encodeURIComponent(name)}`, {
        params: { auto_research: true, force: true },
        timeout: 180000,
      })
      setResearch((r) => ({ ...r, [key]: res.data }))
      markDataChanged?.(domain.markDataChangedScopes)
    } catch (err) {
      logger.error(`${domain.entityLabel} research refresh failed`, name, err)
      setError(`Failed to refresh ${domain.entityLabel.toLowerCase()} research.`)
    } finally {
      setResearching((r) => ({ ...r, [key]: false }))
    }
  }

  const openItem = async (item) => {
    const current = research[domain.keyFn(item)] || item.research_preview
    const full = current && !current._quick ? current : (await fetchResearch(item)) || current
    if (!full || full._failed) return
    setViewing({ title: item[domain.nameField], extractions: item, research: full })
  }

  const startEdit = (item) => {
    setEditingId(item.id)
    setForm(domain.itemToForm(item))
    formRef.current?.scrollIntoView({ behavior: 'smooth' })
  }

  const formPending = isMutating?.(mutationKey(domain.entity, editingId || 'form'))
  const visibleItems = items.filter((item) => isVisibleAfterDocumentDeletes(item, isEntityDeleted))
  const secondaryName = (item) => {
    const displayName = item[domain.nameField]?.trim().toLowerCase()
    const canonicalName = item.canonical_name?.trim()
    if (!canonicalName || canonicalName.toLowerCase() === displayName) return ''
    return canonicalName
  }

  const content = (
    <>
      {!embedded && (
        <header className="page-header">
          <h2>{domain.pageTitle}</h2>
          <p className="subtitle">{domain.pageSubtitle}</p>
        </header>
      )}

      <div ref={formRef} className="card-glass tracked-add-card">
        <h4>{editingId ? `Edit ${domain.entityLabel}` : `Add ${domain.entityLabel}`}</h4>
        <form onSubmit={handleSubmit} className="tracked-add-form">
          <AutocompleteInput
            placeholder={domain.autocompletePlaceholder}
            value={form[domain.nameField]}
            category={domain.autocompleteCategory}
            onChange={(val) => setForm({ ...form, [domain.nameField]: val })}
            onSelect={(suggestion) => {
              lastSuggestionRef.current = suggestion
              setForm((f) => ({
                ...f,
                [domain.nameField]: suggestion.name,
                form: suggestion.suggested_form || f.form,
                dose_mg: suggestion.suggested_dose_mg != null ? String(suggestion.suggested_dose_mg) : f.dose_mg,
                ...('frequency' in f ? { frequency: suggestion.suggested_frequency || f.frequency } : {}),
              }))
            }}
            required
          />
          {domain.renderFormFields({ form, setForm, editingId })}
          <button type="submit" disabled={!!formPending}>{formPending ? 'Saving...' : editingId ? 'Save' : 'Add'}</button>
          {editingId && <button type="button" className="btn-ghost btn-small" onClick={resetForm}>Cancel</button>}
        </form>
      </div>

      {loading ? (
        <LoadingState>Loading {domain.entityLabelPlural}...</LoadingState>
      ) : error ? (
        <ErrorState actionLabel="Retry" onAction={() => { setError(''); setLoading(true); load(); }}>
          <p><strong>Could not load {domain.entityLabelPlural}</strong></p>
          <p>{error}</p>
        </ErrorState>
      ) : visibleItems.length === 0 ? (
        <EmptyState><p>No {domain.entityLabelPlural} tracked yet.</p></EmptyState>
      ) : (
        <TileGrid minTileWidth="280px" gap="0.5rem" orderKey={`stack:${domain.entityLabelPlural}`} reorderable hoverable>
          {domain.renderHeaderCard({ card })}

          <TriggerTile
            category={domain.insightCategory}
            label={domain.insightLabel}
            hint={domain.insightHint}
            latest={insightTile.latest}
            loading={insightTile.loading}
            job={insightJob}
            onGenerate={insightTile.generate}
            onRemove={insightTile.remove}
            pendingState={insightTile.removing ? 'Deleting' : ''}
            pendingLabel="Deleting"
            onView={(run) => {
              const Icon = getCategory(domain.insightViewIcon).icon
                return setViewing({
                  title: <><Icon size={18} /> {domain.insightViewTitle}</>,
                  content: run.insights?.card_summary || '',
                  extractions: run.insights,
                  onDelete: insightTile.remove,
                  pendingKey: mutationKey('insight', run.id),
                })
              }}
            getRating={(r) => r.insights?.assessment || null}
            getSummary={(r) => r.insights?.card_summary || null}
            getMeta={domain.insightMeta ? (r) => domain.insightMeta(r) : undefined}
          />

          <TriggerTile
            category={domain.reportCategory}
            label={domain.reportLabel}
            hint={domain.reportHint}
            latest={reportTile.latest}
            loading={reportTile.loading}
            job={reportJob}
            onGenerate={reportTile.generate}
            onRemove={reportTile.remove}
            pendingState={reportTile.removing ? 'Deleting' : ''}
            pendingLabel="Deleting"
            onView={(r) => setViewing({ title: r.title, content: r.content_md, extractions: { report_type: r.report_type, title: r.title, created_at: r.created_at }, onDelete: reportTile.remove, pendingKey: mutationKey('report', r.id) })}
            getSummary={(r) => r.title}
          />

          {hasProtocol && (
            <TriggerTile
              category={domain.protocolCategory}
              label={domain.protocolLabel}
              hint={domain.protocolHint}
              latest={protocolTile.latest}
              loading={protocolTile.loading}
              job={insightJob}
              onGenerate={protocolTile.generate}
              onRemove={protocolTile.remove}
              pendingState={protocolTile.removing ? 'Deleting' : ''}
              pendingLabel="Deleting"
              onView={(run) => {
                const Icon = getCategory(domain.protocolCategory).icon
                return setViewing({
                  title: <><Icon size={18} /> {domain.protocolLabel}</>,
                  content: run.insights?.card_summary || '',
                  extractions: run.insights,
                  onDelete: protocolTile.remove,
                  pendingKey: mutationKey('insight', run.id),
                })
              }}
              getRating={(r) => r.insights?.assessment || null}
              getSummary={(r) => r.insights?.card_summary || null}
            />
          )}

          {visibleItems.map((item) => {
            const key = domain.keyFn(item)
            const itemMutation = getMutationState?.(mutationKey(domain.entity, item.id))
            const itemPendingLabel = itemMutation?.action === 'delete' ? 'Deleting' : itemMutation ? 'Saving' : ''
            const r = research[key] || item.research_preview
            const rating = r?.scientific_rating
            const ratingColor = rating ? getCategoryColor(domain.ratingPrefix + rating.toLowerCase()) : null
            return (
              <TrackedItemTile
                key={item.id}
                width="quarter"
                category={trackedRatingCategory(domain.ratingPrefix, rating)}
                className={`tracked-card${item.stopped_at ? ' stopped' : ''}`}
                pendingState={itemMutation?.status === 'pending' ? itemPendingLabel : ''}
                pendingLabel={itemPendingLabel}
                onRemove={() => handleDelete(item.id)}
                onRefresh={() => refreshResearch(item)}
                refreshLabel={`Refresh research for ${item[domain.nameField]}`}
                refreshTooltip="Refresh research"
                refreshLoading={!!researching[key]}
                refreshDisabled={!!researching[key]}
                onPauseToggle={domain.hasToggleStopped ? () => handleToggleStopped(item) : undefined}
                paused={!!item.stopped_at}
                pauseLabel={`Pause ${item[domain.nameField]}`}
                resumeLabel={`Resume ${item[domain.nameField]}`}
                pauseTooltip="Pause tracking"
                resumeTooltip="Resume tracking"
                onEdit={() => startEdit(item)}
                editLabel={`Edit ${item[domain.nameField]}`}
                editTooltip="Edit"
                onClick={() => openItem(item)}
              >
                <div className="tracked-card-main">
                  <div className="tracked-card-info">
                    <strong className="tracked-name">{item[domain.nameField]}</strong>
                    {secondaryName(item) && <span className="tracked-sci">{secondaryName(item)}</span>}
                    {domain.renderItemMeta(item)}
                    {item.source_count > 1 && <span className="tracked-source-count">{item.source_count} sources</span>}
                  </div>
                  {(rating || researching[key]) && (
                    <div className="tracked-card-actions" onClick={(e) => e.stopPropagation()}>
                      {rating && (
                        <SignalBadge
                          tone="meta"
                          variant="rating"
                          color={ratingColor}
                          source={r?.rating_source || ''}
                          size="sm"
                        >
                          {rating}
                        </SignalBadge>
                      )}
                      {researching[key] && <SignalBadge tone="info" state="loading" size="sm">...</SignalBadge>}
                    </div>
                  )}
                </div>
                {item.notes && <p className="tracked-notes">{item.notes}</p>}
                {r && r.quick_summary && (
                  <p className="tracked-summary">{r.quick_summary}</p>
                )}
              </TrackedItemTile>
            )
          })}
        </TileGrid>
      )}
    </>
  )

  return (
    <>
      <PageShell embedded={embedded} pageClass={domain.pageClass}>{content}</PageShell>
      {viewing && (
        <DocumentViewer
          title={viewing.title}
          content={viewing.content || ''}
          extractions={viewing.extractions || (viewing.research ? null : {})}
          researchSections={viewing.research || undefined}
          onClose={() => setViewing(null)}
          pendingState={getMutationState?.(viewing.pendingKey)?.status === 'pending' ? 'Deleting' : ''}
          pendingLabel="Deleting"
          onDelete={viewing.onDelete ? async () => {
            const deleted = await viewing.onDelete()
            if (deleted) setViewing(null)
          } : undefined}
        />
      )}
    </>
  )
}
