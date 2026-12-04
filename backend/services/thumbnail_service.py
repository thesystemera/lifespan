import asyncio
import io
import os
import uuid
from collections.abc import Awaitable, Callable

import fitz
from PIL import Image

from core.config import get_settings
from services import logger

settings = get_settings()

THUMBNAIL_SIZES = {"sm": 150, "md": 300, "lg": 600}

FILE_ICON_COLORS = {
    "csv":  ("#22c55e", "#166534"),
    "txt":  ("#94a3b8", "#334155"),
    "xml":  ("#f59e0b", "#78350f"),
    "json": ("#f59e0b", "#78350f"),
    "zip":  ("#fbbf24", "#78350f"),
    "gmail": ("#ef4444", "#7f1d1d"),
    "drive": ("#fbbf24", "#78350f"),
    "chat":  ("#a78bfa", "#4c1d95"),
    "ai":    ("#5eead4", "#134e4a"),
}

def get_thumbnail_path(user_id: str, doc_id: str) -> str:
    base = settings.LOCAL_UPLOAD_DIR
    return os.path.join(base, str(user_id), f"{doc_id}.thumb.jpg")

def guess_file_label(file_key: str) -> str | None:
    if not file_key:
        return None
    ext = os.path.splitext(file_key)[1].lower().lstrip(".")
    if ext:
        return ext
    return None

def _is_image_ext(label: str) -> bool:
    return label in ("png", "jpg", "jpeg", "gif", "webp", "bmp")

def _is_pdf_ext(label: str) -> bool:
    return label == "pdf"

def _save_thumbnail(img: Image.Image, thumb_path: str) -> None:
    os.makedirs(os.path.dirname(thumb_path), exist_ok=True)
    tmp_path = f"{thumb_path}.{uuid.uuid4().hex}.tmp"
    try:
        img.save(tmp_path, "JPEG", quality=70)
        os.replace(tmp_path, thumb_path)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

def _generate_image_thumbnail(file_bytes: bytes, thumb_path: str, size: int):
    try:
        img = Image.open(io.BytesIO(file_bytes))
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        img.thumbnail((size, size), Image.Resampling.LANCZOS)
    except Image.DecompressionBombError as exc:
        raise ValueError(str(exc)) from exc
    _save_thumbnail(img, thumb_path)

def _generate_pdf_thumbnail(file_bytes: bytes, thumb_path: str, size: int):
    doc = fitz.open(stream=file_bytes, filetype="pdf")
    try:
        if doc.page_count == 0:
            raise ValueError("PDF has no pages")
        page = doc[0]
        zoom = (size * 2) / max(page.rect.width, page.rect.height, 1)
        mat = fitz.Matrix(zoom, zoom)
        pix = page.get_pixmap(matrix=mat)
        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
    finally:
        doc.close()
    _save_thumbnail(img, thumb_path)

def generate_filetype_svg(label: str, size: int = 300) -> bytes:
    upper = label.upper()[:8]
    primary, bg = FILE_ICON_COLORS.get(label, ("#64748b", "#1e293b"))
    half = size // 2
    font_size = max(14, size // 4)
    radius = max(8, size // 12)
    stripe_h = max(3, size // 50)

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 {size} {size}">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="{bg}"/>
      <stop offset="100%" stop-color="{_darken(bg)}"/>
    </linearGradient>
  </defs>
  <rect width="{size}" height="{size}" rx="{radius}" fill="url(#bg)" stroke="{primary}" stroke-width="1.5" opacity="0.9"/>
  <rect x="0" y="0" width="{size}" height="{stripe_h}" rx="2" fill="{primary}" opacity="0.8"/>
  <text x="{half}" y="{half}" text-anchor="middle" dominant-baseline="central" font-family="system-ui, sans-serif" font-size="{font_size}px" font-weight="700" fill="{primary}">{upper}</text>
</svg>""".encode("utf-8")

def _darken(hex_color: str) -> str:
    c = hex_color.lstrip("#")
    r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
    r, g, b = max(0, r - 35), max(0, g - 35), max(0, b - 35)
    return f"#{r:02x}{g:02x}{b:02x}"

def ensure_thumbnail_from_bytes(
    file_key: str,
    file_bytes: bytes,
    user_id: str,
    doc_id: str,
    size: int = 300,
) -> None:
    label = guess_file_label(file_key)
    thumb_path = get_thumbnail_path(user_id, doc_id)

    if os.path.isfile(thumb_path):
        return

    if _is_image_ext(label):
        _generate_image_thumbnail(file_bytes, thumb_path, size)
        logger.info("Thumbnail image cached — %s label=%s doc=%s", thumb_path, label, doc_id)
        return

    if _is_pdf_ext(label):
        _generate_pdf_thumbnail(file_bytes, thumb_path, size)
        logger.info("Thumbnail PDF cached — %s label=%s doc=%s", thumb_path, label, doc_id)
        return

    logger.info("Thumbnail skipping non-renderable — key=%s label=%s", file_key, label)

def _read_cached_thumbnail(thumb_path: str) -> bytes | None:
    if not os.path.isfile(thumb_path):
        return None
    with open(thumb_path, "rb") as f:
        return f.read()

def _render_thumbnail(label: str, file_bytes: bytes, thumb_path: str, size: int) -> bytes:
    if _is_image_ext(label):
        _generate_image_thumbnail(file_bytes, thumb_path, size)
    else:
        _generate_pdf_thumbnail(file_bytes, thumb_path, size)
    with open(thumb_path, "rb") as f:
        return f.read()

async def ensure_thumbnail(
    file_key: str,
    user_id: str,
    doc_id: str,
    size: int = 300,
    *,
    read_bytes: Callable[[str], Awaitable[bytes | None]],
) -> tuple[bytes, str]:
    label = guess_file_label(file_key) or ""
    thumb_path = get_thumbnail_path(user_id, doc_id)
    cached = await asyncio.to_thread(_read_cached_thumbnail, thumb_path)
    if cached is not None:
        return cached, "image/jpeg"
    if _is_image_ext(label) or _is_pdf_ext(label):
        file_bytes = await read_bytes(file_key)
        if file_bytes is not None:
            image = await asyncio.to_thread(_render_thumbnail, label, file_bytes, thumb_path, size)
            return image, "image/jpeg"
    return generate_filetype_svg(label or "file", size), "image/svg+xml"
