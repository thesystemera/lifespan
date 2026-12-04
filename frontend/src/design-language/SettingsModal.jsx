import { useState, useRef, useEffect, useId } from 'react'
import { ChevronUp, ChevronDown, RefreshCw } from 'lucide-react'
import { useAuth } from '../context/AuthContext'
import { useConfirm } from '../context/ConfirmContext'
import { useDeviceSelector } from '../hooks/useDeviceSelector'
import useAuthedBlobUrl from '../hooks/useAuthedBlobUrl'
import DeviceTester from '../components/DeviceTester'
import api, { getStripeKey, createStripeCheckout, createStripePortal, extractApiError } from '../services/api'
import { logger } from '../services/logger'
import { compactProfilePayload, getDetectedUserEnvironment } from '../utils/userEnvironment'
import { BaseModal } from './BaseModal'
import { createCSSInjector } from './theme'
import { DURATION, EASING, initMotion } from './motion'
import ErrorState from './ErrorState'

const CSS = `
.settings-section{padding:1.25rem 0;border-bottom:1px solid var(--border)}
.settings-section:first-child{padding-top:0}
.settings-section:last-child{border-bottom:none;padding-bottom:0}
.settings-section h4{font-size:0.8rem;text-transform:uppercase;letter-spacing:0.05em;color:var(--text-muted);margin-bottom:0.75rem;font-weight:600}
.settings-picture{width:96px;height:96px;border-radius:50%;overflow:hidden;cursor:pointer;position:relative;transition:transform var(--transition)}
.settings-picture:hover{transform:scale(1.04)}
.settings-picture:focus-visible{outline:2px solid var(--accent);outline-offset:3px}
.profile-img{width:100%;height:100%;object-fit:cover}
.profile-placeholder{width:100%;height:100%;background:linear-gradient(135deg,var(--accent-dim),rgba(167,139,250,0.2));display:flex;align-items:center;justify-content:center;font-size:2rem;font-weight:700;color:var(--accent)}
.profile-overlay{position:absolute;inset:0;background:rgba(0,0,0,0.5);display:flex;align-items:center;justify-content:center;font-size:0.75rem;font-weight:600;color:#fff;opacity:0;transition:opacity var(--transition)}
.settings-picture:hover .profile-overlay{opacity:1}
.settings-row{display:flex;gap:0.75rem}
.settings-row input{flex:1}
.settings-row .btn-small{flex-shrink:0}
.settings-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0.75rem}
.settings-grid .full{grid-column:1/-1}
.settings-field input{width:100%;padding:0.5rem 0.75rem;background:rgba(255,255,255,0.06);border:1px solid var(--border);border-radius:var(--radius-sm);color:var(--text);font-size:0.85rem}
.settings-field input:focus{outline:none;border-color:var(--accent)}
.field-action{display:flex;gap:0.5rem;align-items:center}
.field-action input{flex:1}
.readonly-input{opacity:0.6;cursor:not-allowed}
.storage-info{padding-top:0.25rem}
.storage-bar-bg{height:6px;border-radius:3px;background:var(--border);overflow:hidden;margin-bottom:0.5rem}
.storage-bar-fill{height:100%;border-radius:3px;background:var(--accent-dim);transition:width ${DURATION.glacial}ms ${EASING.easeOut};min-width:2px}
.storage-text{font-size:0.85rem;color:var(--text-muted)}
.plan-premium{padding:0.5rem 0}
.plan-premium-header{display:flex;align-items:center;gap:0.75rem;margin-bottom:0.5rem}
.plan-badge{font-size:0.7rem;font-weight:800;letter-spacing:0.06em;padding:0.2rem 0.65rem;border-radius:999px;background:linear-gradient(135deg,var(--accent),#a78bfa);color:#071012}
.plan-status{font-size:0.8rem;color:var(--success);font-weight:600}
.plan-detail{font-size:0.82rem;color:var(--text-secondary);margin-bottom:0.6rem}
.plan-tiers{display:grid;grid-template-columns:repeat(3,1fr);gap:0.65rem}
.plan-tier{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);padding:1rem 1.1rem}
.plan-tier strong{display:block;font-size:0.9rem;margin-bottom:0.35rem}
.plan-tier ul{list-style:none;font-size:0.78rem;color:var(--text-secondary);line-height:1.7;margin-bottom:0}
.plan-tier ul li::before{content:'✓ ';color:var(--success)}
.plan-price{display:block;font-size:1.4rem;font-weight:800;color:var(--text);letter-spacing:-0.02em;margin-bottom:0.5rem}
.plan-price span{font-size:0.75rem;font-weight:500;color:var(--text-muted)}
.plan-tier-current{border-color:var(--accent);background:rgba(94,234,212,0.04)}
.danger-zone{background:rgba(248,113,113,0.05);border:1px solid rgba(248,113,113,0.15);border-radius:var(--radius);padding:1.25rem!important;margin-top:0.5rem}
.danger-zone h4{color:var(--danger)!important}
.danger-zone p{font-size:0.85rem;color:var(--text-secondary);margin-bottom:0.75rem}
.btn-danger{background:var(--danger);color:#fff;font-weight:600}
.btn-danger:hover{background:#ef4444}
.settings-expand-btn{width:100%;display:flex;align-items:center;justify-content:space-between;padding:0.75rem 1rem;background:rgba(255,255,255,0.05);border:none;border-radius:0.5rem;color:var(--text-secondary);font-size:0.875rem;font-weight:600;cursor:pointer;transition:background var(--transition)}
.settings-expand-btn:hover{background:rgba(255,255,255,0.1)}
.settings-audio-body{margin-top:0.75rem;padding-left:0.25rem;display:flex;flex-direction:column;gap:1rem}
.settings-field label{display:block;font-size:0.75rem;text-transform:uppercase;letter-spacing:0.05em;color:var(--text-muted);margin-bottom:0.375rem}
.settings-field select{width:100%;padding:0.5rem 0.75rem;background:rgba(255,255,255,0.06);border:1px solid var(--border);border-radius:var(--radius-sm);color:var(--text);font-size:0.85rem}
.settings-field select:focus{outline:none;border-color:var(--accent)}
@media(max-width:768px){.plan-tiers{grid-template-columns:1fr;gap:0.5rem}.settings-row{flex-direction:column;gap:0.5rem}.settings-grid{grid-template-columns:1fr}.settings-picture{width:72px;height:72px}}
`

