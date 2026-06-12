import { useState, useEffect, useCallback } from 'react'
import { RefreshCw, Trash2 } from 'lucide-react'
import api from '../services/api'
import { BaseModal } from './BaseModal'
import { createCSSInjector } from './theme'
import ErrorState from './ErrorState'
import LoadingState from './LoadingState'

const CSS = `
.llm-usage{display:flex;flex-direction:column;gap:1rem}
.llm-usage-actions{display:flex;align-items:center;gap:0.5rem;flex-wrap:wrap}
.llm-usage-tabs{display:flex;gap:0.4rem}
.llm-usage-tab{padding:0.4rem 0.85rem;background:var(--surface);border:1px solid var(--border);border-radius:var(--radius-sm);color:var(--text-secondary);font-size:0.8rem;cursor:pointer;font-weight:500}
.llm-usage-tab:hover{background:var(--surface-raised);color:var(--text)}
.llm-usage-tab.active{background:var(--accent-dim);color:var(--accent);border-color:var(--accent)}
.llm-usage-spacer{flex:1}
.llm-usage-btn{display:inline-flex;align-items:center;gap:0.35rem;padding:0.4rem 0.7rem;background:var(--surface);border:1px solid var(--border);border-radius:var(--radius-sm);color:var(--text-secondary);font-size:0.8rem;cursor:pointer}
.llm-usage-btn:hover{color:var(--text);background:var(--surface-raised)}
.llm-usage-totals{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:0.6rem}
.llm-usage-card{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);padding:0.65rem 0.85rem}
.llm-usage-card .lbl{font-size:0.65rem;text-transform:uppercase;letter-spacing:0.06em;color:var(--text-muted);margin-bottom:0.25rem}
.llm-usage-card .val{font-size:1.15rem;font-weight:700;color:var(--text);font-variant-numeric:tabular-nums}
.llm-usage-card .sub{font-size:0.7rem;color:var(--text-muted);margin-top:0.15rem}
.llm-usage-table-wrap{overflow:auto;max-height:55vh;border:1px solid var(--border);border-radius:var(--radius);background:var(--surface)}
.llm-usage-table{width:100%;border-collapse:collapse;font-size:0.76rem}
.llm-usage-table th{position:sticky;top:0;background:var(--surface-raised);text-align:left;padding:0.5rem 0.65rem;border-bottom:1px solid var(--border);color:var(--text-muted);font-size:0.65rem;text-transform:uppercase;letter-spacing:0.05em;z-index:1;font-weight:600}
.llm-usage-table td{padding:0.5rem 0.65rem;border-bottom:1px solid var(--border);color:var(--text-secondary);white-space:nowrap}
.llm-usage-table tr:last-child td{border-bottom:none}
.llm-usage-table .num{text-align:right;font-variant-numeric:tabular-nums}
.llm-usage-table .task{color:var(--text);font-weight:500}
.llm-usage-table .est{color:var(--accent);font-weight:700}
.llm-usage-table .err{color:var(--danger)}
.llm-usage-table .provider{color:var(--text-muted);font-size:0.7rem}
.llm-usage-fallbacks{font-size:0.76rem;color:var(--text-muted);display:flex;flex-wrap:wrap;gap:0.4rem;align-items:center}
.llm-usage-fallbacks .pill{background:var(--surface-raised);padding:0.2rem 0.5rem;border-radius:999px;color:var(--text-secondary);font-family:var(--font-mono);font-size:0.7rem}
.llm-usage-empty{padding:1.5rem;text-align:center;color:var(--text-muted)}
@media(max-width:768px){.llm-usage-table{font-size:0.7rem}.llm-usage-table th,.llm-usage-table td{padding:0.4rem 0.45rem}}
`

const inject = createCSSInjector(CSS)

function fmtNum(n) {
  if (!n) return '0'
  if (n >= 1_000_000) return (n / 1_000_000).toFixed(2) + 'M'
  if (n >= 1000) return (n / 1000).toFixed(1) + 'k'
  return String(n)
}

function fmtMs(ms) {
  if (!ms) return '0'
  if (ms < 1000) return `${Math.round(ms)}`
  return `${(ms / 1000).toFixed(1)}s`
}

function fmtUsd(n) {
  if (!n) return '$0'
  if (n >= 100) return `$${n.toFixed(0)}`
  if (n >= 1) return `$${n.toFixed(2)}`
  if (n >= 0.01) return `$${n.toFixed(4)}`
  if (n >= 0.0001) return `$${n.toFixed(5)}`
  return `$${n.toFixed(7)}`
}

function fmtDuration(seconds) {
  if (!seconds || seconds < 60) return `${Math.round(seconds || 0)}s`
  if (seconds < 3600) return `${Math.round(seconds / 60)}m`
  if (seconds < 86400) return `${(seconds / 3600).toFixed(1)}h`
  return `${(seconds / 86400).toFixed(1)}d`
}

