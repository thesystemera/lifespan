import { useState, useMemo, useEffect } from 'react'
import { useNavigate } from 'react-router-dom'
import { useAuth } from '../context/AuthContext'
import api, { extractApiError } from '../services/api'

export default function Login() {
  const [isRegister, setIsRegister] = useState(false)
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [fullName, setFullName] = useState('')
  const [inviteCode, setInviteCode] = useState('')
  const [signupOptions, setSignupOptions] = useState(null)
  const [serverError, setServerError] = useState('')
  const [loading, setLoading] = useState(false)
  const [touched, setTouched] = useState({})
  const { login, register } = useAuth()
  const navigate = useNavigate()

  useEffect(() => {
    if (!isRegister || signupOptions) return undefined
    let cancelled = false
    api.get('/auth/signup-options')
      .then((res) => { if (!cancelled) setSignupOptions(res.data) })
      .catch(() => { if (!cancelled) setSignupOptions({ registration_enabled: true, invite_required: false, unknown: true }) })
    return () => { cancelled = true }
  }, [isRegister, signupOptions])

  const inviteField = signupOptions?.invite_required ? 'required' : signupOptions?.unknown ? 'optional' : null
  const registrationClosed = isRegister && signupOptions?.registration_enabled === false

  const emailOk = useMemo(() => {
    if (!email) return null
    return email.includes('@') && email.includes('.')
  }, [email])

  const emailHint = useMemo(() => {
    if (!email || !touched.email) return null
    return emailOk ? 'Looks good' : email.length > 0 && !email.includes('@') ? 'Missing @' : 'Enter a valid email'
  }, [email, emailOk, touched.email])

  const passwordStrength = useMemo(() => {
    if (!password) return null
    let score = 0
    if (password.length >= 6) score++
    if (password.length >= 10) score++
    if (/[A-Z]/.test(password)) score++
    if (/[0-9]/.test(password)) score++
    if (/[^A-Za-z0-9]/.test(password)) score++
    if (score <= 1) return { label: 'Weak', cls: 'weak', pct: 20 }
    if (score <= 2) return { label: 'Okay', cls: 'okay', pct: 40 }
    if (score <= 3) return { label: 'Good', cls: 'good', pct: 70 }
    return { label: 'Strong', cls: 'strong', pct: 100 }
  }, [password])

  const passwordHint = useMemo(() => {
    if (!touched.password) return null
    if (password.length < 6) return `At least 6 characters (${password.length}/6)`
    if (passwordStrength) return `Strength: ${passwordStrength.label}`
    return null
  }, [password, passwordStrength, touched.password])

  const passwordsMatch = useMemo(() => {
    if (!confirmPassword) return null
    return password === confirmPassword
  }, [password, confirmPassword])

  async function handleSubmit(e) {
    e.preventDefault()
    setServerError('')

    if (!emailOk) {
      setServerError('Please enter a valid email')
      return
    }
    if (password.length < 6) {
      setServerError('Password must be at least 6 characters')
      return
    }
    if (isRegister && !passwordsMatch) {
      setServerError('Passwords do not match')
      return
    }
    if (isRegister && inviteField === 'required' && !inviteCode.trim()) {
      setServerError('An invite code is required to sign up')
      return
    }

    setLoading(true)
    try {
      if (isRegister) {
        await register(email, password, fullName, inviteCode.trim())
      } else {
        await login(email, password)
      }
      navigate('/')
    } catch (err) {
      setServerError(extractApiError(err, 'Something went wrong'))
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="login-page">
      <div className="login-card">
        <h1>Lifespan<span className="brand-tag">live</span></h1>
        <p className="subtitle">Your health, visualised and understood.</p>

        <form onSubmit={handleSubmit}>
          {isRegister && (
            <div className="field">
              <label>Full name</label>
              <input
                type="text"
                placeholder="Jane Smith"
                value={fullName}
                onChange={(e) => setFullName(e.target.value)}
              />
            </div>
          )}

          <div className="field">
            <label>Email</label>
            <input
              type="email"
              placeholder="you@example.com"
              value={email}
              onChange={(e) => {
                setEmail(e.target.value)
                setTouched((t) => ({ ...t, email: true }))
              }}
              onBlur={() => setTouched((t) => ({ ...t, email: true }))}
              className={touched.email ? (emailOk ? 'valid' : email ? 'invalid' : '') : ''}
              required
            />
            {emailHint && (
              <span className={`field-hint ${touched.email && emailOk ? 'ok' : email ? 'warn' : ''}`}>
                {emailHint}
              </span>
            )}
          </div>

          <div className="field">
            <label>Password</label>
            <input
              type="password"
              placeholder={isRegister ? 'Choose a password' : 'Your password'}
              value={password}
              onChange={(e) => {
                setPassword(e.target.value)
                setTouched((t) => ({ ...t, password: true }))
              }}
              onBlur={() => setTouched((t) => ({ ...t, password: true }))}
              className={touched.password ? (password.length >= 6 ? 'valid' : 'invalid') : ''}
              required
            />
            {isRegister && passwordStrength && touched.password && (
              <div className="strength-bar">
                <div className={`strength-fill ${passwordStrength.cls}`} style={{ width: `${passwordStrength.pct}%` }} />
              </div>
            )}
            {passwordHint && (
              <span className={`field-hint ${password.length >= 6 ? 'ok' : 'warn'}`}>
                {passwordHint}
              </span>
            )}
          </div>

          {isRegister && (
            <div className="field">
              <label>Confirm password</label>
              <input
                type="password"
                placeholder="Re-enter your password"
                value={confirmPassword}
                onChange={(e) => {
                  setConfirmPassword(e.target.value)
                  setTouched((t) => ({ ...t, confirm: true }))
                }}
                className={
                  touched.confirm
                    ? passwordsMatch ? 'valid' : confirmPassword ? 'invalid' : ''
                    : ''
                }
                required
              />
              {touched.confirm && confirmPassword && (
                <span className={`field-hint ${passwordsMatch ? 'ok' : 'warn'}`}>
                  {passwordsMatch ? 'Passwords match' : 'Passwords do not match'}
                </span>
              )}
            </div>
          )}

          {isRegister && inviteField && (
            <div className="field">
              <label>Invite code{inviteField === 'optional' ? ' (if you have one)' : ''}</label>
              <input
                type="text"
                placeholder="Your invite code"
                value={inviteCode}
                onChange={(e) => setInviteCode(e.target.value)}
                autoComplete="off"
                required={inviteField === 'required'}
              />
            </div>
          )}

          {registrationClosed && <p className="login-error">Registration is currently closed.</p>}
          {serverError && <p className="login-error">{serverError}</p>}

          <button type="submit" disabled={loading || registrationClosed}>
            {loading ? 'Please wait...' : isRegister ? 'Create account' : 'Sign in'}
          </button>
        </form>

        <p className="toggle">
          {isRegister ? 'Already have an account?' : "Don't have an account?"}{' '}
          <button
            type="button"
            className="link"
            onClick={() => {
              setIsRegister(!isRegister)
              setServerError('')
              setConfirmPassword('')
              setTouched({})
            }}
          >
            {isRegister ? 'Sign in' : 'Create one'}
          </button>
        </p>
      </div>
    </div>
  )
}
