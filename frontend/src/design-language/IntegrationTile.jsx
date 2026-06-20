import { useState } from 'react'
import { Settings, Plus, RefreshCw, Archive, SearchCheck, MessageSquarePlus, CalendarDays } from 'lucide-react'
import { Tile } from './Tile'
import Tooltip from './Tooltip'
import { getCategory, createCSSInjector } from './theme'
import SignalBadge from './SignalBadge'
import RotatingWords from './RotatingWords'

const PITCHES = {
  gmail: {
    tagline: 'Mine your inbox for health history',
    words: ['lab results', 'prescriptions', 'doctor letters'],
  },
  drive: {
    tagline: 'Decode the medical PDFs you already have',
    words: ['lab reports', 'imaging', 'discharge summaries'],
  },
  calendar: {
    tagline: 'Appointments on your health timeline',
    words: ['appointment timeline', 'health-event detection', 'stress context'],
  },
  fitbit: {
    tagline: 'Your wrist, charted nightly',
    words: ['sleep charts', 'heart rate trends', 'activity history'],
  },
  oura: {
    tagline: 'The ring that watches your recovery',
    words: ['sleep staging', 'HRV trends', 'readiness'],
  },
  withings: {
    tagline: 'Step on the scale, watch the trend',
    words: ['body composition', 'blood pressure', 'sleep tracking'],
  },
}

const BACKDROPS = {
  gmail:    { size: 132, rotate: -14, right: '-12px', bottom: '-18px' },
  drive:    { size: 150, rotate: 18,  left: '-34px',  bottom: '-26px' },
  calendar: { size: 118, rotate: 7,   right: '-14px', top: '-26px' },
  fitbit:   { size: 142, rotate: -24, left: '-26px',  top: '-32px' },
  oura:     { size: 136, rotate: 28,  right: '-30px', bottom: '-18px' },
  withings: { size: 126, rotate: -9,  left: '-20px',  bottom: '-36px' },
}

function IntegrationBackdrop({ provider, icon: Icon }) {
  const layout = BACKDROPS[provider]
  if (!layout) return null
  const { size, rotate, ...position } = layout
  return (
    <div className="int-backdrop" style={{ ...position, '--bd-rotate': `${rotate}deg` }} aria-hidden="true">
      <Icon size={size} className="int-backdrop-back" />
      <Icon size={size} className="int-backdrop-front" />
    </div>
  )
}

const maskEmail = (email) => {
  if (!email) return null
  const [name, domain] = email.split('@')
  if (!domain) return email
  if (name.length <= 5) return name.slice(0, 1) + '•••@' + domain
  return name.slice(0, 3) + '•••' + name.slice(-2) + '@' + domain
}

