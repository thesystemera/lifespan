import asyncio
import io
import os
import re
import threading

import easyocr
import fitz
import numpy as np
from PIL import Image, ImageDraw

from core.config import get_settings
from services import logger

settings = get_settings()

_reader = None
_reader_lock = threading.Lock()

def _get_reader():
    global _reader
    if _reader is not None:
        return _reader
    with _reader_lock:
        if _reader is not None:
            return _reader
        logger.redaction("Initializing EasyOCR reader (GPU)...")
        _reader = easyocr.Reader(["en"], gpu=True)
        logger.redaction("EasyOCR reader ready")
        return _reader

def _name_parts(user_name: str) -> list[str]:
    if not user_name:
        return []
    return [p.lower() for p in user_name.split() if len(p) > 1]

def _matches_name(text: str, name_parts: list[str]) -> bool:
    text_lower = text.lower()
    return any(part in text_lower for part in name_parts)

def _save_diagnostic(user_id: str, doc_id: str, suffix: str, data: bytes):
    base = settings.LOCAL_UPLOAD_DIR
    dest = os.path.join(base, str(user_id), f"{doc_id}.redacted.{suffix}")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, "wb") as f:
        f.write(data)
    logger.redaction("Diagnostic saved: %s", dest)

def _redact_text(text: str, user_name: str, replacement: str) -> str:
    if not text or not user_name:
        return text

    parts = [p for p in user_name.split() if len(p) > 1]
    repl_parts = replacement.split()
    repl_first = repl_parts[0] if repl_parts else replacement
    repl_last = repl_parts[-1] if len(repl_parts) > 1 else repl_first

    result = re.sub(re.escape(user_name), replacement, text, flags=re.IGNORECASE)
    if len(parts) >= 2:
        result = re.sub(re.escape(parts[0]), repl_first, result, flags=re.IGNORECASE)
        result = re.sub(re.escape(parts[-1]), repl_last, result, flags=re.IGNORECASE)
    elif len(parts) == 1:
        result = re.sub(re.escape(parts[0]), repl_first, result, flags=re.IGNORECASE)
    return result

def _redact_image_bytes(image_bytes: bytes, name_parts: list[str]) -> bytes:
    reader = _get_reader()

    img = Image.open(io.BytesIO(image_bytes))
    if img.mode in ("RGBA", "P", "LA"):
        img = img.convert("RGB")

    img_array = np.array(img)
    results = reader.readtext(img_array)

    draw = ImageDraw.Draw(img)
    redacted = 0
    for bbox, text, conf in results:
        if conf < 0.3:
            continue
        if _matches_name(text, name_parts):
            x1 = max(0, min(p[0] for p in bbox) - 4)
            y1 = max(0, min(p[1] for p in bbox) - 4)
            x2 = max(p[0] for p in bbox) + 4
            y2 = max(p[1] for p in bbox) + 4
            draw.rectangle([x1, y1, x2, y2], fill="black")
            redacted += 1

    if redacted:
        logger.redaction("Redacted name %d times in image", redacted)

    output = io.BytesIO()
    img.save(output, format="JPEG", quality=92)
    return output.getvalue()

def _redact_pdf_bytes(pdf_bytes: bytes, name_parts: list[str]) -> bytes:
    reader = _get_reader()

    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        total_redacted = 0
        for page in doc:
            pix = page.get_pixmap(dpi=200)
            img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            img_array = np.array(img)

            results = reader.readtext(img_array)

            scale_x = page.rect.width / pix.width
            scale_y = page.rect.height / pix.height

            for bbox, text, conf in results:
                if conf < 0.3:
                    continue
                if _matches_name(text, name_parts):
                    x1 = min(p[0] for p in bbox) * scale_x - 2
                    y1 = min(p[1] for p in bbox) * scale_y - 2
                    x2 = max(p[0] for p in bbox) * scale_x + 2
                    y2 = max(p[1] for p in bbox) * scale_y + 2
                    page.draw_rect(fitz.Rect(x1, y1, x2, y2), fill=(0, 0, 0), color=None)
                    total_redacted += 1

        if total_redacted:
            logger.redaction("Redacted name %d times across PDF pages", total_redacted)

        output = io.BytesIO()
        doc.save(output)
        return output.getvalue()
    finally:
        doc.close()

async def redact_document(
    text: str | None,
    images: list[tuple[bytes, str]],
    pdfs: list[tuple[bytes, str]],
    user_name: str,
    replacement: str = "John Doe",
    user_id: str = "",
    doc_id: str = "",
) -> tuple[str | None, list[tuple[bytes, str]], list[tuple[bytes, str]]]:
    name_parts = _name_parts(user_name)
    if not name_parts:
        logger.warning("Redaction skipped — empty user name")
        return text, images, pdfs

    save_diag = settings.DOCUMENT_REDACTION_SAVE_DIAGNOSTIC and user_id and doc_id

    if text:
        text = _redact_text(text, user_name, replacement)
        if save_diag:
            await asyncio.to_thread(_save_diagnostic, user_id, doc_id, "txt", text.encode("utf-8"))

    if images:
        redacted = []
        for data, mime in images:
            try:
                new_data = await asyncio.to_thread(_redact_image_bytes, data, name_parts)
                redacted.append((new_data, "image/jpeg"))
                if save_diag:
                    await asyncio.to_thread(_save_diagnostic, user_id, doc_id, "jpg", new_data)
            except (OSError, ValueError, RuntimeError):
                logger.exception("Image redaction failed, using original")
                redacted.append((data, mime))
        images = redacted

    if pdfs:
        redacted = []
        for data, mime in pdfs:
            try:
                new_data = await asyncio.to_thread(_redact_pdf_bytes, data, name_parts)
                redacted.append((new_data, mime))
                if save_diag:
                    await asyncio.to_thread(_save_diagnostic, user_id, doc_id, "pdf", new_data)
            except (OSError, ValueError, RuntimeError):
                logger.exception("PDF redaction failed, using original")
                redacted.append((data, mime))
        pdfs = redacted

    return text, images, pdfs