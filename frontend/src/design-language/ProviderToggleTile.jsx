import { Star } from 'lucide-react'
import { createCSSInjector, getCategory } from './theme'
import ProviderLogo from './logos/ProviderLogo'

const CSS = `
.provider-tile{position:relative;display:flex;align-items:center;gap:0.9rem;padding:0.9rem 1rem;border:1px solid var(--border);border-radius:var(--radius);background:var(--surface-raised);transition:border-color var(--transition),opacity var(--transition)}
.provider-tile.on{border-color:color-mix(in srgb,var(--provider-color) 55%,var(--border))}
.provider-tile.off{opacity:0.62}
.provider-tile .provider-icon{display:flex;align-items:center;justify-content:center;width:38px;height:38px;border-radius:10px;flex-shrink:0;color:var(--provider-color);background:color-mix(in srgb,var(--provider-color) 14%,transparent)}
.provider-tile .provider-body{flex:1;min-width:0;display:flex;flex-direction:column;gap:0.2rem}
.provider-tile .provider-name{display:flex;align-items:center;gap:0.45rem;font-weight:600;font-size:0.92rem;color:var(--text)}
.provider-tile .provider-rec{display:inline-flex;align-items:center;gap:0.25rem;font-size:0.66rem;font-weight:600;color:var(--provider-color);background:color-mix(in srgb,var(--provider-color) 14%,transparent);padding:0.08rem 0.4rem;border-radius:8px}
.provider-tile .provider-sub{font-size:0.74rem;color:var(--text-muted)}
.provider-tile .provider-track{width:38px;height:22px;border-radius:11px;background:rgba(255,255,255,0.12);position:relative;flex-shrink:0;cursor:pointer;border:none;padding:0;transition:background var(--transition)}
.provider-tile .provider-track::after{content:'';position:absolute;top:2px;left:2px;width:18px;height:18px;border-radius:50%;background:#fff;transition:transform var(--transition);box-shadow:0 1px 3px rgba(0,0,0,0.3)}
.provider-tile .provider-track.on{background:var(--provider-color)}
.provider-tile .provider-track.on::after{transform:translateX(16px)}
.provider-tile .provider-track:disabled{opacity:0.5;cursor:not-allowed}
`

const inject = createCSSInjector(CSS)

export default function ProviderToggleTile({ provider, enabled, recommended, subtitle, onToggle, disabled = false }) {
  inject()
  const cat = getCategory(provider)
  return (
    <div className={`provider-tile ${enabled ? 'on' : 'off'}`} style={{ '--provider-color': cat.color }}>
      <span className="provider-logo-slot"><ProviderLogo provider={provider} size={38} /></span>
      <div className="provider-body">
        <div className="provider-name">
          {cat.label}
          {recommended && <span className="provider-rec"><Star size={11} /> Recommended</span>}
        </div>
        {subtitle && <div className="provider-sub">{subtitle}</div>}
      </div>
      <button
        type="button"
        className={`provider-track ${enabled ? 'on' : ''}`}
        onClick={() => onToggle(!enabled)}
        disabled={disabled}
        aria-pressed={enabled}
        aria-label={`Toggle ${cat.label}`}
      />
    </div>
  )
}
