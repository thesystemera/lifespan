from pathlib import Path
from fastapi import APIRouter
from fastapi.responses import HTMLResponse

router = APIRouter(prefix="/legal", tags=["legal"])

_LEGAL_DIR = Path(__file__).resolve().parent.parent / "legal"

_DOCUMENTS = {
    "terms": "Terms of Service",
    "privacy": "Privacy Policy",
    "medical-disclaimer": "Medical Disclaimer",
    "cookies": "Cookie Policy",
    "data-handling": "Data Handling & Security",
    "acceptable-use": "Acceptable Use Policy",
}

_HTML_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title} — Lifespan</title>
<style>
  :root {{ --bg: #070b14; --surface: #12192d; --text: #e2e8f0; --text-secondary: #94a3b8; --text-muted: #64748b; --accent: #5eead4; --border: rgba(255,255,255,0.06); --border-visible: rgba(255,255,255,0.10); --radius: 10px; --font-mono: 'JetBrains Mono','Fira Code',monospace; --transition: 0.2s ease; }}
  * {{ box-sizing:border-box;margin:0;padding:0 }}
  body {{ background:var(--bg);color:var(--text);font-family:system-ui,-apple-system,sans-serif;line-height:1.7;min-height:100vh }}
  .page {{ max-width:800px;margin:0 auto;padding:3rem 1.5rem 6rem }}
  .header {{ margin-bottom:2.5rem;padding-bottom:1.5rem;border-bottom:1px solid var(--border) }}
  .header h1 {{ font-size:1.75rem;font-weight:800;letter-spacing:-0.02em;color:var(--text) }}
  .header .updated {{ font-size:0.8rem;color:var(--text-muted);margin-top:0.35rem }}
  .content h2 {{ font-size:1.2rem;font-weight:700;color:var(--text);margin:2.5rem 0 0.75rem;padding-top:1rem;border-top:1px solid var(--border) }}
  .content h2:first-child {{ border-top:none;margin-top:0;padding-top:0 }}
  .content h3 {{ font-size:1.05rem;font-weight:600;color:var(--text-secondary);margin:1.75rem 0 0.5rem }}
  .content p {{ margin:0.75rem 0;color:var(--text-secondary) }}
  .content ul,.content ol {{ margin:0.5rem 0 0.5rem 1.5rem;color:var(--text-secondary) }}
  .content li {{ margin:0.3rem 0 }}
  .content strong {{ color:var(--text);font-weight:600 }}
  .content a {{ color:var(--accent);text-decoration:none }}
  .content a:hover {{ text-decoration:underline }}
  .content code {{ font-family:var(--font-mono);font-size:0.85em;background:var(--surface);padding:0.1em 0.35em;border-radius:4px;color:var(--accent) }}
  .content table {{ width:100%;border-collapse:collapse;margin:1rem 0;font-size:0.9rem }}
  .content th {{ text-align:left;font-weight:600;color:var(--text);padding:0.5rem 0.75rem;background:var(--surface);border:1px solid var(--border);font-size:0.8rem;text-transform:uppercase;letter-spacing:0.04em }}
  .content td {{ padding:0.5rem 0.75rem;border:1px solid var(--border);color:var(--text-secondary);vertical-align:top }}
  .content hr {{ border:none;border-top:1px solid var(--border);margin:2rem 0 }}
  .content blockquote {{ border-left:3px solid var(--accent);margin:1rem 0;padding:0.5rem 1rem;background:var(--surface);border-radius:0 var(--radius) var(--radius) 0;color:var(--text-secondary);font-style:italic }}
  .back-link {{ display:inline-block;margin-top:2rem;color:var(--accent);text-decoration:none;font-size:0.9rem;font-weight:500 }}
  .back-link:hover {{ text-decoration:underline }}
  .nav-links {{ display:flex;flex-wrap:wrap;gap:0.5rem;margin-bottom:2rem }}
  .nav-links a {{ display:inline-block;padding:0.35rem 0.75rem;border:1px solid var(--border-visible);border-radius:var(--radius);color:var(--text-secondary);text-decoration:none;font-size:0.82rem;font-weight:500;transition:all var(--transition) }}
  .nav-links a:hover,.nav-links a.active {{ background:var(--surface);color:var(--text);border-color:var(--accent) }}
  @media(max-width:640px) {{ .page {{ padding:1.5rem 1rem 4rem }} .header h1 {{ font-size:1.4rem }} }}
</style>
</head>
<body>
<div class="page">
  <div class="header"><h1>{title}</h1><p class="updated">Last updated: May 2026</p></div>
  <nav class="nav-links">{nav}</nav>
  <div class="content">{body}</div>
  <a href="/legal" class="back-link">&larr; All legal documents</a>
</div>
</body>
</html>"""

def _markdown_to_html(md: str) -> str:
    lines = md.split("\n")
    out = []
    in_table = False
    in_list = False
    in_blockquote = False
    list_tag = ""

    i = 0
    while i < len(lines):
        line = lines[i]

        if line.startswith("---"):
            out.append("<hr>")
            i += 1
            continue

        stripped = line.strip()
        if not stripped:
            if in_list:
                out.append(f"</{list_tag}>")
                in_list = False
                list_tag = ""
            if in_blockquote:
                out.append("</blockquote>")
                in_blockquote = False
            if in_table:
                out.append("</tbody></table>")
                in_table = False
            i += 1
            continue

        if stripped.startswith("> "):
            if not in_blockquote:
                out.append("<blockquote>")
                in_blockquote = True
            out.append(stripped[2:])
            i += 1
            continue
        elif in_blockquote:
            out.append("</blockquote>")
            in_blockquote = False

        if stripped.startswith("|") and stripped.endswith("|"):
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if i + 1 < len(lines) and lines[i + 1].strip().startswith("|") and "---" in lines[i + 1]:
                out.append('<table><thead><tr>')
                for c in cells:
                    out.append(f'<th>{_inline(c)}</th>')
                out.append('</tr></thead><tbody>')
                in_table = True
                i += 2
                continue
            elif in_table:
                out.append('<tr>')
                for c in cells:
                    out.append(f'<td>{_inline(c)}</td>')
                out.append('</tr>')
                i += 1
                continue

        if in_table and not stripped.startswith("|"):
            out.append("</tbody></table>")
            in_table = False

        if stripped.startswith("# "):
            if in_list:
                out.append(f"</{list_tag}>")
                in_list = False
            i += 1
            continue

        if stripped.startswith("## "):
            if in_list:
                out.append(f"</{list_tag}>")
                in_list = False
            out.append(f'<h2>{_inline(stripped[3:])}</h2>')
            i += 1
            continue

        if stripped.startswith("### "):
            if in_list:
                out.append(f"</{list_tag}>")
                in_list = False
            out.append(f'<h3>{_inline(stripped[4:])}</h3>')
            i += 1
            continue

        if stripped.startswith("**") and stripped.endswith("**") and len(stripped) > 4:
            if in_list:
                out.append(f"</{list_tag}>")
                in_list = False
            out.append(f'<p><strong>{stripped[2:-2]}</strong></p>')
            i += 1
            continue

        is_ul = stripped.startswith("- ") or stripped.startswith("* ")
        is_ol = len(stripped) > 2 and stripped[0].isdigit() and stripped[1:].startswith(". ")

        if is_ul or is_ol:
            tag = "ul" if is_ul else "ol"
            if not in_list:
                out.append(f"<{tag}>")
                in_list = True
                list_tag = tag
            elif list_tag != tag:
                out.append(f"</{list_tag}><{tag}>")
                list_tag = tag
            content = stripped[2:] if is_ul else stripped[stripped.index(". ") + 2:]
            out.append(f"<li>{_inline(content)}</li>")
            i += 1
            continue

        out.append(f"<p>{_inline(stripped)}</p>")
        i += 1

    if in_list:
        out.append(f"</{list_tag}>")
    if in_table:
        out.append("</tbody></table>")
    if in_blockquote:
        out.append("</blockquote>")

    return "\n".join(out)

def _inline(text: str) -> str:
    result = text
    for delim, tag in [("**", "strong"), ("`", "code")]:
        while delim in result:
            start = result.find(delim)
            end = result.find(delim, start + len(delim))
            if end == -1:
                break
            inner = result[start + len(delim):end]
            result = result[:start] + f"<{tag}>{inner}</{tag}>" + result[end + len(delim):]
    return result

def _build_nav(current: str) -> str:
    links = []
    for slug, title in _DOCUMENTS.items():
        if slug == current:
            links.append(f'<a href="/legal/{slug}" class="active">{title}</a>')
        else:
            links.append(f'<a href="/legal/{slug}">{title}</a>')
    return "\n".join(links)

@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse)
async def legal_index():
    links = []
    for slug, title in _DOCUMENTS.items():
        links.append(f'<li><a href="/legal/{slug}">{title}</a></li>')
    html = _HTML_PAGE.format(
        title="Legal Documents",
        nav="",
        body=f"<ul>{''.join(links)}</ul>",
    )
    return html

def _read_doc(slug: str) -> str | None:
    path = _LEGAL_DIR / f"{slug}.md"
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8")

@router.get("/{slug}", response_class=HTMLResponse)
async def legal_doc(slug: str, raw: bool = False):
    if slug not in _DOCUMENTS:
        return HTMLResponse("<h1>Not Found</h1>", status_code=404)
    md = _read_doc(slug)
    if md is None:
        return HTMLResponse("<h1>Not Found</h1>", status_code=404)
    if raw:
        from fastapi.responses import PlainTextResponse
        return PlainTextResponse(md, media_type="text/markdown")
    body = _markdown_to_html(md)
    html = _HTML_PAGE.format(
        title=_DOCUMENTS[slug],
        nav=_build_nav(slug),
        body=body,
    )
    return html