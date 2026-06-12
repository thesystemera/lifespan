import { createContext, useContext, useState, useCallback, useEffect, useRef } from 'react'
import api from '../services/api'
import { logger } from '../services/logger'
import { registerLogoutHandler } from '../services/authBus'
import { getDetectedUserEnvironment } from '../utils/userEnvironment'

const AuthContext = createContext(null)

export function AuthProvider({ children }) {
  const envSyncRef = useRef('')
  const [token, setToken] = useState(() => localStorage.getItem('token'))
  const [user, setUser] = useState(() => {
    try {
      return JSON.parse(localStorage.getItem('user'))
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
      localStorage.setItem('user', JSON.stringify(res.data))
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

    const { access_token } = res.data
    localStorage.setItem('token', access_token)
    setToken(access_token)

    const me = await api.get('/auth/me', {
      headers: { Authorization: `Bearer ${access_token}` },
    })
    localStorage.setItem('user', JSON.stringify(me.data))
    setUser(me.data)
    const synced = await syncDetectedEnvironment(me.data)
    logger.info('Login successful')
    return synced
  }, [syncDetectedEnvironment])

  const register = useCallback(async (email, password, fullName) => {
    await api.post('/auth/register', {
      email,
      password,
      full_name: fullName,
      ...getDetectedUserEnvironment(),
    })
    return login(email, password)
  }, [login])

  const updateUser = useCallback((updated) => {
    localStorage.setItem('user', JSON.stringify(updated))
    setUser(updated)
  }, [])

  const logout = useCallback(({ redirect = false } = {}) => {
    logger.info('Logout')
    localStorage.removeItem('token')
    localStorage.removeItem('user')
    setToken(null)
    setUser(null)
    window.dispatchEvent(new CustomEvent('auth:logout'))
    if (redirect) window.location.href = '/login'
  }, [])

  useEffect(() => {
    const unsub = registerLogoutHandler(logout)
    return unsub
  }, [logout])

  useEffect(() => {
    if (!token || !user) return
    syncDetectedEnvironment(user)
  }, [token, user, syncDetectedEnvironment])

  return (
    <AuthContext.Provider value={{ token, user, login, logout, register, updateUser }}>
      {children}
    </AuthContext.Provider>
  )
}

export function useAuth() {
  return useContext(AuthContext)
}