const CSS = `
.integration-tile { cursor: pointer; transition: padding var(--transition); }
.integration-tile:not(.expanded) { padding: 0.9rem 1rem; }
.integration-tile.expanded { padding: 1rem 1.25rem; cursor: default; }
.integration-tile.expanded:hover { transform: none; }

.int-preview { display: flex; flex-direction: column; align-items: center; gap: 0.55rem; text-align: center; }
.int-preview-icon { width: 48px; height: 48px; border-radius: 50%; display: flex; align-items: center; justify-content: center; color: #fff; box-shadow: 0 0 18px color-mix(in srgb, var(--tile-color, #5eead4) 30%, transparent); }
.int-preview-name { font-size: 0.92rem; font-weight: 600; color: var(--text); display: inline-flex; align-items: center; gap: 0.35rem; }
.int-preview-status { font-size: 0.72rem; color: var(--text-muted); }
.int-preview-status.connected { color: var(--success); font-weight: 600; }
.int-preview-stats { display: flex; gap: 0.85rem; font-size: 0.75rem; color: var(--text-secondary); }
.int-preview-stats span { display: inline-flex; align-items: center; gap: 0.3rem; }
.int-pitch-tagline { font-size: 0.78rem; color: var(--text-secondary); line-height: 1.4; max-width: 230px; min-height: 2.8em; display: flex; align-items: center; justify-content: center; }
.int-pitch-words { display: flex; flex-direction: column; align-items: center; gap: 0.12rem; font-size: 0.84rem; font-weight: 650; color: var(--tile-color, var(--accent)); }
.int-pitch-words-label { font-size: 0.62rem; text-transform: uppercase; letter-spacing: 0.08em; color: var(--text-muted); font-weight: 600; }
.int-backdrop { position: absolute; z-index: 0; pointer-events: none; transform: rotate(var(--bd-rotate, 0deg)) scale(1); transition: transform 0.5s cubic-bezier(0.2, 0.8, 0.2, 1); }
.integration-tile .int-preview, .integration-tile .int-tile-top, .integration-tile .int-tile-expand { position: relative; z-index: 1; }
.int-backdrop::before { content: ''; position: absolute; inset: -35%; background: radial-gradient(circle at center, color-mix(in srgb, var(--tile-color, #5eead4) 20%, transparent) 0%, transparent 65%); opacity: 0.6; transition: opacity 0.5s ease; }
.int-backdrop svg { display: block; }
.int-backdrop-back { color: var(--tile-color, #5eead4); opacity: 0.12; transition: opacity var(--transition), transform 0.5s cubic-bezier(0.2, 0.8, 0.2, 1); }
.int-backdrop-front { color: #fff; opacity: 0.05; position: absolute; top: -7px; left: -7px; transition: opacity var(--transition), top 0.5s cubic-bezier(0.2, 0.8, 0.2, 1), left 0.5s cubic-bezier(0.2, 0.8, 0.2, 1); }
.integration-tile:hover .int-backdrop { transform: rotate(var(--bd-rotate, 0deg)) scale(1.12); }
.integration-tile:hover .int-backdrop::before { opacity: 1; }
.integration-tile:hover .int-backdrop-back { opacity: 0.24; transform: rotate(-3deg); }
.integration-tile:hover .int-backdrop-front { opacity: 0.09; top: -16px; left: -16px; }
@media (prefers-reduced-motion: reduce) { .int-backdrop, .int-backdrop-back, .int-backdrop-front, .int-backdrop::before { transition: none; } .integration-tile:hover .int-backdrop { transform: rotate(var(--bd-rotate, 0deg)) scale(1); } }
.int-connect { background: color-mix(in srgb, var(--tile-color, var(--accent)) 20%, transparent); border: 1px solid color-mix(in srgb, var(--tile-color, var(--accent)) 55%, transparent); color: var(--tile-color, var(--accent)); font-weight: 650; transition: transform 0.15s ease, box-shadow var(--transition), background var(--transition); }
.int-connect:hover { transform: translateY(-1px); background: color-mix(in srgb, var(--tile-color, var(--accent)) 30%, transparent); box-shadow: 0 4px 18px color-mix(in srgb, var(--tile-color, var(--accent)) 32%, transparent); }
.int-connect:disabled { opacity: 0.5; transform: none; box-shadow: none; }
@media (prefers-reduced-motion: reduce) { .int-connect:hover { transform: none; } }
.int-preview-connect { margin-top: 0.15rem; }

.int-tile-top { display: flex; align-items: flex-start; gap: 1rem; }
.int-tile-icon { width: 42px; height: 42px; border-radius: 50%; display: flex; align-items: center; justify-content: center; flex-shrink: 0; color: #fff; }
.int-tile-center { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 0.15rem; }
.int-tile-name { font-size: 0.95rem; font-weight: 600; color: var(--text); display: flex; align-items: center; gap: 0.4rem; }
.int-tile-sub { font-size: 0.78rem; color: var(--text-muted); }
.int-tile-emails { font-size: 0.82rem; font-weight: 600; color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.int-tile-emails.disconnected { color: var(--text-muted); font-weight: 400; }
.int-tile-stats { display: flex; flex-wrap: wrap; gap: 0.5rem 1rem; margin-top: 0.1rem; font-size: 0.75rem; color: var(--text-secondary); }
.int-tile-stats span { display: inline-flex; align-items: center; gap: 0.25rem; }
.int-tile-actions { display: flex; gap: 0.4rem; flex-shrink: 0; align-items: center; }
.int-count-badge { display: inline-flex; align-items: center; justify-content: center; min-width: 20px; height: 20px; padding: 0 5px; border-radius: 10px; font-size: 0.7rem; font-weight: 700; background: var(--accent); color: #fff; }
.int-tile-expand { width: 100%; margin-top: 0.85rem; border-top: 1px solid var(--border); padding-top: 0.85rem; }
.int-account-row { display: flex; align-items: center; gap: 0.65rem; padding: 0.35rem 0; }
.int-account-row:not(:last-child) { border-bottom: 1px solid rgba(255,255,255,0.04); }
.int-account-email { flex: 1; font-size: 0.82rem; font-weight: 500; color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.int-account-date { font-size: 0.72rem; color: var(--text-muted); white-space: nowrap; }
.int-query-row { display: flex; align-items: center; gap: 0.4rem; margin-top: 0.5rem; flex-wrap: wrap; }
.int-query-icon { color: var(--text-muted); flex-shrink: 0; }
.int-query-chip { font-size: 0.7rem; padding: 0.2rem 0.5rem; background: rgba(255,255,255,0.03); border: 1px solid var(--border); border-radius: 3px; color: var(--text-secondary); max-width: 260px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.int-query-more { font-size: 0.7rem; color: var(--text-muted); }
.int-emails-list { margin-top: 0.5rem; display: flex; flex-direction: column; gap: 0.3rem; }
.int-email-row { display: flex; align-items: center; gap: 0.5rem; font-size: 0.78rem; padding: 0.25rem 0; }
.int-email-row:not(:last-child) { border-bottom: 1px solid rgba(255,255,255,0.03); }
.int-email-subject { flex: 1; color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.int-email-sender { color: var(--text-muted); font-size: 0.72rem; max-width: 160px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.int-email-date { color: var(--text-muted); font-size: 0.7rem; white-space: nowrap; }
.int-email-row .signal-badge{flex-shrink:0}

.modal-tabs { display: flex; gap: 0; margin-bottom: 1.25rem; border-bottom: 1px solid var(--border); }
.modal-tab { padding: 0.5rem 1rem; font-size: 0.82rem; font-weight: 500; color: var(--text-muted); background: none; border: none; border-bottom: 2px solid transparent; cursor: pointer; display: inline-flex; align-items: center; gap: 0.35rem; transition: color var(--transition), border-color var(--transition); }
.modal-tab:hover { color: var(--text); }
.modal-tab.active { color: var(--accent); border-bottom-color: var(--accent); }
.profile-form { display: flex; flex-direction: column; gap: 0.75rem; margin: 1.25rem 0; padding: 1rem; background: rgba(30,40,65,0.3); backdrop-filter: blur(8px); border-radius: var(--radius); }
.form-row { display: flex; gap: 0.75rem; flex-wrap: wrap; }
.form-row input, .form-row select { flex: 1; min-width: 200px; background: var(--bg); border: 1px solid var(--border); border-radius: var(--radius-sm); padding: 0.5rem 0.75rem; color: var(--text); font-size: 0.9rem; }
.form-row input:focus, .form-row select:focus { outline: none; border-color: var(--accent); }
.profile-list { list-style: none; display: flex; flex-direction: column; gap: 0.5rem; margin-top: 1rem; }
.profile-item { display: flex; justify-content: space-between; align-items: center; background: rgba(30,40,65,0.4); backdrop-filter: blur(6px); border-radius: var(--radius-sm); padding: 0.75rem 1rem; }
.profile-item.deleting { opacity: .52; filter: saturate(.65); pointer-events: none; }
.query-tag { font-size: 0.8rem; background: var(--bg); color: var(--accent); padding: 0.15rem 0.5rem; border-radius: var(--radius-sm); margin-left: 0.5rem; }
.email-list { list-style: none; display: flex; flex-direction: column; gap: 0.5rem; margin-top: 1rem; }
.email-item { background: rgba(30,40,65,0.4); backdrop-filter: blur(6px); border-radius: var(--radius-sm); padding: 0.75rem 1rem; }
.email-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 0.25rem; }
.email-meta { display: flex; gap: 0.75rem; font-size: 0.8rem; color: var(--text-muted); }
`

