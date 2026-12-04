import { useState, useEffect } from 'react'
import PageShell from '../components/PageShell'
import MarkdownRenderer from '../design-language/MarkdownRenderer'
import api from '../services/api'
import { createCSSInjector } from '../design-language/theme'
import { DURATION, EASING, initMotion } from '../design-language/motion'

const DOCS = [
  { slug: 'terms', title: 'Terms of Service' },
  { slug: 'privacy', title: 'Privacy Policy' },
  { slug: 'medical-disclaimer', title: 'Medical Disclaimer' },
  { slug: 'cookies', title: 'Cookie Policy' },
  { slug: 'data-handling', title: 'Data Handling & Security' },
  { slug: 'acceptable-use', title: 'Acceptable Use Policy' },
]

const CSS = `
.about-tabs{display:flex;flex-wrap:wrap;gap:.35rem;margin-bottom:1.5rem}
.about-tab{display:inline-flex;align-items:center;gap:.3rem;background:rgba(18,25,45,.5);border:1px solid var(--border);border-radius:var(--radius-sm);padding:.35rem .7rem;font-size:.8rem;color:var(--text-muted);cursor:pointer;transition:all ${DURATION.quick}ms ${EASING.easeOut};font-family:inherit}
.about-tab:hover{border-color:var(--accent);color:var(--text)}
.about-tab.active{background:rgba(94,234,212,.1);border-color:var(--accent);color:var(--accent);font-weight:600}
.about-doc{color:var(--text-secondary);line-height:1.7;font-size:0.9rem;max-width:780px}
.about-doc h1{font-size:1.5rem;font-weight:800;color:var(--text);margin:0 0 0.5rem}
.about-doc h2{font-size:1.15rem;font-weight:700;color:var(--text);margin:2.2rem 0 0.6rem;padding-top:1.2rem;border-top:1px solid var(--border)}
.about-doc h2:first-of-type{border-top:none;margin-top:0;padding-top:0}
.about-doc h3{font-size:1rem;font-weight:600;color:var(--text);margin:1.5rem 0 0.4rem}
.about-doc p{margin:0.6rem 0}
.about-doc ul,.about-doc ol{margin:0.4rem 0 0.4rem 1.5rem}
.about-doc li{margin:0.25rem 0}
.about-doc strong{color:var(--text);font-weight:600}
.about-doc table{width:100%;border-collapse:collapse;margin:0.75rem 0;font-size:0.82rem}
.about-doc th{text-align:left;font-weight:600;color:var(--text);padding:0.4rem 0.6rem;background:var(--surface);border:1px solid var(--border);font-size:0.75rem;text-transform:uppercase;letter-spacing:0.04em}
.about-doc td{padding:0.4rem 0.6rem;border:1px solid var(--border);vertical-align:top}
.about-doc blockquote{border-left:3px solid var(--accent);margin:0.75rem 0;padding:0.5rem 1rem;background:var(--surface);border-radius:0 var(--radius) var(--radius) 0;font-style:italic}
.about-doc hr{border:none;border-top:1px solid var(--border);margin:1.5rem 0}
.about-doc code{font-family:var(--font-mono);font-size:0.85em;background:var(--surface);padding:0.1em 0.3em;border-radius:3px;color:var(--accent)}
.about-empty{text-align:center;padding:3rem 0;color:var(--text-muted)}
.about-error{color:var(--danger);text-align:center;padding:2rem 0}
`

const inject = createCSSInjector(CSS)


export default function About({ embedded }) {
  inject()
  initMotion()
  const [active, setActive] = useState('terms')
  const [md, setMd] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(false)
  const [reloadKey, setReloadKey] = useState(0)

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setError(false)
    api.get(`/legal/${active}?raw=true`, {
      responseType: 'text',
      headers: { Accept: 'text/markdown' },
    })
      .then((res) => {
        if (!cancelled) {
          setMd(res.data)
          setLoading(false)
        }
      })
      .catch(() => {
        if (!cancelled) {
          setError(true)
          setLoading(false)
        }
      })
    return () => { cancelled = true }
  }, [active, reloadKey])

  const content = (
    <div className="about-page">
      <h1 style={{fontSize:'1.75rem',fontWeight:800,letterSpacing:'-0.02em',color:'var(--text)',margin:'0 0 0.25rem'}}>About & Legal</h1>
      <p style={{fontSize:'0.9rem',color:'var(--text-muted)',margin:'0 0 1.5rem'}}>Policies, terms, and important information about Lifespan</p>

      <div className="about-tabs">
        {DOCS.map((doc) => (
          <button
            key={doc.slug}
            className={`about-tab${doc.slug === active ? ' active' : ''}`}
            onClick={() => setActive(doc.slug)}
          >
            {doc.title}
          </button>
        ))}
      </div>

      <div className="about-doc">
        {loading && <p className="about-empty">Loading...</p>}
        {error && <p className="about-error">Failed to load document. <button type="button" className="btn-secondary btn-small" onClick={() => setReloadKey((k) => k + 1)} style={{marginLeft:'0.5rem'}}>Retry</button></p>}
        {!loading && !error && md && <MarkdownRenderer content={md} />}
      </div>
    </div>
  )

  return <PageShell embedded={embedded} pageClass="about">{content}</PageShell>
}
