import { useState, useCallback, useRef } from 'react'

export function useLocalStorage(key, defaultValue = null) {
  const [value, setValue] = useState(() => {
    try {
      const stored = localStorage.getItem(key)
      return stored !== null ? JSON.parse(stored) : defaultValue
    } catch {
      return defaultValue
    }
  })

  const keyRef = useRef(key)
  keyRef.current = key

  const set = useCallback((newValue) => {
    setValue((prev) => {
      const val = typeof newValue === 'function' ? newValue(prev) : newValue
      try {
        localStorage.setItem(keyRef.current, JSON.stringify(val))
      } catch { /* quota exceeded, ignore */ }
      return val
    })
  }, [])

  const remove = useCallback(() => {
    setValue(defaultValue)
    try { localStorage.removeItem(keyRef.current) } catch { /* */ }
  }, [defaultValue])

  return [value, set, remove]
}
