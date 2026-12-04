import asyncio
import io
import os
import re
import threading
from dataclasses import dataclass

import easyocr
import fitz
import numpy as np
from PIL import Image, ImageDraw

from core.config import get_settings
from services import logger

settings = get_settings()

_reader = None
_reader_lock = threading.Lock()

_OCR_MIN_CONFIDENCE = 0.3
_REDACTED = "[redacted]"
_EMAIL_REDACTED = "[email redacted]"

_IDENTIFIER_PATTERNS = (
    re.compile(
        r"(?i:\b(?:d\.?\s?o\.?\s?b\b\.?|date\s+of\s+birth|birth\s*date|born))\s*[:\-]?\s*"
        r"(?P<value>\d{1,2}[/\-. ]\d{1,2}[/\-. ]\d{2,4}|\d{4}-\d{1,2}-\d{1,2}"
        r"|\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]{3,9}\.?,?\s+\d{2,4})"
    ),
    re.compile(
        r"(?i:\b(?:nhs|chi|mrn)\b(?:\s*(?:no|number|num|#))?"
        r"|\b(?:hospital|patient|medical\s+record|case)\s*(?:no|number|num|id|#))"
        r"\.?\s*[:#\-]?\s*(?P<value>[A-Z]{0,3}\d[\d \-]{3,}\d)"
    ),
    re.compile(r"(?<![\d\-])(?P<value>\d{3}[ \-]\d{3}[ \-]\d{4})(?![\d\-])"),
)

class RedactionFailed(RuntimeError):
    pass

@dataclass(frozen=True)
class RedactionProfile:
    full_name: str | None = None
    email: str | None = None

def _get_reader():
    global _reader
    if _reader is not None:
        return _reader
    with _reader_lock:
        if _reader is not None:
            return _reader
        logger.redaction("Initializing EasyOCR reader (gpu=%s)...", settings.DOCUMENT_REDACTION_OCR_GPU)
        _reader = easyocr.Reader(["en"], gpu=settings.DOCUMENT_REDACTION_OCR_GPU)
        logger.redaction("EasyOCR reader ready")
        return _reader

def _whole_word(term: str) -> str:
    return rf"(?<!\w){re.escape(term)}(?!\w)"

def _name_parts(full_name: str | None) -> list[str]:
    return [part for part in (full_name or "").split() if len(part) > 1]

def _identity_terms(profile: RedactionProfile) -> list[str]:
    terms = []
    if profile.full_name and profile.full_name.strip():
        terms.append(profile.full_name.strip())
        terms.extend(_name_parts(profile.full_name))
    if profile.email and profile.email.strip():
        terms.append(profile.email.strip())
    return list(dict.fromkeys(terms))

def _identity_patterns(profile: RedactionProfile) -> list[re.Pattern]:
    return [re.compile(_whole_word(term), re.IGNORECASE) for term in _identity_terms(profile)]

def _text_substitutions(profile: RedactionProfile, replacement: str) -> list[tuple[re.Pattern, str]]:
    subs: list[tuple[re.Pattern, str]] = []
    full_name = (profile.full_name or "").strip()
    if full_name:
        repl_parts = replacement.split()
        repl_first = repl_parts[0] if repl_parts else replacement
        repl_last = repl_parts[-1] if len(repl_parts) > 1 else repl_first
        subs.append((re.compile(_whole_word(full_name), re.IGNORECASE), replacement))
        parts = _name_parts(full_name)
        for index, part in enumerate(parts):
            if index == 0:
                repl = repl_first
            elif index == len(parts) - 1:
                repl = repl_last
            else:
                repl = _REDACTED
            subs.append((re.compile(_whole_word(part), re.IGNORECASE), repl))
    if profile.email and profile.email.strip():
        subs.append((re.compile(_whole_word(profile.email.strip()), re.IGNORECASE), _EMAIL_REDACTED))
    return subs

def _mask_value(match: re.Match) -> str:
    whole = match.group(0)
    start = match.start("value") - match.start()
    end = match.end("value") - match.start()
    return whole[:start] + _REDACTED + whole[end:]

def redact_text(text: str, profile: RedactionProfile, replacement: str) -> tuple[str, int]:
    if not text:
        return text, 0
    total = 0
    for pattern, repl in _text_substitutions(profile, replacement):
        text, n = pattern.subn(repl, text)
        total += n
    for pattern in _IDENTIFIER_PATTERNS:
        text, n = pattern.subn(_mask_value, text)
        total += n
    if total:
        logger.redaction("Redacted %d identifiers in text", total)
    return text, total

def _sensitive_spans(text: str, identity: list[re.Pattern]) -> list[tuple[int, int]]:
    spans = [match.span() for pattern in identity for match in pattern.finditer(text)]
    spans.extend(match.span("value") for pattern in _IDENTIFIER_PATTERNS for match in pattern.finditer(text))
    return spans

Box = tuple[float, float, float, float]

def _group_lines(tokens: list[tuple[Box, str]]) -> list[list[tuple[Box, str]]]:
    lines: list[list[tuple[Box, str]]] = []
    for box, text in sorted(tokens, key=lambda token: ((token[0][1] + token[0][3]) / 2, token[0][0])):
        center = (box[1] + box[3]) / 2
        if lines:
            ref = lines[-1][0][0]
            if abs(center - (ref[1] + ref[3]) / 2) <= max(ref[3] - ref[1], box[3] - box[1]) / 2:
                lines[-1].append((box, text))
                continue
        lines.append([(box, text)])
    return [sorted(line, key=lambda token: token[0][0]) for line in lines]

