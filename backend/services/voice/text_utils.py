import re

_SPOKEN_STREAM_BLOCK_RE = re.compile(r'<\s*spoken\b[^>]*>(.*?)(?:<\s*/\s*spoken\s*>|$)', re.DOTALL | re.IGNORECASE)
_SPOKEN_COMPLETE_BLOCK_RE = re.compile(r'<\s*spoken\b[^>]*>(.*?)<\s*/\s*spoken\s*>', re.DOTALL | re.IGNORECASE)
_SPOKEN_TAG_RE = re.compile(r'<\s*/?\s*spoken\b[^>]*>', re.IGNORECASE)
_PARA_RE = re.compile(r'~[^~\n]+~')
PROXIMITY_RE = re.compile(r'¦\s*\d+\s*(?:\.\s*\d+)?\s*¦')
PROXIMITY_VALUE_RE = re.compile(r'¦\s*(\d+(?:\s*\.\s*\d+)?)\s*¦')
_SPACED_PROXIMITY_RE = re.compile(r'¦\s*(\d+)\s*(?:\.\s*(\d+))?\s*¦')
_TTS_PARA_RE = re.compile(r'~[^~]+~')
_VOICE_SENTENCE_BOUNDARY_RE = re.compile(r'(?<![A-Z]\.)(?<!\d)(?<=[.!?])(?:\s+|$)')
_TTS_SENTENCE_SPLIT_RE = re.compile(r'(?<![A-Z]\.)(?<!\d)(?<=[.!?])\s+')
_TTS_MARKUP_SPLIT_RE = re.compile(f'({_TTS_PARA_RE.pattern}|{PROXIMITY_RE.pattern})')
_TABLE_SEPARATOR_RE = re.compile(r'^\s*\|[\s\-:|]+\|\s*$', re.MULTILINE)
_TABLE_ROW_RE = re.compile(r'^\s*\|[^\n|]+\|[^\n|]+\|.*$', re.MULTILINE)
_TABLE_BLOCK_RE = re.compile(r'(?:^[ \t]*\|[^\n]+\|[ \t]*\n?){2,}', re.MULTILINE)
_CODE_BLOCK_RE = re.compile(r'```[\s\S]*?```', re.MULTILINE)
_IMG_REF_RE = re.compile(r'!\[[^\]]*\]\([^)]*\)')
_TRAILING_PARTIAL_PROXIMITY_RE = re.compile(r'¦\s*\d*\s*(?:\.\s*\d*)?\s*$')
_LEADING_PROXIMITY_TAIL_RE = re.compile(r'^\s*(?:\d+\s*)?(?:\.\s*\d+)?\s*¦')
_TTS_TRANSLITERATION = str.maketrans({
    '\u2014': ', ', '\u2013': '-', '\u2018': "'", '\u2019': "'", '\u201c': '"', '\u201d': '"',
    '\u2026': '...', '\u00a0': ' ', '\u00b5': '\u03bc',
})
_TTS_SPOKEN_SYMBOLS = frozenset('\u03bc\u00b0\u00a3\u20ac\u00b2')

def strip_visual_markdown(text: str) -> str:
    text = text or ""
    text = _CODE_BLOCK_RE.sub('', text)
    text = _TABLE_SEPARATOR_RE.sub('', text)
    text = _TABLE_ROW_RE.sub('', text)
    text = _IMG_REF_RE.sub('', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text

def _drop_trailing_partial_para(text: str) -> str:
    text = text or ""
    if text.count("~") % 2 == 0:
        return text
    idx = text.rfind("~")
    return text[:idx] if idx >= 0 else text

def _extract_visuals(text: str) -> list[str]:
    visuals = []
    for m in _CODE_BLOCK_RE.finditer(text or ""):
        visuals.append(m.group(0))
    for m in _TABLE_BLOCK_RE.finditer(text or ""):
        visuals.append(m.group(0))
    return visuals

def strip_spoken_tags(text: str) -> str:
    return _SPOKEN_TAG_RE.sub('', text or '')

def normalize_voice_markup(text: str) -> str:
    text = text or ""
    text = _SPACED_PROXIMITY_RE.sub(lambda m: f"¦{m.group(1)}{'.' + m.group(2) if m.group(2) else ''}¦", text)
    text = re.sub(r'<\s*/\s*spoken\s*>\s*<\s*spoken\b[^>]*>', '\n\n', text, flags=re.IGNORECASE)
    text = re.sub(r'(<\s*spoken\b[^>]*>)\s*(<\s*spoken\b[^>]*>)', r'\1', text, flags=re.IGNORECASE)
    text = re.sub(r'(<\s*/\s*spoken\s*>)\s*(<\s*/\s*spoken\s*>)', r'\1', text, flags=re.IGNORECASE)
    text = re.sub(r'¦\s*\d+\s*(?:\.\s*\d+)?\s*¦\s*(?=<\s*/\s*spoken\s*>|$)', ' ', text, flags=re.IGNORECASE)
    return text

def strip_voice_tags(text: str) -> str:
    text = normalize_voice_markup(text)
    text = strip_spoken_tags(text)
    text = _PARA_RE.sub('', text)
    text = PROXIMITY_RE.sub('', text)
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r'\n{3,}', '\n\n', text).strip()
    return text

