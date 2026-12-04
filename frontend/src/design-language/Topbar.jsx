import { memo, useState, useRef, useEffect } from 'react'
import { ChevronUp, ChevronDown } from 'lucide-react'
import Tooltip from './Tooltip'
import { useNavigate } from 'react-router-dom'
import { useAuth } from '../context/AuthContext'
import useAuthedBlobUrl from '../hooks/useAuthedBlobUrl'
import { useProcessingVisuals } from '../context/ProcessingContext'
import Nav from './Nav'
import LlmUsageModal from './LlmUsageModal'
import { getCategory, createCSSInjector } from './theme'
import { ANIM, DURATION, initMotion } from './motion'

const CSS = `
.topbar{position:sticky;top:0;z-index:100;display:flex;align-items:center;justify-content:space-between;height:56px;padding:0 1.5rem;background:rgba(18,25,45,0.7);-webkit-backdrop-filter:blur(20px);backdrop-filter:blur(20px);border-bottom:1px solid var(--border)}
.topbar-left{display:flex;align-items:center;gap:2rem}
.topbar-brand{font-size:1.25rem;font-weight:800;letter-spacing:-0.02em;background:transparent;color:var(--text);white-space:nowrap;border:none;cursor:pointer;padding:0.25rem 0.35rem;display:flex;align-items:center;gap:0.35rem;border-radius:var(--radius-sm)}
.topbar-brand:hover{background:var(--surface-raised);color:var(--text)}
.topbar-brand.open{background:var(--accent-dim);color:var(--accent)}
.brand-name{background:linear-gradient(135deg,var(--accent),#a78bfa);-webkit-background-clip:text;-webkit-text-fill-color:transparent;background-clip:text}
.brand-icon{width:22px;height:22px;border-radius:4px;flex-shrink:0}
.brand-chevron{color:var(--text-muted);flex-shrink:0;display:inline-flex}
.brand-tag{font-size:0.7rem;font-weight:700;color:var(--accent);background:var(--accent-dim);padding:0.15rem 0.5rem;border-radius:999px;margin-left:0.35rem;vertical-align:middle}
.topbar-right{position:relative;display:flex;align-items:center}
.topbar-scratchpad-btn{position:relative;background:none;border:1px solid var(--border-visible);border-radius:8px;color:var(--text-muted);font-size:0.9rem;padding:0.3rem 0.5rem;cursor:pointer;margin-right:0.5rem;transition:color var(--transition),border-color var(--transition)}
.topbar-scratchpad-btn:hover{color:var(--text);border-color:var(--border-visible)}
.sp-topbar-badge{position:absolute;top:-4px;right:-6px;background:var(--accent);color:#070b14;font-size:0.55rem;font-weight:700;padding:0 4px;border-radius:6px;line-height:1.4}
.topbar-user-btn{display:flex;align-items:center;gap:0.5rem;background:transparent;color:var(--text-secondary);border:1px solid var(--border);padding:0.35rem 0.65rem;border-radius:var(--radius);font-size:0.85rem;font-weight:500;cursor:pointer}
.topbar-user-btn:hover{background:var(--surface-raised);color:var(--text)}
.user-avatar{width:28px;height:28px;border-radius:50%;background:var(--accent-dim);color:var(--accent);display:flex;align-items:center;justify-content:center;font-size:0.85rem;font-weight:700;overflow:hidden}
.user-avatar-img{width:100%;height:100%;object-fit:cover}
.user-email{max-width:160px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:0.82rem}
.user-chevron{font-size:0.6rem;color:var(--text-muted)}
.topbar-login-btn{padding:0.4rem 1rem;font-size:0.85rem}
.user-dropdown{position:absolute;top:calc(100% + 0.5rem);right:0;width:220px;background:rgba(18,25,45,0.85);-webkit-backdrop-filter:blur(20px);backdrop-filter:blur(20px);border:1px solid var(--border-visible);border-radius:var(--radius);box-shadow:var(--shadow-lg);overflow:hidden;z-index:200;animation:${ANIM.fadeIn} ${DURATION.quick}ms ease}
.user-dropdown-header{padding:0.6rem 0.85rem;font-size:0.75rem;color:var(--text-muted);border-bottom:1px solid var(--border);word-break:break-all}
.user-dropdown-item{display:block;width:100%;text-align:left;padding:0.55rem 0.85rem;background:transparent;color:var(--text-secondary);border:none;border-radius:0;font-size:0.85rem;font-weight:500;cursor:pointer}
.user-dropdown-item:hover{background:var(--surface-raised);color:var(--text)}
.user-dropdown-item.danger{color:var(--danger)}
.user-dropdown-item.danger:hover{background:rgba(239,68,68,0.08)}
@media(max-width:768px){.topbar{height:48px;padding:0 0.75rem;padding-left:calc(0.75rem + env(safe-area-inset-left,0px));padding-right:calc(0.75rem + env(safe-area-inset-right,0px))}.topbar-left{gap:0.75rem}.topbar-brand{font-size:1rem;gap:0.25rem}.brand-icon{width:18px;height:18px}.topbar-scratchpad-btn{display:none}.topbar-user-btn{min-width:44px;min-height:44px}}
`