const inject = createCSSInjector(CSS)
const STORAGE_BAR_MB = 1024


function PlanSection({ tier, stripeLoading, stripeError, onUpgrade, onManageSubscription }) {
  if (tier === 'premium') {
    return (
      <section className="settings-section">
        <h4>Plan</h4>
        <div className="plan-premium">
          <div className="plan-premium-header">
            <span className="plan-badge">PREMIUM</span>
            <span className="plan-status">Active</span>
          </div>
          <p className="plan-detail">Unlimited chat messages, insights, reports, and document uploads.</p>
          <button
            className="btn-secondary btn-small"
            onClick={onManageSubscription}
            disabled={stripeLoading}
          >
            {stripeLoading ? 'Loading…' : 'Manage Subscription'}
          </button>
        </div>
      </section>
    )
  }

  return (
    <section className="settings-section">
      <h4>Plan</h4>
      <div className="plan-tiers">
        <div className={`plan-tier${!tier || tier === 'free' ? ' plan-tier-current' : ''}`}>
          <strong>Free</strong>
          <ul>
            <li>20 chat messages / day</li>
            <li>2 insights / day</li>
            <li>1 report / day</li>
            <li>5 document uploads / day</li>
          </ul>
        </div>
        <div className={`plan-tier${tier === 'basic' ? ' plan-tier-current' : ''}`}>
          <strong>Basic</strong>
          <span className="plan-price">$4.99<span>/mo</span></span>
          <ul>
            <li>100 chat messages / day</li>
            <li>10 insights / day</li>
            <li>5 reports / day</li>
            <li>20 document uploads / day</li>
          </ul>
        </div>
        <div className="plan-tier plan-tier-premium">
          <strong>Premium</strong>
          <span className="plan-price">$9.99<span>/mo</span></span>
          <ul>
            <li>Unlimited chat messages</li>
            <li>Unlimited insights</li>
            <li>Unlimited reports</li>
            <li>Unlimited document uploads</li>
          </ul>
        </div>
      </div>
      <button
        className="btn-primary btn-block"
        onClick={onUpgrade}
        disabled={stripeLoading}
        style={{ marginTop: '0.75rem' }}
      >
        {stripeLoading ? 'Loading…' : 'Upgrade to Premium — $9.99/mo'}
      </button>
      {stripeError && <ErrorState style={{ marginTop: '0.5rem' }}>{stripeError}</ErrorState>}
    </section>
  )
}

