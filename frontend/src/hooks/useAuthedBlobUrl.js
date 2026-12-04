import { useEffect, useState } from 'react'
import api from '../services/api'
import { logger } from '../services/logger'

export default function useAuthedBlobUrl(url) {
  const [blobUrl, setBlobUrl] = useState(null)

  useEffect(() => {
    if (!url) {
      setBlobUrl(null)
      return undefined
    }
    let objectUrl = null
    let cancelled = false
    api.get(url.replace(/^\/api(?=\/)/, ''), { responseType: 'blob' })
      .then((res) => {
        if (cancelled) return
        objectUrl = URL.createObjectURL(res.data)
        setBlobUrl(objectUrl)
      })
      .catch((err) => {
        if (!cancelled) {
          logger.warn('Authenticated image load failed', url, err)
          setBlobUrl(null)
        }
      })
    return () => {
      cancelled = true
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [url])

  return blobUrl
}