def _redaction_boxes(tokens: list[tuple[Box, str]], identity: list[re.Pattern]) -> list[Box]:
    hits: list[Box] = []
    for line in _group_lines(tokens):
        offsets = []
        cursor = 0
        for _box, text in line:
            offsets.append((cursor, cursor + len(text)))
            cursor += len(text) + 1
        spans = _sensitive_spans(" ".join(text for _box, text in line), identity)
        if not spans:
            continue
        for (start, end), (box, _text) in zip(offsets, line):
            if any(span_start < end and span_end > start for span_start, span_end in spans):
                hits.append(box)
    return hits

def _ocr_tokens(img: Image.Image, scale_x: float = 1.0, scale_y: float = 1.0) -> list[tuple[Box, str]]:
    tokens = []
    for bbox, text, conf in _get_reader().readtext(np.array(img)):
        if conf < _OCR_MIN_CONFIDENCE or not text:
            continue
        xs = [p[0] for p in bbox]
        ys = [p[1] for p in bbox]
        tokens.append(((min(xs) * scale_x, min(ys) * scale_y, max(xs) * scale_x, max(ys) * scale_y), text))
    return tokens

def _save_diagnostic(user_id: str, doc_id: str, suffix: str, data: bytes):
    base = settings.LOCAL_UPLOAD_DIR
    dest = os.path.join(base, str(user_id), f"{doc_id}.redacted.{suffix}")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, "wb") as f:
        f.write(data)
    logger.redaction("Diagnostic saved: %s", dest)

def _redact_image_bytes(image_bytes: bytes, identity: list[re.Pattern]) -> tuple[bytes, int]:
    img = Image.open(io.BytesIO(image_bytes))
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")

    boxes = _redaction_boxes(_ocr_tokens(img), identity)
    draw = ImageDraw.Draw(img)
    for x1, y1, x2, y2 in boxes:
        draw.rectangle([max(0, x1 - 4), max(0, y1 - 4), x2 + 4, y2 + 4], fill="black")
    if boxes:
        logger.redaction("Redacted %d regions in image", len(boxes))

    output = io.BytesIO()
    img.save(output, format="JPEG", quality=92)
    return output.getvalue(), len(boxes)

def _redact_pdf_bytes(pdf_bytes: bytes, identity: list[re.Pattern]) -> tuple[bytes, int]:
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        total_redacted = 0
        for page in doc:
            words = [((w[0], w[1], w[2], w[3]), w[4]) for w in page.get_text("words")]
            rects = [fitz.Rect(*box) for box in _redaction_boxes(words, identity)]

            pix = page.get_pixmap(dpi=200)
            img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            scale_x = page.rect.width / pix.width
            scale_y = page.rect.height / pix.height
            ocr_boxes = _redaction_boxes(_ocr_tokens(img, scale_x, scale_y), identity)
            rects.extend(fitz.Rect(*box) * page.derotation_matrix for box in ocr_boxes)

            for rect in rects:
                page.add_redact_annot(fitz.Rect(rect.x0 - 2, rect.y0 - 2, rect.x1 + 2, rect.y1 + 2), fill=(0, 0, 0))
            if rects:
                page.apply_redactions()
                total_redacted += len(rects)

        if total_redacted:
            logger.redaction("Redacted %d regions across PDF pages", total_redacted)

        output = io.BytesIO()
        doc.save(output, garbage=3, deflate=True)
        return output.getvalue(), total_redacted
    finally:
        doc.close()

_REDACTION_ERRORS = (OSError, ValueError, RuntimeError, Image.DecompressionBombError)

async def redact_document(
    text: str | None,
    images: list[tuple[bytes, str]],
    pdfs: list[tuple[bytes, str]],
    profile: RedactionProfile,
    *,
    replacement: str,
    user_id: str = "",
    doc_id: str = "",
) -> tuple[str | None, list[tuple[bytes, str]], list[tuple[bytes, str]], dict[str, int]]:
    stats = {"text": 0, "images": 0, "pdfs": 0}
    identity = _identity_patterns(profile)
    save_diag = settings.DOCUMENT_REDACTION_SAVE_DIAGNOSTIC and user_id and doc_id

    if text:
        text, stats["text"] = await asyncio.to_thread(redact_text, text, profile, replacement)
        if save_diag:
            await asyncio.to_thread(_save_diagnostic, user_id, doc_id, "txt", text.encode("utf-8"))

    redacted_images = []
    for data, _mime in images:
        try:
            new_data, count = await asyncio.to_thread(_redact_image_bytes, data, identity)
        except _REDACTION_ERRORS as exc:
            logger.exception("Image redaction failed for doc=%s", doc_id)
            raise RedactionFailed(f"Image redaction failed: {exc}") from exc
        redacted_images.append((new_data, "image/jpeg"))
        stats["images"] += count
        if save_diag:
            await asyncio.to_thread(_save_diagnostic, user_id, doc_id, "jpg", new_data)

    redacted_pdfs = []
    for data, mime in pdfs:
        try:
            new_data, count = await asyncio.to_thread(_redact_pdf_bytes, data, identity)
        except _REDACTION_ERRORS as exc:
            logger.exception("PDF redaction failed for doc=%s", doc_id)
            raise RedactionFailed(f"PDF redaction failed: {exc}") from exc
        redacted_pdfs.append((new_data, mime))
        stats["pdfs"] += count
        if save_diag:
            await asyncio.to_thread(_save_diagnostic, user_id, doc_id, "pdf", new_data)

    logger.redaction(
        "Redaction complete — text: %d, images: %d, pdfs: %d",
        stats["text"], stats["images"], stats["pdfs"],
    )
    return text, redacted_images, redacted_pdfs, stats