function AudioDeviceSection({ devices, selectedMicrophone, selectedSpeaker, selectMicrophone, selectSpeaker, requestPermissions }) {
  const [expanded, setExpanded] = useState(false)
  const fieldId = useId()

  return (
    <section className="settings-section">
      <button type="button" className="settings-expand-btn" onClick={() => setExpanded(!expanded)} aria-expanded={expanded} aria-controls={`${fieldId}-audio`}>
        <span>Audio & Devices</span>
        <span>{expanded ? <ChevronUp size={14} /> : <ChevronDown size={14} />}</span>
      </button>

      {expanded && (
        <div className="settings-audio-body" id={`${fieldId}-audio`}>
          <div className="settings-field">
            <label htmlFor={`${fieldId}-mic`}>Microphone</label>
            <select id={`${fieldId}-mic`} value={selectedMicrophone} onChange={(e) => selectMicrophone(e.target.value)}>
              <option value="">Default Microphone</option>
              {devices.microphones.map(mic => (
                <option key={mic.id} value={mic.id}>{mic.label}</option>
              ))}
            </select>
            {devices.microphones.length === 0 && (
              <button type="button" onClick={requestPermissions} className="btn-ghost btn-tiny">
                Grant microphone access
              </button>
            )}
            <DeviceTester deviceId={selectedMicrophone} type="mic" />
          </div>

          <div className="settings-field">
            <label htmlFor={`${fieldId}-speaker`}>Speakers</label>
            <select
              id={`${fieldId}-speaker`}
              value={selectedSpeaker}
              onChange={async (e) => {
                try { await selectSpeaker(e.target.value) } catch { /* setSinkId not supported */ }
              }}
            >
              <option value="">Default Speakers</option>
              {devices.speakers.map(speaker => (
                <option key={speaker.id} value={speaker.id}>{speaker.label}</option>
              ))}
            </select>
            <DeviceTester deviceId={selectedSpeaker} type="speaker" />
          </div>
        </div>
      )}
    </section>
  )
}

