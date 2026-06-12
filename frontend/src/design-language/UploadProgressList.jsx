import { Check, X } from 'lucide-react'
import DocThumbnail from './DocThumbnail'
import { ANIM, DURATION, EASING, initMotion } from './motion'
import { createCSSInjector } from './theme'

const CSS = `

.upload-progress-content{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:1rem;color:var(--text-secondary);font-size:.9rem;will-change:transform,opacity}
.upload-progress-content.exiting{animation:${ANIM.zoomOut} ${DURATION.glacial}ms ${EASING.easeSoft} forwards}
.upload-status-msg{color:var(--text-secondary);font-size:.95rem;margin:0}
.file-tiles{display:flex;flex-wrap:wrap;justify-content:center;gap:1rem;width:100%}
.file-tile{display:flex;flex-direction:column;align-items:center;gap:.35rem;width:90px;transition:transform ${DURATION.normal}ms;animation:${ANIM.cardEnter} 260ms ${EASING.easeOut} both;animation-delay:calc(var(--file-index,0) * 45ms)}
.file-tile:hover{transform:scale(1.025)}
.file-tile-badge{width:64px;height:64px;border-radius:var(--radius-md);display:flex;align-items:center;justify-content:center;position:relative;background:color-mix(in srgb,var(--tile-color,#64748b) 15%,transparent);border:1.5px solid color-mix(in srgb,var(--tile-color,#64748b) 40%,transparent);overflow:hidden}
.file-tile-badge .doc-thumb{position:absolute;inset:0;width:100%!important;height:100%!important;border:0;border-radius:var(--radius-md);background:transparent}
.file-tile-emoji{font-size:1.4rem;position:relative;z-index:2;transition:transform ${DURATION.normal}ms}
.file-tile-shimmer{position:absolute;inset:0;background:linear-gradient(110deg,transparent 30%,rgba(255,255,255,.08) 50%,transparent 70%);animation:${ANIM.shimmer} 1.5s ease-in-out infinite;z-index:2}
.file-tile-fill{position:absolute;bottom:0;left:0;right:0;background:color-mix(in srgb,var(--tile-color,#64748b) 30%,transparent);transition:height ${DURATION.slow}ms linear;z-index:1;border-radius:0 0 var(--radius-md) var(--radius-md)}
.file-tile-check,.file-tile-x{position:absolute;bottom:-2px;right:-2px;width:18px;height:18px;border-radius:50%;display:flex;align-items:center;justify-content:center;font-size:.55rem;font-weight:700;z-index:3;color:#fff;animation:${ANIM.statusPop} .18s ease both}
.file-tile-check{background:var(--success)}
.file-tile-x{background:var(--danger)}
.file-tile.done .file-tile-badge{border-color:color-mix(in srgb,var(--tile-color,#64748b) 60%,transparent)}
.file-tile.error .file-tile-badge{border-color:var(--danger);background:var(--danger-surface)}
.file-tile-name{font-size:.72rem;color:var(--text);text-align:center;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:90px;width:100%}
.file-tile-label{font-size:.65rem;color:var(--text-muted);text-transform:uppercase;letter-spacing:.04em;font-weight:600;max-width:90px;text-align:center;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
@media (prefers-reduced-motion:reduce){.upload-progress-content.exiting,.file-tile,.file-tile-check,.file-tile-x{animation:none}.upload-progress-content.exiting{opacity:0}}
`

const inject = createCSSInjector(CSS)

export default function UploadProgressList({ uploadState }) {
  inject()
  initMotion()
  const errors = uploadState.errors.filter(Boolean).length
  const imported = Math.max(0, uploadState.done - errors)
  const activeStage = uploadState.files.find((file) => file.status === 'uploading' && file.stage)?.stage
  const statusText = uploadState.done < uploadState.files.length
    ? activeStage || `Processing ${uploadState.files.length} file${uploadState.files.length > 1 ? 's' : ''}...`

    : errors > 0
      ? `${imported} imported, ${errors} failed`

      : `${uploadState.done} file${uploadState.done > 1 ? 's' : ''} processed`

  return (
    <div className={`upload-progress-content${uploadState.exiting ? ' exiting' : ''}`}>
      <p className="upload-status-msg">{statusText}</p>
      <div className="file-tiles">
        {uploadState.files.map((fp, i) => (
          <div key={fp.id || i} className={`file-tile ${fp.status}`} style={{ '--file-index': i }}>
            <div className="file-tile-badge" style={{ '--tile-color': fp.color }}>
              {fp.canThumb ? (
                <DocThumbnail document={fp} size="sm" fill poll={fp._pendingThumbnail} />
              ) : (
                <span className="file-tile-emoji"><fp.Icon size={20} /></span>
              )}
              {fp.status === 'uploading' && (
                <>
                  <div className="file-tile-fill" style={{ height: `${fp.pct || 0}%` }} />
                  <div className="file-tile-shimmer" />
                </>
              )}
              {fp.status === 'done' && <span className="file-tile-check"><Check size={14} /></span>}
              {fp.status === 'error' && <span className="file-tile-x"><X size={14} /></span>}
            </div>
            <span className="file-tile-name">{fp.name}</span>
            <span className="file-tile-label">
              {fp.status === 'uploading' ? `${fp.pct || 0}%${fp.stage ? ` - ${fp.stage}` : ''}` :
                fp.status === 'done' ? fp.label :
                  fp.status === 'error' ? 'Failed' : fp.label}
            </span>
          </div>
        ))}
      </div>
    </div>
  )
}
