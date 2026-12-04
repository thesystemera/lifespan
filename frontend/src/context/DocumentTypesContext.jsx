import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import api from '../services/api'
import { logger } from '../services/logger'
import { getCategory, getIconComponent } from '../design-language/theme'

const DocumentTypesContext = createContext(null)

export function DocumentTypesProvider({ children }) {
  const [types, setTypes] = useState({})

  useEffect(() => {
    api.get('/documents/types').then((res) => {
      const next = {}
      ;(res.data || []).forEach((t) => {
        next[t.key] = {
          ...t,
          icon: getIconComponent(t.icon, getCategory('documents').icon),
        }
      })
      setTypes(next)
    }).catch((err) => logger.warn('Failed to load document types', err))
  }, [])

  const getDocumentType = useCallback((key) => {
    if (key && types[key]) return types[key]
    return getCategory(key || 'documents')
  }, [types])

  const value = useMemo(() => ({ types, getDocumentType }), [types, getDocumentType])

  return <DocumentTypesContext.Provider value={value}>{children}</DocumentTypesContext.Provider>
}

export function useDocumentTypes() {
  return useContext(DocumentTypesContext) || { types: {}, getDocumentType: getCategory }
}
