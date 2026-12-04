import { Star } from 'lucide-react'
import { Tile } from './Tile'
import { createCSSInjector, getCategory } from './theme'
import ProviderLogo from './logos/ProviderLogo'

const CSS = `
.provider-tile.off .provider-content{opacity:0.62}
.provider-tile .provider-content{flex:1;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:0.5rem;text-align:center;padding:0.9rem 1rem;transition:opacity var(--transition)}
.provider-tile .provider-name{display:flex;align-items:center;justify-content:center;flex-wrap:wrap;gap:0.45rem;font-weight:600;font-size:0.92rem;color:var(--text)}
.provider-tile .provider-rec{display:inline-flex;align-items:center;gap:0.25rem;font-size:0.66rem;font-weight:600;color:var(--tile-color);background:color-mix(in srgb,var(--tile-color) 14%,transparent);padding:0.08rem 0.4rem;border-radius:8px}
.provider-tile .provider-sub{font-size:0.74rem;color:var(--text-muted)}
.provider-tile .provider-track{width:38px;height:22px;border-radius:11px;background:rgba(255,255,255,0.12);position:relative;flex-shrink:0;cursor:pointer;border:none;padding:0;margin-top:0.25rem;transition:background var(--transition)}
.provider-tile .provider-track::after{content:'';position:absolute;top:2px;left:2px;width:18px;height:18px;border-radius:50%;background:#fff;transition:transform var(--transition);box-shadow:0 1px 3px rgba(0,0,0,0.3)}
.provider-tile .provider-track.on{background:var(--tile-color)}
.provider-tile .provider-track.on::after{transform:translateX(16px)}
.provider-tile .provider-track:disabled{opacity:0.5;cursor:not-allowed}
.tile.provider-tile.on{border-color:color-mix(in srgb,var(--tile-color) 55%,var(--border))}
`

const inject = createCSSInjector(CSS)

export default function ProviderToggleTile({ provider, enabled, recommended, subtitle, onToggle, disabled = false, className = '', ...tileProps }) {
  inject()
  const cat = getCategory(provider)
  return (
    <Tile
      category={provider}
      className={`provider-tile ${enabled ? 'on' : 'off'} ${className}`.trim()}
      {...tileProps}
    >
      <div className="provider-content">
        <ProviderLogo provider={provider} size={38} />
        <div className="provider-name">
          {cat.label}
          {recommended && <span className="provider-rec"><Star size={11} /> Recommended</span>}
        </div>
        {subtitle && <div className="provider-sub">{subtitle}</div>}
        <button
          type="button"
          className={`provider-track ${enabled ? 'on' : ''}`}
          onClick={() => onToggle(!enabled)}
          disabled={disabled}
          aria-pressed={enabled}
          aria-label={`Toggle ${cat.label}`}
        />
      </div>
    </Tile>
  )
}
