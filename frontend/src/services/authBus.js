let _handlers = []

export const TOKEN_KEY = 'token'
export const REFRESH_TOKEN_KEY = 'refresh_token'
export const USER_KEY = 'user'

export function registerLogoutHandler(fn) {
  _handlers.push(fn)
  return () => {
    _handlers = _handlers.filter((h) => h !== fn)
  }
}

export function performLogout({ redirect = true, revoke = true } = {}) {
  _handlers.forEach((fn) => fn({ redirect, revoke }))
}

export function storeTokens({ access_token, refresh_token }) {
  localStorage.setItem(TOKEN_KEY, access_token)
  if (refresh_token) localStorage.setItem(REFRESH_TOKEN_KEY, refresh_token)
  window.dispatchEvent(new CustomEvent('auth:token', { detail: access_token }))
}

export function clearStoredSession() {
  localStorage.removeItem(TOKEN_KEY)
  localStorage.removeItem(REFRESH_TOKEN_KEY)
  localStorage.removeItem(USER_KEY)
}

export function tokenExpired(t, skewSeconds = 0) {
  if (!t) return true
  try {
    const payload = JSON.parse(atob(t.split('.')[1].replace(/-/g, '+').replace(/_/g, '/')))
    if (!payload.exp) return true
    return (payload.exp - skewSeconds) * 1000 < Date.now()
  } catch {
    return true
  }
}

export async function fetchWsTicket(api) {
  const res = await api.post('/auth/ws-ticket')
  return res.data.ticket
}