const inject = createCSSInjector(CSS)


const Topbar = memo(function Topbar({ navOpen, onToggleNav, navLinks, onNavigate, onSettings }) {
  inject()
  initMotion()
  const { user, logout } = useAuth()
  const { visuals, toggleScratchPad } = useProcessingVisuals()
  const navigate = useNavigate()

  const handleSettings = () => { onSettings() }

  return (
    <header className="topbar">
      <div className="topbar-left">
        <button className={`topbar-brand${navOpen ? ' open' : ''}`} onClick={() => onToggleNav()} aria-expanded={navOpen} aria-label="Quick navigation">
          <img src="/icons/favicon-32x32.png" alt="" className="brand-icon" width="22" height="22" />
          <span className="brand-name">Lifespan</span><span className="brand-tag">live</span>
          <span className="brand-chevron">{navOpen ? <ChevronUp size={12} /> : <ChevronDown size={12} />}</span>
        </button>
        <Nav links={navLinks} onNavigate={onNavigate} expanded={navOpen} onClose={() => onToggleNav(false)} />
      </div>

      <div className="topbar-right">
        {user && (
          <Tooltip content="Scratch Pad"><button type="button" className="topbar-scratchpad-btn" onClick={toggleScratchPad} aria-label="Scratch Pad">
            {(() => { const SpIcon = getCategory('scratchpad').icon; return <SpIcon size={18} /> })()}
            {visuals.length > 0 && <span className="sp-topbar-badge">{visuals.length}</span>}
          </button></Tooltip>
        )}
        {user ? (
          <UserMenu user={user} logout={logout} navigate={navigate} onSettings={handleSettings} />
        ) : (
          <button className="topbar-login-btn" onClick={() => navigate('/login')}>
            Sign in
          </button>
        )}
      </div>
    </header>
  )
})

const UserMenu = memo(function UserMenu({ user, logout, navigate, onSettings }) {
  const [open, setOpen] = useState(false)
  const [usageOpen, setUsageOpen] = useState(false)
  const menuRef = useRef(null)
  const avatarUrl = useAuthedBlobUrl(user.profile_picture_url)

  useEffect(() => {
    function handleClick(e) {
      if (menuRef.current && !menuRef.current.contains(e.target)) setOpen(false)
    }
    document.addEventListener('mousedown', handleClick)
    return () => document.removeEventListener('mousedown', handleClick)
  }, [])

  return (
    <div ref={menuRef}>
      {usageOpen && <LlmUsageModal onClose={() => setUsageOpen(false)} />}
      <button type="button" className="topbar-user-btn" onClick={() => setOpen(!open)} aria-haspopup="menu" aria-expanded={open}>
        <span className="user-avatar">
          {avatarUrl ? (
            <img src={avatarUrl} alt="" className="user-avatar-img" />
          ) : (
            user.email?.charAt(0).toUpperCase() || '?'
          )}
        </span>
        <span className="user-email">{user.email}</span>
        <span className="user-chevron">{open ? <ChevronUp size={14} /> : <ChevronDown size={14} />}</span>
      </button>
      {open && (
        <div className="user-dropdown">
          <div className="user-dropdown-header">{user.email}</div>
          <button className="user-dropdown-item" onClick={() => { setOpen(false); onSettings() }}>
            Settings
          </button>
          <button className="user-dropdown-item" onClick={() => { setOpen(false); setUsageOpen(true) }}>
            LLM usage
          </button>
          <button className="user-dropdown-item danger" onClick={() => { setOpen(false); logout(); navigate('/login') }}>
            Sign out
          </button>
        </div>
      )}
    </div>
  )
})

export default Topbar