export default function SettingsModal({ onClose }) {
  inject()
  initMotion()
  const { user, logout, updateUser } = useAuth()
  const avatarUrl = useAuthedBlobUrl(user?.profile_picture_url)
  const confirm = useConfirm()
  const fileInput = useRef(null)
  const fieldId = useId()
  const [name, setName] = useState(user?.full_name || '')
  const [timezone, setTimezone] = useState(user?.timezone || '')
  const [locale, setLocale] = useState(user?.locale || '')
  const [countryCode, setCountryCode] = useState(user?.country_code || '')
  const [region, setRegion] = useState(user?.region || '')
  const [city, setCity] = useState(user?.city || '')
  const [locationLabel, setLocationLabel] = useState(user?.location_label || '')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [done, setDone] = useState('')
  const [storage, setStorage] = useState(null)
  const [storageError, setStorageError] = useState(false)
  const [stripeLoading, setStripeLoading] = useState(false)
  const [stripeError, setStripeError] = useState('')

  const {
    devices, selectedMicrophone, selectedSpeaker,
    selectMicrophone, selectSpeaker, requestPermissions,
  } = useDeviceSelector()

  useEffect(() => {
    api.get('/auth/me/storage').then((r) => { setStorage(r.data); setStorageError(false) }).catch(() => setStorageError(true))
  }, [])

  const handleUseBrowserEnvironment = () => {
    const detected = getDetectedUserEnvironment()
    setTimezone(detected.timezone || '')
    setLocale(detected.locale || '')
    setCountryCode(detected.country_code || '')
  }

  const handleSaveProfile = async () => {
    setSaving(true)
    setError('')
    setDone('')
    try {
      const res = await api.put('/auth/me', compactProfilePayload({
        full_name: name,
        timezone,
        locale,
        country_code: countryCode,
        region,
        city,
        location_label: locationLabel,
      }))
      updateUser?.(res.data)
      setDone('Profile updated')
    } catch (err) {
      setError(extractApiError(err, 'Failed to update'))
    } finally {
      setSaving(false)
    }
  }

  const handlePictureUpload = async (e) => {
    const file = e.target.files?.[0]
    if (!file) return
    setError('')
    setDone('')
    setSaving(true)
    try {
      const form = new FormData()
      form.append('file', file)
      const res = await api.post('/auth/me/picture', form, {
        headers: { 'Content-Type': 'multipart/form-data' },
      })
      updateUser?.(res.data)
      setDone('Picture updated')
    } catch (err) {
      setError(extractApiError(err, 'Failed to upload picture'))
    } finally {
      setSaving(false)
    }
  }

  const handleDeleteAccount = async () => {
    const ok = await confirm({
      title: 'Delete account?',
      message: 'This permanently deletes all your data — metrics, documents, chat history, everything. This cannot be undone.',
    })
    if (!ok) return
    try {
      await api.delete('/auth/me')
      logger.info('Account deleted')
      logout()
    } catch (err) {
      logger.error('Account deletion failed', err)
      setError(extractApiError(err, 'Failed to delete account'))
    }
  }

  const handleUpgrade = async () => {
    setStripeLoading(true)
    setStripeError('')
    try {
      const [sessionId, publishableKey] = await Promise.all([
        createStripeCheckout(),
        getStripeKey(),
      ])
      if (window.Stripe) {
        const stripe = window.Stripe(publishableKey)
        await stripe.redirectToCheckout({ sessionId })
      } else {
        setStripeError('Stripe not loaded — try refreshing the page')
      }
    } catch (err) {
      logger.error('Stripe checkout failed', err)
      setStripeError(err.response?.data?.error || err.friendlyMessage || 'Checkout failed')
    } finally {
      setStripeLoading(false)
    }
  }

  const handleManageSubscription = async () => {
    setStripeLoading(true)
    setStripeError('')
    try {
      const url = await createStripePortal()
      window.location.href = url
    } catch (err) {
      logger.error('Stripe portal failed', err)
      setStripeError(err.response?.data?.error || 'Failed to open customer portal')
      setStripeLoading(false)
    }
  }

  return (
    <BaseModal title="Settings" onClose={onClose} maxWidth="520px">
          <section className="settings-section">
            <h4>Profile Picture</h4>
            <div
              className="settings-picture"
              role="button"
              tabIndex={0}
              aria-label="Change profile picture"
              onClick={() => fileInput.current?.click()}
              onKeyDown={(e) => {
                if (e.target !== e.currentTarget) return
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault()
                  fileInput.current?.click()
                }
              }}
            >
              {avatarUrl ? (
                <img src={avatarUrl} alt="Profile" className="profile-img" />
              ) : (
                <div className="profile-placeholder">
                  {user?.full_name?.charAt(0)?.toUpperCase() || user?.email?.charAt(0)?.toUpperCase() || '?'}
                </div>
              )}
              <div className="profile-overlay">Change</div>
              <input ref={fileInput} type="file" accept="image/png,image/jpeg,image/webp"
                style={{ display: 'none' }} onChange={handlePictureUpload} />
            </div>
          </section>

          <section className="settings-section">
            <h4>Profile</h4>
            <div className="settings-grid">
              <div className="settings-field full">
                <label htmlFor={`${fieldId}-name`}>Display Name</label>
                <input id={`${fieldId}-name`} type="text" value={name} onChange={(e) => setName(e.target.value)} placeholder="Your name" />
              </div>
              <div className="settings-field full">
                <label htmlFor={`${fieldId}-timezone`}>Timezone</label>
                <div className="field-action">
                  <input id={`${fieldId}-timezone`} type="text" value={timezone} onChange={(e) => setTimezone(e.target.value)} placeholder="Pacific/Auckland" />
                  <button className="btn-secondary btn-small" type="button" onClick={handleUseBrowserEnvironment} title="Use browser timezone and locale" aria-label="Use browser timezone and locale">
                    <RefreshCw size={14} />
                  </button>
                </div>
              </div>
              <div className="settings-field">
                <label htmlFor={`${fieldId}-locale`}>Locale</label>
                <input id={`${fieldId}-locale`} type="text" value={locale} onChange={(e) => setLocale(e.target.value)} placeholder="en-NZ" />
              </div>
              <div className="settings-field">
                <label htmlFor={`${fieldId}-country`}>Country</label>
                <input id={`${fieldId}-country`} type="text" value={countryCode} onChange={(e) => setCountryCode(e.target.value.toUpperCase())} placeholder="NZ" maxLength={2} />
              </div>
              <div className="settings-field">
                <label htmlFor={`${fieldId}-city`}>City</label>
                <input id={`${fieldId}-city`} type="text" value={city} onChange={(e) => setCity(e.target.value)} placeholder="Auckland" />
              </div>
              <div className="settings-field">
                <label htmlFor={`${fieldId}-region`}>Region</label>
                <input id={`${fieldId}-region`} type="text" value={region} onChange={(e) => setRegion(e.target.value)} placeholder="Auckland" />
              </div>
              <div className="settings-field full">
                <label htmlFor={`${fieldId}-location`}>Location Label</label>
                <input id={`${fieldId}-location`} type="text" value={locationLabel} onChange={(e) => setLocationLabel(e.target.value)} placeholder="Auckland, New Zealand" />
              </div>
              <button type="button" className="btn-secondary btn-small" onClick={handleSaveProfile} disabled={saving}>
                {saving ? '…' : 'Save Profile'}
              </button>
            </div>
          </section>

          <section className="settings-section">
            <h4>Email</h4>
            <input type="email" value={user?.email || ''} disabled className="readonly-input" aria-label="Email" />
          </section>

          <section className="settings-section">
            <h4>Storage</h4>
            {storage ? (
              <div className="storage-info">
                <div
                  className="storage-bar-bg"
                  role="progressbar"
                  aria-label="Storage used"
                  aria-valuemin={0}
                  aria-valuemax={STORAGE_BAR_MB}
                  aria-valuenow={Math.min(storage.used_mb, STORAGE_BAR_MB)}
                >
                  <div className="storage-bar-fill"
                    style={{ width: `${Math.min((storage.used_mb / STORAGE_BAR_MB) * 100, 100)}%` }} />
                </div>
                <p className="storage-text">
                  {storage.used_mb < 1
                    ? `${storage.used_bytes} bytes used`
                    : storage.used_mb < STORAGE_BAR_MB
                      ? `${storage.used_mb} MB used`
                      : `${(storage.used_mb / STORAGE_BAR_MB).toFixed(1)} GB used`
                  }
                  {storage.file_count > 0 && ` · ${storage.file_count} file${storage.file_count !== 1 ? 's' : ''}`}
                </p>
              </div>
            ) : storageError ? (
              <p className="muted">Could not load storage info. <button className="btn-ghost btn-small" onClick={() => { setStorageError(false); api.get('/auth/me/storage').then((r) => setStorage(r.data)).catch(() => setStorageError(true)) }}>Retry</button></p>
            ) : (
              <p className="muted">Loading storage info...</p>
            )}
          </section>

          <PlanSection
            tier={user?.tier}
            stripeLoading={stripeLoading}
            stripeError={stripeError}
            onUpgrade={handleUpgrade}
            onManageSubscription={handleManageSubscription}
          />

          <AudioDeviceSection
            devices={devices}
            selectedMicrophone={selectedMicrophone}
            selectedSpeaker={selectedSpeaker}
            selectMicrophone={selectMicrophone}
            selectSpeaker={selectSpeaker}
            requestPermissions={requestPermissions}
          />

          {done && <div className="alert alert-success-msg">{done}</div>}
          {error && <ErrorState>{error}</ErrorState>}

          <section className="settings-section danger-zone">
            <h4>Danger Zone</h4>
            <p>Permanently delete your account and all associated data.</p>
            <button className="btn-danger" onClick={handleDeleteAccount}>Delete Account</button>
          </section>
    </BaseModal>
  )
}