def extract_unspoken_text(text: str, normalized: bool = False) -> str:
    text = (text or "") if normalized else normalize_voice_markup(text)
    if not _SPOKEN_TAG_RE.search(text or ''):
        return ""
    rescued = []
    for match in _SPOKEN_COMPLETE_BLOCK_RE.finditer(text or ''):
        rescued.extend(_extract_visuals(match.group(1)))
    text = _SPOKEN_COMPLETE_BLOCK_RE.sub('', text or '')
    text = re.sub(r'<\s*spoken\b[^>]*>.*$', '', text or '', flags=re.DOTALL | re.IGNORECASE)
    outside = strip_spoken_tags(text).strip()
    if rescued:
        rescued_text = "\n\n".join(v.strip() for v in rescued if v.strip())
        return (outside + "\n\n" + rescued_text).strip() if outside else rescued_text
    return outside

def extract_spoken_stream_text(raw: str, normalized: bool = False) -> str:
    raw = (raw or "") if normalized else normalize_voice_markup(raw)
    if not raw:
        return ""
    segments = []
    for match in _SPOKEN_STREAM_BLOCK_RE.finditer(raw):
        clean = strip_visual_markdown(strip_spoken_tags(match.group(1))).strip()
        if clean:
            segments.append(clean)
    if not segments:
        return strip_visual_markdown(raw).strip()
    return " ".join(segments)

def split_spoken_visible(raw: str) -> tuple[str, str]:
    raw = normalize_voice_markup(raw)
    if not raw:
        return "", ""
    segments = []
    for match in _SPOKEN_STREAM_BLOCK_RE.finditer(raw):
        clean = strip_visual_markdown(strip_spoken_tags(match.group(1))).strip()
        if clean:
            segments.append(clean)
    visible = strip_voice_tags(raw)
    if not segments:
        return strip_visual_markdown(raw).strip(), visible
    return "\n\n".join(segments), visible

def strip_stray_markup(text: str) -> str:
    text = strip_spoken_tags(text)
    text = PROXIMITY_RE.sub(' ', text)
    text = _TRAILING_PARTIAL_PROXIMITY_RE.sub(' ', text)
    text = _LEADING_PROXIMITY_TAIL_RE.sub(' ', text)
    text = text.translate(_TTS_TRANSLITERATION)
    text = ''.join(
        ch for ch in text
        if (ch.isascii() and (ord(ch) >= 32 or ch == '\n')) or ch in _TTS_SPOKEN_SYMBOLS
    )
    text = _drop_trailing_partial_para(text)
    text = re.sub(r'\*\*|~~', ' ', text)
    text = re.sub(r'\s*\*\s*|\s*~\s*', ' ', text)
    text = re.sub(r'\s+', ' ', text).strip()
    return text

def safe_voice_markup_prefix(text: str) -> str:
    text = text or ""
    text = _TRAILING_PARTIAL_PROXIMITY_RE.sub('', text)
    return _drop_trailing_partial_para(text)

def complete_voice_sentence_prefix_len(text: str, force: bool = False) -> int:
    text = safe_voice_markup_prefix(text or "")
    if force:
        return len(text)
    last = 0
    for match in _VOICE_SENTENCE_BOUNDARY_RE.finditer(text):
        last = match.end()
    return last

def extract_complete_spoken_stream_text(raw: str, normalized: bool = False, force: bool = False) -> str:
    spoken = extract_spoken_stream_text(raw, normalized=normalized)
    return spoken[:complete_voice_sentence_prefix_len(spoken, force=force)]

def split_tts_units(text: str, default_proximity: float) -> list[tuple[str, float, list[tuple[str, float]]]]:
    text = normalize_voice_markup(text)
    parts = _TTS_MARKUP_SPLIT_RE.split(text)
    entries = []
    buf = []
    meta_acc = []
    prox = default_proximity

    def flush_buf():
        clean = strip_stray_markup(' '.join(buf).strip())
        if clean:
            entries.append((clean, prox, list(meta_acc)))
        buf.clear()
        meta_acc.clear()

    def append_text_segment(segment: str):
        remainder = segment or ""
        if not buf and remainder.isspace():
            return
        while remainder:
            match = _TTS_SENTENCE_SPLIT_RE.search(remainder)
            if not match:
                buf.append(remainder)
                break
            buf.append(remainder[:match.end()])
            flush_buf()
            remainder = remainder[match.end():]

    for part in parts:
        if not part:
            continue
        if _TTS_PARA_RE.fullmatch(part):
            if buf:
                flush_buf()
            tag = part[1:-1].strip()
            if tag:
                meta_acc.append((tag, prox))
            continue
        match = PROXIMITY_VALUE_RE.fullmatch(part)
        if match:
            if buf:
                flush_buf()
            prox = float(re.sub(r'\s+', '', match.group(1)))
            continue
        append_text_segment(part)

    if buf:
        flush_buf()
    elif meta_acc:
        entries.append(('', prox, list(meta_acc)))

    return entries

def safe_display_prefix(text: str) -> str:
    text = text or ""
    cut = len(text)
    if text.count("¦") % 2 == 1:
        cut = min(cut, text.rfind("¦"))
    if text.count("~") % 2 == 1:
        cut = min(cut, text.rfind("~"))
    last_lt = text.rfind("<")
    if last_lt >= 0 and ">" not in text[last_lt:]:
        cut = min(cut, last_lt)
    return text[:cut]

async def clean_for_display(text: str, vector_svc=None) -> str:
    text = normalize_voice_markup(text or "")
    if vector_svc and text:
        text = await vector_svc.render_paralanguage_emojis(text)
    text = strip_voice_tags(text)
    return re.sub(r'[ \t]+', ' ', text).strip()