import { createContext, useContext, useState, useCallback, useEffect, useMemo, useRef } from 'react'
import api, { revokeSession } from '../services/api'
import { logger } from '../services/logger'
import { registerLogoutHandler, storeTokens, clearStoredSession, TOKEN_KEY, USER_KEY } from '../services/authBus'
import { getDetectedUserEnvironment } from '../utils/userEnvironment'

const AuthContext = createContext(null)

export function AuthProvider({ children }) {
  const envSyncRef = useRef('')
  const userIdRef = useRef(null)
  const [token, setToken] = useState(() => localStorage.getItem(TOKEN_KEY))
  const [user, setUser] = useState(() => {
    try {
      return JSON.parse(localStorage.getItem(USER_KEY))
    } catch {
      logger.warn('Failed to parse stored user JSON — clearing')
      return null
    }
  })

  const syncDetectedEnvironment = useCallback(async (currentUser) => {
    if (!currentUser) return currentUser
    const detected = getDetectedUserEnvironment()
    const payload = {}
    for (const key of ['timezone', 'locale', 'country_code']) {
      if (detected[key] && detected[key] !== currentUser[key]) {
        payload[key] = detected[key]
      }
    }
    if (Object.keys(payload).length === 0) return currentUser

    const signature = `${currentUser.id}:${JSON.stringify(payload)}`
    if (envSyncRef.current === signature) return currentUser
    envSyncRef.current = signature

    try {
      const res = await api.put('/auth/me', payload)
      localStorage.setItem(USER_KEY, JSON.stringify(res.data))
      setUser(res.data)
      return res.data
    } catch (err) {
      logger.warn('User environment sync failed', err)
      return currentUser
    }
  }, [])

  const login = useCallback(async (email, password) => {
    const formData = new URLSearchParams()
    formData.append('username', email)
    formData.append('password', password)

    const res = await api.post('/auth/login', formData, {
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    })

    storeTokens(res.data)
    let me
    try {
      me = await api.get('/auth/me')
    } catch (err) {
      clearStoredSession()
      setToken(null)
      throw err
    }
    localStorage.setItem(USER_KEY, JSON.stringify(me.data))
    setToken(res.data.access_token)
    setUser(me.data)
    const synced = await syncDetectedEnvironment(me.data)
    logger.info('Login successful')
    return synced
  }, [syncDetectedEnvironment])

  const register = useCallback(async (email, password, fullName, inviteCode = '') => {
    await api.post('/auth/register', {
      email,
      password,
      full_name: fullName,
      invite_code: inviteCode,
      ...getDetectedUserEnvironment(),
    })
    return login(email, password)
  }, [login])

  const updateUser = useCallback((updated) => {
    localStorage.setItem(USER_KEY, JSON.stringify(updated))
    setUser(updated)
  }, [])

  const logout = useCallback(({ redirect = false, revoke = true } = {}) => {
    logger.info('Logout')
    if (revoke) revokeSession()
    clearStoredSession()
    setToken(null)
    setUser(null)
    window.dispatchEvent(new CustomEvent('auth:logout'))
    if (redirect && window.location.pathname !== '/login') window.location.href = '/login'
  }, [])

  const logoutEverywhere = useCallback(async () => {
    await api.post('/auth/logout-all')
    logout({ redirect: true, revoke: false })
  }, [logout])

  useEffect(() => {
    const unsub = registerLogoutHandler(logout)
    return unsub
  }, [logout])

  useEffect(() => {
    const onToken = (e) => setToken(e.detail || localStorage.getItem(TOKEN_KEY))
    const onStorage = (e) => {
      if (e.key === null || e.key === TOKEN_KEY) {
        const next = localStorage.getItem(TOKEN_KEY)
        if (next) setToken(next)
        else logout({ revoke: false })
        return
      }
      if (e.key !== USER_KEY || !e.newValue) return
      try {
        const next = JSON.parse(e.newValue)
        if (userIdRef.current && next?.id !== userIdRef.current) window.location.reload()
        else setUser(next)
      } catch {
        logger.warn('Ignoring unparsable user update from another tab')
      }
    }
    window.addEventListener('auth:token', onToken)
    window.addEventListener('storage', onStorage)
    return () => {
      window.removeEventListener('auth:token', onToken)
      window.removeEventListener('storage', onStorage)
    }
  }, [logout])

  useEffect(() => {
    userIdRef.current = user?.id || null
  }, [user])

  useEffect(() => {
    if (!token || !user) return
    syncDetectedEnvironment(user)
  }, [token, user, syncDetectedEnvironment])

  const value = useMemo(
    () => ({ token, user, login, logout, logoutEverywhere, register, updateUser }),
    [token, user, login, logout, logoutEverywhere, register, updateUser],
  )

  return (
    <AuthContext.Provider value={value}>
      {children}
    </AuthContext.Provider>
  )
}

export function useAuth() {
  return useContext(AuthContext)
}
