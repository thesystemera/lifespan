import { useState, useEffect, useCallback, useRef } from 'react'
import api from '../services/api'
import { logger } from '../services/logger'
import { getCategory } from '../design-language/theme'
import { mutationKey, useDataVersion, useProcessingActions, useProcessingMutations } from '../context/ProcessingContext'
import { useConfirm } from '../context/ConfirmContext'

export function useAnalysisTypes(apiPath, categoryPrefix, initialType) {
  const [types, setTypes] = useState({})
  const [currentType, setCurrentType] = useState(initialType)
  useEffect(() => {
    api.get(apiPath).then((res) => {
      const next = {}
      ;(res.data || []).forEach((t) => {
        const reqs = (t.requires || [])
        const reqsAny = t.requires_any
        const allReqs = [...reqs, ...(reqsAny ? [`any: ${reqsAny.join(', ')}`] : [])]
        const reqHint = allReqs.length > 0 ? ` Requires: ${allReqs.join(', ')}.` : ''
        next[t.key] = {
          icon: getCategory(categoryPrefix + t.key).icon,
          label: t.label,
          hint: t.hint + reqHint,
          requires: reqs,
          requires_any: reqsAny,
          cooldown: {
            blocked: !!t.blocked,
            days_remaining: t.days_remaining || 0,
            cooldown_days: t.cooldown_days || 0,
            last_generated_at: t.last_generated_at || null,
            last_generated_id: t.last_generated_id || null,
          },
        }
      })
      setTypes(next)
      setCurrentType((prev) => (prev && next[prev]) ? prev : '')
    }).catch((err) => logger.warn(`Failed to load analysis types from ${apiPath}`, err))
  }, [apiPath, categoryPrefix])
  return { types, currentType, setCurrentType }
}

export function useAnalysisHistory({ entity, scope, loadPath, loadExtract, deletePath, deleteScopes, deleteLabel }) {
  const [items, setItems] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const { mutateAction } = useProcessingActions()
  const { filterDeletedEntities } = useProcessingMutations()
  const confirm = useConfirm()
  const version = useDataVersion(scope)

  const configRef = useRef({ entity, loadPath, loadExtract, deletePath, deleteScopes, deleteLabel })
  configRef.current = { entity, loadPath, loadExtract, deletePath, deleteScopes, deleteLabel }
  const filterRef = useRef(filterDeletedEntities)
  filterRef.current = filterDeletedEntities
  const mutateRef = useRef(mutateAction)
  mutateRef.current = mutateAction
  const confirmRef = useRef(confirm)
  confirmRef.current = confirm

  const reload = useCallback(async () => {
    const { entity, loadPath, loadExtract } = configRef.current
    try {
      setLoading(true)
      const res = await api.get(loadPath)
      setItems(filterRef.current(entity, loadExtract(res)))
      setError('')
    } catch (err) {
      logger.error(`${entity} history load failed`, err)
      setError(`Failed to load ${entity} history.`)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { reload() }, [reload, version])

  const deleteItem = useCallback(async (id, viewing, setViewing) => {
    const { entity, deletePath, deleteScopes, deleteLabel } = configRef.current
    const ok = await confirmRef.current({ message: `Delete this ${deleteLabel || entity}?` })
    if (!ok) return false
    try {
      await mutateRef.current({
        key: mutationKey(entity, id),
        entity,
        id,
        action: 'delete',
        label: deleteLabel || entity,
        scopes: deleteScopes,
        request: () => api.delete(deletePath(id)),
        onSuccess: () => {
          setItems((prev) => prev.filter((x) => x.id !== id))
          if (viewing?.id === id) setViewing(null)
        },
      })
      return true
    } catch (err) {
      logger.error(`${entity} delete failed`, err)
      return false
    }
  }, [])

  return { items, setItems, loading, error, setError, reload, deleteItem }
}
