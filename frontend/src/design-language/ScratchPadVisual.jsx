import { lazy, Suspense } from 'react'
import { Maximize2 } from 'lucide-react'
import { CloseButton } from './BaseModal'
import MarkdownRenderer from './MarkdownRenderer'
import TableRenderer from './TableRenderer'
import { createCSSInjector } from './theme'

const CSS = `
.sp-card-shell{position:relative}
.sp-card-shell.interactive,.sp-note-card.interactive,.sp-table-card.interactive{cursor:pointer}
.sp-card-shell.interactive:focus-visible,.sp-note-card.interactive:focus-visible,.sp-table-card.interactive:focus-visible{outline:2px solid var(--accent);outline-offset:3px}
.sp-card-actions{position:absolute;top:.55rem;right:.55rem;z-index:3;display:flex;align-items:center;gap:.35rem}
.sp-card-action{width:28px;height:28px;border:1px solid var(--border);border-radius:var(--radius-sm);background:rgba(15,23,42,.78);color:var(--text-muted);display:inline-flex;align-items:center;justify-content:center;cursor:pointer;transition:background var(--transition),color var(--transition),border-color var(--transition)}
.sp-card-action:hover{background:var(--surface-raised);color:var(--text);border-color:var(--accent)}
.sp-card-close{position:static;opacity:.65}
.sp-card-close:hover{opacity:1}
.sp-chart-card{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);padding:1rem;position:relative}
.sp-chart-title{font-size:.85rem;font-weight:600;color:var(--text);margin:0 4.25rem .5rem 0}
.sp-chart-wrap{margin:0 -.5rem}
.sp-legend{display:flex;flex-wrap:wrap;gap:.75rem;margin-top:.5rem;font-size:.75rem;color:var(--text-muted)}
.sp-legend-item{display:flex;align-items:center;gap:.35rem}
.sp-legend-dot{width:8px;height:8px;border-radius:50%;display:inline-block}
.sp-legend-range{color:var(--text-muted);font-size:.68rem;opacity:.7}
.sp-annotations{display:flex;flex-wrap:wrap;gap:.5rem;margin-top:.5rem;font-size:.72rem;color:var(--accent)}
.sp-anno{display:flex;align-items:center;gap:.3rem}
.sp-anno-marker{width:6px;height:6px;border-radius:50%;background:var(--accent);display:inline-block}
.sp-note-card{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);padding:1rem;position:relative}
.sp-note-title{font-size:.85rem;font-weight:600;color:var(--text);margin:0 4.25rem .5rem 0}
.sp-note-content{font-size:.8rem;color:#cbd5e1;line-height:1.5}
.sp-note-content h1,.sp-note-content h2,.sp-note-content h3{font-size:.9rem;margin:.5rem 0 .25rem;color:var(--text)}
.sp-note-content ul,.sp-note-content ol{padding-left:1.25rem;margin:.25rem 0}
.sp-note-content p{margin:.25rem 0}
.sp-table-card{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);padding:1rem;position:relative}
.sp-table-title{font-size:.85rem;font-weight:600;color:var(--text);margin:0 4.25rem .5rem 0}
.sp-table-wrap{overflow-x:auto}
.sp-table-wrap .data-table{width:100%;font-size:.78rem}
`

const inject = createCSSInjector(CSS)
const ChartCard = lazy(() => import('./ChartCard'))

function openProps(onOpen) {
  if (!onOpen) return {}
  return {
    role: 'button',
    tabIndex: 0,
    onClick: onOpen,
    onKeyDown: (event) => {
      if (event.key !== 'Enter' && event.key !== ' ') return
      event.preventDefault()
      onOpen()
    },
  }
}

function CardActions({ onOpen, onRemove }) {
  if (!onOpen && !onRemove) return null
  return (
    <div className="sp-card-actions">
      {onOpen && (
        <button
          type="button"
          className="sp-card-action"
          title="Open"
          onClick={(event) => {
            event.stopPropagation()
            onOpen()
          }}
        >
          <Maximize2 size={14} />
        </button>
      )}
      {onRemove && (
        <CloseButton
          className="sp-card-close"
          onClick={(event) => {
            event?.stopPropagation?.()
            onRemove()
          }}
        />
      )}
    </div>
  )
}

function TableCard({ visual, onOpen, onRemove }) {
  const { columns = [], rows = [] } = visual
  if (!columns.length || !rows.length) return null
  return (
    <div className={`sp-table-card${onOpen ? ' interactive' : ''}`} {...openProps(onOpen)}>
      <CardActions onOpen={onOpen} onRemove={onRemove} />
      <h4 className="sp-table-title">{visual.title}</h4>
      <div className="sp-table-wrap">
        <TableRenderer columns={columns} rows={rows} />
      </div>
    </div>
  )
}

function NoteCard({ visual, onOpen, onRemove }) {
  return (
    <div className={`sp-note-card${onOpen ? ' interactive' : ''}`} {...openProps(onOpen)}>
      <CardActions onOpen={onOpen} onRemove={onRemove} />
      <h4 className="sp-note-title">{visual.title}</h4>
      <MarkdownRenderer content={visual.content} className="sp-note-content" />
    </div>
  )
}

function ChartVisual({ visual, onOpen, onRemove, height }) {
  return (
    <div className={`sp-card-shell${onOpen ? ' interactive' : ''}`} {...openProps(onOpen)}>
      <CardActions onOpen={onOpen} onRemove={onRemove} />
      <Suspense fallback={<div className="sp-chart-card"><p className="sp-chart-title">{visual.title}</p></div>}>
        <ChartCard visual={visual} height={height} />
      </Suspense>
    </div>
  )
}

export function getScratchPadVisual(extracted) {
  if (!extracted) return null
  return extracted.scratchpad_visual || extracted._scratchpad_visual || null
}

export function ScratchPadVisualDocument({ extracted }) {
  inject()
  const visual = getScratchPadVisual(extracted)
  if (!visual) return null
  return (
    <div className="scratchpad-document-view">
      <ScratchPadVisualCard visual={visual} expanded />
    </div>
  )
}

export default function ScratchPadVisualCard({ visual, onOpen, onRemove, expanded = false }) {
  inject()
  if (visual.type === 'chart') return <ChartVisual visual={visual} onOpen={onOpen} onRemove={onRemove} height={expanded ? 420 : 220} />
  if (visual.type === 'table') return <TableCard visual={visual} onOpen={onOpen} onRemove={onRemove} />
  if (visual.type === 'note') return <NoteCard visual={visual} onOpen={onOpen} onRemove={onRemove} />
  return null
}
