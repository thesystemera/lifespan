import axios from 'axios'
import { logger } from './logger'
import { performLogout, storeTokens, tokenExpired, TOKEN_KEY, REFRESH_TOKEN_KEY } from './authBus'

const AUTH_PATHS = ['/auth/login', '/auth/register', '/auth/refresh', '/auth/logout', '/auth/signup-options']
const RETRYABLE_METHODS = new Set(['get', 'head', 'options'])
const SESSION_EXPIRED_STATUSES = new Set([400, 401, 403])
const TOKEN_REFRESH_SKEW_SECONDS = 30

const api = axios.create({
  baseURL: '/api',
  timeout: 30000,
})

let refreshInFlight = null

function isAuthPath(url = '') {
  return AUTH_PATHS.some((path) => url.startsWith(path))
}

function withRefreshLock(fn) {
  if (navigator.locks?.request) return navigator.locks.request('lifespan-auth-refresh', fn)
  return fn()
}

function bearerOf(config) {
  const header = config?.headers?.Authorization || config?.headers?.authorization || ''
  return String(header).replace(/^Bearer\s+/i, '') || null
}

async function runRefresh(failedToken) {
  const current = localStorage.getItem(TOKEN_KEY)
  if (current && current !== failedToken && !tokenExpired(current, TOKEN_REFRESH_SKEW_SECONDS)) return current
  const refreshToken = localStorage.getItem(REFRESH_TOKEN_KEY)
  if (!refreshToken) {
    const err = new Error('Session expired')
    err.sessionExpired = true
    throw err
  }
  try {
    const res = await axios.post('/api/auth/refresh', { refresh_token: refreshToken }, { timeout: 15000 })
    storeTokens(res.data)
    return res.data.access_token
  } catch (err) {
    if (SESSION_EXPIRED_STATUSES.has(err.response?.status)) err.sessionExpired = true
    throw err
  }
}

export function refreshAccessToken(failedToken = localStorage.getItem(TOKEN_KEY)) {
  if (!refreshInFlight) {
    refreshInFlight = withRefreshLock(() => runRefresh(failedToken))
      .catch((err) => {
        if (err.sessionExpired) {
          logger.warn('Session expired - signing out')
          performLogout({ redirect: true, revoke: false })
        } else {
          logger.warn('Token refresh failed', err)
        }
        throw err
      })
      .finally(() => { refreshInFlight = null })
  }
  return refreshInFlight
}

export function revokeSession() {
  const refreshToken = localStorage.getItem(REFRESH_TOKEN_KEY)
  if (!refreshToken) return Promise.resolve()
  return axios.post('/api/auth/logout', { refresh_token: refreshToken }, { timeout: 5000 })
    .catch((err) => logger.warn('Session revoke failed', err))
}

export async function getAccessToken() {
  const token = localStorage.getItem(TOKEN_KEY)
  if (!token) return null
  if (!tokenExpired(token, TOKEN_REFRESH_SKEW_SECONDS)) return token
  try {
    return await refreshAccessToken(token)
  } catch {
    return null
  }
}

api.interceptors.request.use(async (config) => {
  let token = localStorage.getItem(TOKEN_KEY)
  if (token && !isAuthPath(config.url) && tokenExpired(token, TOKEN_REFRESH_SKEW_SECONDS)) {
    try {
      token = await refreshAccessToken(token)
    } catch (err) {
      if (err.sessionExpired) throw err
    }
  }
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

api.interceptors.response.use(
  (response) => response,
  async (error) => {
    if (axios.isCancel(error) || error.sessionExpired) return Promise.reject(error)
    const config = error.config
    const status = error.response?.status

    if (config && status === 401 && !config.__authRetried && !isAuthPath(config.url)) {
      config.__authRetried = true
      try {
        await refreshAccessToken(bearerOf(config))
      } catch {
        return Promise.reject(error)
      }
      return api(config)
    }

    const method = String(config?.method || 'get').toLowerCase()
    if (config && RETRYABLE_METHODS.has(method) && (!error.response || status >= 500)) {
      config.__retryCount = config.__retryCount || 0
      if (config.__retryCount < 3) {
        config.__retryCount++
        const delay = Math.pow(2, config.__retryCount) * 1000
        await new Promise((resolve) => setTimeout(resolve, delay))
        return api(config)
      }
    }

    if (status === 429) {
      const detail = error.response?.data?.detail
      const friendly = typeof detail === 'object'
        ? (detail.message || detail.detail || 'Daily limit reached')
        : (detail || 'Rate limit reached. Try again tomorrow.')
      error.friendlyMessage = friendly
      if (error.response?.data) {
        error.response.data.detail = friendly
      }
      window.dispatchEvent(new CustomEvent('lifespan:ratelimit', { detail: friendly }))
    }
    return Promise.reject(error)
  }
)

export function extractApiError(err, fallback = 'Something went wrong') {
  const detail = err?.response?.data?.detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) return detail.map((d) => d?.msg).filter(Boolean).join(', ') || fallback
  if (detail && typeof detail === 'object') return detail.message || detail.detail || err?.message || fallback
  return err?.message || fallback
}

export async function getStripeKey() {
  const res = await api.get('/stripe/key')
  return res.data.publishableKey
}

export async function createStripeCheckout() {
  const res = await api.post('/stripe/create-checkout-session')
  return res.data.id
}

export async function createStripePortal() {
  const res = await api.post('/stripe/portal')
  return res.data.url
}

export default api