export default function LlmUsageModal({ onClose }) {
  inject()
  const [data, setData] = useState(null)
  const [err, setErr] = useState(null)
  const [loading, setLoading] = useState(false)
  const [view, setView] = useState('global')

  const load = useCallback(async () => {
    setLoading(true)
    setErr(null)
    try {
      const res = await api.get('/admin/llm-usage')
      setData(res.data)
    } catch (e) {
      const status = e?.response?.status
      setErr(status === 403 ? 'Admin only — your email is not on ADMIN_EMAIL_WHITELIST.' : 'Failed to load usage data.')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    load()
  }, [load])

  const reset = async () => {
    try {
      await api.post('/admin/llm-usage/reset')
      load()
    } catch {
      // ignore — reload will surface any auth issue
    }
  }

  const snapshot = data?.[view === 'global' ? 'global' : 'by_user']
  const rows = snapshot?.rows || []
  const totalUsd = snapshot?.total_est_usd || 0
  const uptime = data?.global?.uptime_seconds || 0
  const totalCalls = rows.reduce((acc, r) => acc + r.calls, 0)
  const totalIn = rows.reduce((acc, r) => acc + r.prompt_tokens, 0)
  const totalOut = rows.reduce((acc, r) => acc + r.output_tokens, 0)
  const fallbacks = data?.global?.fallbacks || {}

  return (
    <BaseModal onClose={onClose} title="LLM usage" maxWidth="1040px">
      <div className="llm-usage">
        <div className="llm-usage-actions">
          <div className="llm-usage-tabs">
            <button className={`llm-usage-tab ${view === 'global' ? 'active' : ''}`} onClick={() => setView('global')}>Global</button>
            <button className={`llm-usage-tab ${view === 'by_user' ? 'active' : ''}`} onClick={() => setView('by_user')}>By user</button>
          </div>
          <div className="llm-usage-spacer" />
          <button className="llm-usage-btn" onClick={load} disabled={loading} title="Refresh now">
            <RefreshCw size={13} /> Refresh
          </button>
          <button className="llm-usage-btn" onClick={reset} title="Zero counters">
            <Trash2 size={13} /> Reset
          </button>
        </div>

        {err && <ErrorState>{err}</ErrorState>}
        {loading && !data && <LoadingState>Loading usage…</LoadingState>}

        {data && !err && (
          <>
            <div className="llm-usage-totals">
              <div className="llm-usage-card">
                <div className="lbl">Est. spend</div>
                <div className="val">{fmtUsd(totalUsd)}</div>
                <div className="sub">since process start</div>
              </div>
              <div className="llm-usage-card">
                <div className="lbl">Calls</div>
                <div className="val">{fmtNum(totalCalls)}</div>
              </div>
              <div className="llm-usage-card">
                <div className="lbl">Tokens in</div>
                <div className="val">{fmtNum(totalIn)}</div>
              </div>
              <div className="llm-usage-card">
                <div className="lbl">Tokens out</div>
                <div className="val">{fmtNum(totalOut)}</div>
              </div>
              <div className="llm-usage-card">
                <div className="lbl">Uptime</div>
                <div className="val">{fmtDuration(uptime)}</div>
              </div>
            </div>

            <div className="llm-usage-table-wrap">
              <table className="llm-usage-table">
                <thead>
                  <tr>
                    {view === 'by_user' && <th>User</th>}
                    <th>Task</th>
                    <th>Model</th>
                    <th className="num">Calls</th>
                    <th className="num">In</th>
                    <th className="num">Out</th>
                    <th className="num">Cached</th>
                    <th className="num">Think</th>
                    <th className="num">Avg ms</th>
                    <th className="num">Errors</th>
                    <th className="num">Est $</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.length === 0 ? (
                    <tr>
                      <td colSpan={view === 'by_user' ? 11 : 10} className="llm-usage-empty">
                        {view === 'by_user' ? 'No per-user usage yet. (User_id plumbing pending in call sites.)' : 'No usage yet.'}
                      </td>
                    </tr>
                  ) : rows.map((r, i) => (
                    <tr key={i}>
                      {view === 'by_user' && <td className="task">{r.user_id?.slice(0, 8)}…</td>}
                      <td className="task">{r.task}</td>
                      <td>
                        {r.model}
                        <br />
                        <span className="provider">{r.provider}</span>
                      </td>
                      <td className="num">{r.calls}</td>
                      <td className="num">{fmtNum(r.prompt_tokens)}</td>
                      <td className="num">{fmtNum(r.output_tokens)}</td>
                      <td className="num">{fmtNum(r.cached_tokens)}</td>
                      <td className="num">{fmtNum(r.reasoning_tokens)}</td>
                      <td className="num">{fmtMs(r.ms_avg)}</td>
                      <td className={r.errors ? 'num err' : 'num'}>{r.errors}</td>
                      <td className="num est">{fmtUsd(r.est_usd)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {Object.keys(fallbacks).length > 0 && (
              <div className="llm-usage-fallbacks">
                <span>Fallbacks:</span>
                {Object.entries(fallbacks).map(([k, v]) => (
                  <span key={k} className="pill">{k} × {v}</span>
                ))}
              </div>
            )}
          </>
        )}
      </div>
    </BaseModal>
  )
}