const inject = createCSSInjector(CSS)


export default function IntegrationTile({
  provider,
  subtitle,
  connected,
  accounts = [],
  stats,
  profiles = [],
  emails = [],
  events = [],
  loading,
  syncing = {},
  onConnect,
  onDisconnect,
  onSync,
  onOpenSettings,
  onRefine,
  className = '',
  ...tileProps
}) {
  inject()
  const [expanded, setExpanded] = useState(false)
  const meta = getCategory(provider)
  const Icon = meta.icon
  const hasAccounts = accounts.length > 0
  const hasSettings = provider === 'gmail' || provider === 'drive' || provider === 'calendar'
  const pitch = PITCHES[provider]

  const toggle = (e) => {
    if (e.target.closest('button')) return
    setExpanded((p) => !p)
  }

  const previewStats = stats ? [
    { icon: stats.events != null ? CalendarDays : Archive, value: stats.emails ?? stats.files ?? stats.events ?? 0, label: stats.emails != null ? 'emails' : stats.files != null ? 'files' : 'events' },
    ...(stats.queries > 0 ? [{ icon: SearchCheck, value: stats.queries, label: 'queries' }] : []),
  ] : []

  return (
    <Tile
      category={provider}
      width={expanded ? 'half' : 'quarter'}
      className={`integration-tile${expanded ? ' expanded' : ''} ${className}`.trim()}
      onClick={toggle}
      {...tileProps}
    >
      <IntegrationBackdrop provider={provider} icon={Icon} />
      {!expanded ? (
        <div className="int-preview">
          <div className="int-preview-icon" style={{ background: meta.color }}>
            <Icon size={22} />
          </div>
          <div className="int-preview-name">
            {meta.label}
            {hasAccounts && accounts.length > 1 && (
              <span className="int-count-badge">{accounts.length}</span>
            )}
          </div>
          {connected ? (
            <>
              <div className="int-preview-status connected">
                {hasAccounts ? `${accounts.length} account${accounts.length > 1 ? 's' : ''}` : 'Connected'}
              </div>
              {previewStats.length > 0 && (
                <div className="int-preview-stats">
                  {previewStats.map((s, i) => {
                    const SIcon = s.icon
                    return <span key={i}><SIcon size={12} /> {s.value}</span>
                  })}
                </div>
              )}
            </>
          ) : (
            <>
              {pitch && <div className="int-pitch-tagline">{pitch.tagline}</div>}
              {pitch && (
                <div className="int-pitch-words">
                  <span className="int-pitch-words-label">Unlocks</span>
                  <RotatingWords words={pitch.words} />
                </div>
              )}
              <button
                className="btn-small int-connect int-preview-connect"
                onClick={onConnect}
                disabled={loading}
              >
                <Plus size={14} /> Connect
              </button>
            </>
          )}
        </div>
      ) : (
      <div className="int-tile-top">
        <div className="int-tile-icon" style={{ background: meta.color }}>
          <Icon size={20} />
        </div>
        <div className="int-tile-center">
          <div className="int-tile-name">
            {meta.label}
            {hasAccounts && accounts.length > 1 && (
              <span className="int-count-badge">{accounts.length}</span>
            )}
          </div>
          <div className="int-tile-sub">{subtitle}</div>
          {connected && hasAccounts ? (
            <div className="int-tile-emails">
              {accounts.map((a) => a.account_email ? maskEmail(a.account_email) : a.id?.slice(0, 8)).join(', ')}
            </div>
          ) : connected && !hasAccounts ? (
            <div className="int-tile-emails">Connected</div>
          ) : (
            <div className="int-tile-emails disconnected">Not connected</div>
          )}
          {stats && (
            <div className="int-tile-stats">
              {stats.emails != null && <span><Archive size={12} /> {stats.emails} emails</span>}
              {stats.files != null && <span><Archive size={12} /> {stats.files} files</span>}
              {stats.events != null && <span><CalendarDays size={12} /> {stats.events} events</span>}
              {stats.queries > 0 && <span><SearchCheck size={12} /> {stats.queries} queries</span>}
            </div>
          )}
        </div>
        <div className="int-tile-actions" onClick={(e) => e.stopPropagation()}>
          {connected && hasAccounts && (
            <>
              {hasSettings && onRefine && (
                <Tooltip content="Refine with AI"><button className="btn-small btn-icon" onClick={onRefine}>
                  <MessageSquarePlus size={14} />
                </button>
                </Tooltip>
              )}
              {hasSettings && (
                <Tooltip content="Settings"><button className="btn-small btn-icon" onClick={onOpenSettings}>
                  <Settings size={14} />
                </button>
                </Tooltip>
              )}
              <button className="btn-small btn-primary" onClick={onConnect} disabled={loading}>
                <Plus size={14} /> Add
              </button>
            </>
          )}
          {connected && !hasAccounts && (
            <>
              <button className="btn-small btn-secondary" onClick={() => onSync()} disabled={syncing[provider]}>
                <RefreshCw size={12} /> {syncing[provider] ? '…' : 'Sync'}
              </button>
              <button className="btn-small btn-ghost" onClick={() => onDisconnect()} disabled={loading}>Disconnect</button>
            </>
          )}
          {!connected && (
            <button className="btn-small int-connect" onClick={onConnect} disabled={loading}>Connect</button>
          )}
        </div>
      </div>
      )}

      {expanded && (
        <div className="int-tile-expand" onClick={(e) => e.stopPropagation()}>
          {hasAccounts && accounts.map((acct) => {
            const key = `${provider}-${acct.id}`
            return (
              <div key={acct.id} className="int-account-row">
                <span className="int-account-email">{acct.account_email || `Account ${acct.id?.slice(0, 8)}`}</span>
                <span className="int-account-date">{acct.connected_at?.slice(0, 10)}</span>
                <button className="btn-small btn-secondary" onClick={() => onSync(acct.id)} disabled={syncing[key]}>
                  <RefreshCw size={12} /> {syncing[key] ? '…' : provider === 'drive' ? 'Scan' : 'Sync'}
                </button>
                <button className="btn-small btn-ghost" onClick={() => onDisconnect(acct.id)} disabled={loading}>Disconnect</button>
              </div>
            )
          })}
          {hasAccounts && profiles.length > 0 && (
            <div className="int-query-row">
              <SearchCheck size={13} className="int-query-icon" />
              {profiles.slice(0, 3).map((p) => (
                <Tooltip key={p.id} content={p.query}><span className="int-query-chip">
                  {p.display_name}: {p.query}
                </span>
                </Tooltip>
              ))}
              {profiles.length > 3 && (
                <span className="int-query-more">+{profiles.length - 3} more</span>
              )}
            </div>
          )}
          {emails.length > 0 && (
            <div className="int-emails-list">
              {emails.slice(0, 5).map((e) => (
                <div key={e.id} className="int-email-row">
                  <span className="int-email-subject">{e.subject || '(no subject)'}</span>
                  <span className="int-email-sender">{e.from_address}</span>
                  <span className="int-email-date">{e.date?.slice(0, 10)}</span>
                  {e.attachment_count > 0 && <SignalBadge tone="info" size="sm">{e.attachment_count} att.</SignalBadge>}
                  {e.ai_processed_at && <SignalBadge tone="success" size="sm">done</SignalBadge>}
                </div>
              ))}
              {emails.length > 5 && (
                <div className="int-email-row">
                  <span className="int-email-subject" style={{ color: 'var(--text-muted)' }}>+{emails.length - 5} more — view all in settings</span>
                </div>
              )}
            </div>
          )}
          {events.length > 0 && (
            <div className="int-emails-list">
              {events.slice(0, 5).map((event) => (
                <div key={event.id} className="int-email-row">
                  <span className="int-email-subject">{event.title || '(busy)'}</span>
                  <span className="int-email-sender">{event.location || event.calendar_summary || event.organizer_email}</span>
                  <span className="int-email-date">{event.start_at?.slice(0, 10)}</span>
                  {event.is_health_related && <SignalBadge tone="success" size="sm">health</SignalBadge>}
                </div>
              ))}
              {events.length > 5 && (
                <div className="int-email-row">
                  <span className="int-email-subject" style={{ color: 'var(--text-muted)' }}>+{events.length - 5} more - view all in settings</span>
                </div>
              )}
            </div>
          )}
          {!hasAccounts && connected && (
            <div className="int-account-row">
              <span style={{ color: 'var(--text-muted)', fontSize: '0.82rem' }}>
                Sync to pull your latest health data.
              </span>
            </div>
          )}
        </div>
      )}
    </Tile>
  )
}
