import DocThumbnail from './DocThumbnail'
import { Tile } from './Tile'
import { getCategory, createCSSInjector } from './theme'
import { DURATION, initMotion } from './motion'

const CSS = `
.upload-result-tile{position:relative;overflow:hidden;cursor:pointer;min-height:150px}
.urt-layout{position:relative;z-index:2;height:100%;display:flex;flex-direction:column;gap:.55rem;padding:.65rem}
.urt-thumb{height:82px;border-radius:10px;overflow:hidden;border:1px solid color-mix(in srgb,var(--tint,#64748b) 42%,transparent);background:rgba(0,0,0,.18)}
.urt-thumb .doc-thumb{width:100%;height:100%;border:none;border-radius:0;background:transparent}
.urt-thumb .doc-thumb-img{object-fit:cover}
.urt-tint{position:absolute;inset:0;z-index:1;background:linear-gradient(145deg,color-mix(in srgb,var(--tint,#64748b) 22%,transparent) 0%,rgba(0,0,0,0.22) 100%);transition:opacity ${DURATION.normal}ms;opacity:.7}
.upload-result-tile:hover .urt-tint{opacity:.95}
.urt-info{display:grid;grid-template-columns:auto 1fr;align-items:center;gap:.25rem .45rem;min-width:0}
.urt-icon{display:inline-flex;color:var(--tint,#64748b)}
.urt-label{font-size:0.72rem;font-weight:700;color:#fff;text-transform:uppercase;letter-spacing:0.04em;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.urt-summary{grid-column:1/-1;font-size:0.68rem;color:rgba(255,255,255,0.72);line-height:1.3;max-width:100%;overflow:hidden;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical}
@media(max-width:768px){.upload-result-tile{min-height:0}.urt-layout{padding:.45rem;gap:.35rem}.urt-thumb{height:58px}.urt-label{font-size:.58rem}.urt-summary{display:none}}
`

const inject = createCSSInjector(CSS)

export default function UploadResultTile({ result, onView, className = '', ...tileProps }) {
  inject()
  initMotion()
  const extracted = result.extracted_data || {}
  const docType = result.document_type || 'other'
  const meta = getCategory(docType)
  const Icon = meta.icon
  const summary = extracted.raw_summary || ''

  return (
    <Tile
      width="quarter"
      className={`upload-result-tile ${className}`.trim()}
      category={docType}
      onClick={() => onView?.(result)}
      {...tileProps}
    >
      <div className="urt-tint" style={{ '--tint': meta.color }} />
      <div className="urt-layout" style={{ '--tint': meta.color }}>
        <div className="urt-thumb">
          <DocThumbnail document={result} size="md" fill poll={!!result._pendingThumbnail} />
        </div>
        <div className="urt-info">
          <span className="urt-icon"><Icon size={16} /></span>
          <span className="urt-label">{meta.label}</span>
          {summary && <span className="urt-summary">{summary.slice(0, 80)}</span>}
        </div>
      </div>
    </Tile>
  )
}