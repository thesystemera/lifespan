let _handlers = []

export function registerLogoutHandler(fn) {
  _handlers.push(fn)
  return () => {
    _handlers = _handlers.filter((h) => h !== fn)
  }
}

export function performLogout({ redirect = true } = {}) {
  _handlers.forEach((fn) => fn({ redirect }))
}

export function tokenExpired(t) {
  if (!t) return true
  try {
    const payload = JSON.parse(atob(t.split('.')[1]))
    if (!payload.exp) return true
    return payload.exp * 1000 < Date.now()
  } catch {
    return true
  }
}

export async function fetchWsTicket(api) {
  const res = await api.post('/auth/ws-ticket')
  return res.data.ticket
}
