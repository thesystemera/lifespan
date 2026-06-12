import { logger } from '../services/logger'

export const safeStorage = {
  get(key) {
    try { return localStorage.getItem(key) } catch { return null }
  },
  set(key, value) {
    try { localStorage.setItem(key, value) } catch { logger.warn('localStorage.set failed', key) }
  },
  remove(key) {
    try { localStorage.removeItem(key) } catch { logger.warn('localStorage.remove failed', key) }
  },
}
