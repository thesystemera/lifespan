import axios from 'axios'
import { logger } from './logger'
import { performLogout } from './authBus'

const api = axios.create({
  baseURL: '/api',
  timeout: 30000,
})

api.interceptors.request.use((config) => {
  const token = localStorage.getItem('token')
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

api.interceptors.response.use(
  (response) => response,
  async (error) => {
    const config = error.config

    if (config && !error.response || (error.response && error.response.status >= 500)) {
      config.__retryCount = config.__retryCount || 0
      if (config.__retryCount < 3) {
        config.__retryCount++
        const delay = Math.pow(2, config.__retryCount) * 1000
        await new Promise((resolve) => setTimeout(resolve, delay))
        return api(config)
      }
    }

    if (error.response?.status === 401) {
      logger.warn('401 received — clearing session and redirecting to login')
      performLogout({ redirect: true })
    }
    if (error.response?.status === 429) {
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
