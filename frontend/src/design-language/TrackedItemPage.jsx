import { useEffect, useState, useRef } from 'react'
import api from '../services/api'
import { useConfirm } from '../context/ConfirmContext'
import { mutationKey, useDataVersion, useProcessingActions, useProcessingJobs, useProcessingMutations } from '../context/ProcessingContext'
import { Tile, TileGrid } from './Tile'
import PageShell from '../components/PageShell'
import DocumentViewer from './DocumentViewer'
import AutocompleteInput from './AutocompleteInput'
import { getCategory, getCategoryColor, createCSSInjector } from './theme'
import { logger } from '../services/logger'
import useTriggerTile from '../hooks/useTriggerTile'
import TriggerTile from './TriggerTile'
import LoadingState from './LoadingState'
import EmptyState from './EmptyState'
import { ANIM, DURATION, initMotion } from './motion'

const CSS = `
.supp-card{padding:.85rem 1rem}
.supp-card.stopped{opacity:.55}
.supp-card-main{display:flex;justify-content:space-between;align-items:flex-start;gap:.75rem}
.supp-card-info{display:flex;flex-direction:column;gap:.15rem;flex:1;min-width:0}
.supp-name{font-size:.95rem;color:var(--text)}
.supp-dose{font-size:.78rem;color:var(--text-muted)}
.supp-notes{font-size:.75rem;color:var(--text-muted);margin-top:.35rem}
.supp-summary{font-size:.78rem;color:var(--text-secondary);margin-top:.4rem;line-height:1.45;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.supp-card-actions{display:flex;gap:.25rem;align-items:center;flex-shrink:0}
.research-badge{font-size:.65rem;padding:.15rem .45rem;text-transform:uppercase;letter-spacing:.03em}
.research-badge.researching{background:var(--surface-raised);color:var(--accent);animation:${ANIM.pulse} 1.5s ease infinite}
.supp-research-popup{margin-top:.6rem;padding-top:.6rem;border-top:1px solid var(--border);animation:${ANIM.slideDown} ${DURATION.normal}ms ease;max-height:420px;overflow-y:auto}
.supp-research-inline{margin-top:.5rem;padding-top:.5rem;border-top:1px solid var(--border);animation:${ANIM.slideDown} ${DURATION.normal}ms ease}
.research-rating{font-size:.82rem;color:var(--text-secondary);margin-bottom:.35rem}
.research-quick{font-size:.82rem;color:var(--text);line-height:1.5;margin-bottom:.6rem}
.research-section{margin-bottom:.55rem}
.research-section h5{font-size:.7rem;text-transform:uppercase;letter-spacing:.05em;color:var(--text-muted);margin-bottom:.25rem;font-weight:600}
.research-section p{font-size:.78rem;color:var(--text-secondary);line-height:1.55}
.research-benefits{list-style:none;display:flex;flex-direction:column;gap:.35rem}
.research-benefits li{font-size:.8rem;color:var(--text-secondary);display:flex;align-items:flex-start;gap:.4rem}
.research-benefits li strong{display:block;font-size:.82rem;color:var(--text)}
.evidence-dot{width:6px;height:6px;border-radius:50%;flex-shrink:0;margin-top:.4rem;background:var(--text-muted)}
.evidence-dot.strong{background:var(--success)}
.evidence-dot.moderate{background:var(--accent)}
.evidence-dot.limited{background:var(--warning)}
.evidence-level{font-size:.65rem;font-weight:700;text-transform:uppercase;letter-spacing:.03em;margin-left:.35rem;padding:.1rem .35rem;border-radius:999px;background:rgba(255,255,255,.05)}
.benefit-detail{font-size:.75rem;color:var(--text-muted);margin-top:.15rem;line-height:1.45}
.research-date{display:block;font-size:.68rem;color:var(--text-muted);margin-top:.5rem;padding-top:.4rem;border-top:1px solid var(--border)}
.stopped-badge{color:var(--danger);font-weight:600}
`
const injectSupp = createCSSInjector(CSS)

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
    if (!name || researching[key]) return
    if (research[key]?._failed) return
    if (research[key]?.researched_at) return
    if (typeof item !== 'string' && item.research_preview) {
      setResearch((r) => ({ ...r, [key]: { ...item.research_preview, _quick: true } }))
    }
    setResearching((r) => ({ ...r, [key]: true }))

    api.get('/search/autocomplete', { params: { q: name, category: domain.autocompleteCategory, limit: 1 } })
      .then((res) => {
        const suggestions = res.data.suggestions || []
        if (suggestions.length > 0) {
          setResearch((r) => {
            if (r[key]?._failed || (r[key] && !r[key]._quick)) return r
            return { ...r, [key]: { ...suggestions[0], _quick: true } }
          })
        }
      })
      .catch(() => {})

    try {
      const res = await api.get(`${domain.apiBase}/research/${encodeURIComponent(name)}`)
      setResearch((r) => ({ ...r, [key]: res.data }))
    } catch (err) {
      logger.error(`${domain.entityLabel} research fetch failed`, name, err)
      setResearch((r) => {
        if (r[key] && !r[key]._quick) return r
        return { ...r, [key]: { _failed: true } }
      })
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
        setResearch((prev) => {
          const next = { ...prev }
          rows.forEach((item) => {
            if (item.research_preview) next[domain.keyFn(item)] = { ...item.research_preview, _quick: true }
          })
          return next
        })
        rows.forEach((item) => fetchResearch(item))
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
          const name = payload[domain.nameField]
          setResearch((r) => ({ ...r, [name]: { ...quick, _quick: true } }))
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

      <div ref={formRef} className="card-glass supp-add-card">
        <h4>{editingId ? `Edit ${domain.entityLabel}` : `Add ${domain.entityLabel}`}</h4>
        <form onSubmit={handleSubmit} className="supp-add-form">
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
        <EmptyState>
          <p><strong>Could not load {domain.entityLabelPlural}</strong></p>
          <p>{error}</p>
          <button className="btn-primary" onClick={() => { setError(''); setLoading(true); load(); }} style={{ marginTop: '0.75rem' }}>Retry</button>
        </EmptyState>
      ) : visibleItems.length === 0 ? (
        <EmptyState><p>No {domain.entityLabelPlural} tracked yet.</p></EmptyState>
      ) : (
        <TileGrid minTileWidth="280px" gap="0.5rem" orderKey={`stack:${domain.entityLabelPlural}`} reorderable>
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
              <Tile
                key={item.id}
                width="quarter"
                category={domain.ratingCategory(rating)}
                className={`supp-card${item.stopped_at ? ' stopped' : ''}`}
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
                onClick={() => r && setViewing({
                  title: item[domain.nameField],
                  extractions: item,
                  research: r,
                })}
              >
                <div className="supp-card-main">
                  <div className="supp-card-info">
                    <strong className="supp-name">{item[domain.nameField]}</strong>
                    {secondaryName(item) && <span className="supp-dose">{secondaryName(item)}</span>}
                    {domain.renderItemMeta(item)}
                    {item.source_count > 1 && <span className="supp-source-count">{item.source_count} sources</span>}
                  </div>
                  {(rating || researching[key]) && (
                    <div className="supp-card-actions" onClick={(e) => e.stopPropagation()}>
                      {rating && (
                        <span
                          className="badge research-badge"
                          data-source={r?.rating_source || undefined}
                          style={{ '--rating-color': ratingColor }}
                        >
                          {rating}
                        </span>
                      )}
                      {researching[key] && <span className="badge research-badge researching">...</span>}
                    </div>
                  )}
                </div>
                {item.notes && <p className="supp-notes">{item.notes}</p>}
                {r && r.quick_summary && (
                  <p className="supp-summary">{r.quick_summary}</p>
                )}
              </Tile>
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
