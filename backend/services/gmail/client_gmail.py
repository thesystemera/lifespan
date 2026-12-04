import base64
import re
from googleapiclient.discovery import build
from google.oauth2.credentials import Credentials

from core.config import get_settings

class GmailClient:
    def __init__(self, credentials: Credentials):
        self.service = build("gmail", "v1", credentials=credentials, cache_discovery=False)
        self.num_retries = get_settings().INTEGRATION_HTTP_RETRIES

    def search_messages(self, query: str, max_results: int = 100, page_token: str | None = None):
        result = self.service.users().messages().list(
            userId="me",
            q=query,
            maxResults=max_results,
            pageToken=page_token,
        ).execute(num_retries=self.num_retries)
        return result.get("messages", []), result.get("nextPageToken")

    def get_message_metadata(self, message_id: str):
        return self.service.users().messages().get(
            userId="me",
            id=message_id,
            format="metadata",
            metadataHeaders=["From", "To", "Subject", "Date"],
        ).execute(num_retries=self.num_retries)

    def get_message_full(self, message_id: str):
        return self.service.users().messages().get(
            userId="me",
            id=message_id,
            format="full",
        ).execute(num_retries=self.num_retries)

    def get_attachment(self, message_id: str, attachment_id: str) -> bytes:
        result = self.service.users().messages().attachments().get(
            userId="me",
            messageId=message_id,
            id=attachment_id,
        ).execute(num_retries=self.num_retries)
        return _b64decode(result["data"])

def _b64decode(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))

def extract_headers(msg: dict) -> dict:
    headers = msg.get("payload", {}).get("headers", [])
    return {h["name"].lower(): h["value"] for h in headers}

def _walk_parts(part: dict):
    yield part
    for child in part.get("parts", []) or []:
        yield from _walk_parts(child)

def extract_body_text(msg: dict) -> str:
    payload = msg.get("payload", {})

    plain_chunks: list[str] = []
    html_chunks: list[str] = []

    for part in _walk_parts(payload):
        mime = part.get("mimeType", "")
        if part.get("filename"):
            continue
        data = part.get("body", {}).get("data", "")
        if not data:
            continue
        try:
            decoded = _b64decode(data).decode("utf-8", errors="ignore")
        except (ValueError, OSError):
            continue
        if mime == "text/plain":
            plain_chunks.append(decoded)
        elif mime == "text/html":
            html_chunks.append(_html_to_text(decoded))

    if plain_chunks:
        return "\n\n".join(plain_chunks)
    if html_chunks:
        return "\n\n".join(html_chunks)

    raw = payload.get("body", {}).get("data", "")
    if raw:
        try:
            decoded = _b64decode(raw).decode("utf-8", errors="ignore")
            mime = payload.get("mimeType", "")
            return _html_to_text(decoded) if mime == "text/html" else decoded
        except (ValueError, OSError):
            pass
    return ""

def extract_attachments(msg: dict) -> list[dict]:
    attachments = []
    for part in _walk_parts(msg.get("payload", {})):
        if part.get("filename") and part.get("body", {}).get("attachmentId"):
            attachments.append({
                "filename": part["filename"],
                "mimeType": part.get("mimeType", "application/octet-stream"),
                "attachmentId": part["body"]["attachmentId"],
            })
    return attachments

_BLOCK_TAGS = re.compile(r"</(p|div|section|article|header|footer|h[1-6]|li|tr|table|blockquote)\s*>", re.IGNORECASE)
_LINE_BREAK_TAGS = re.compile(r"<(br|hr)\s*/?>", re.IGNORECASE)
_CELL_BOUNDARY = re.compile(r"</(td|th)\s*>", re.IGNORECASE)
_LIST_ITEM = re.compile(r"<li\b[^>]*>", re.IGNORECASE)
_HTML_ENTITIES = {
    "&nbsp;": " ", "&amp;": "&", "&lt;": "<", "&gt;": ">",
    "&quot;": '"', "&apos;": "'", "&#39;": "'", "&mdash;": "—",
    "&ndash;": "–", "&hellip;": "…", "&copy;": "©",
}

def _html_to_text(html: str) -> str:
    text = re.sub(r"<(style|script|head)[^>]*>.*?</\1>", "", html, flags=re.DOTALL | re.IGNORECASE)
    text = _LINE_BREAK_TAGS.sub("\n", text)
    text = _CELL_BOUNDARY.sub(" | ", text)
    text = _LIST_ITEM.sub("\n- ", text)
    text = _BLOCK_TAGS.sub("\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    for entity, replacement in _HTML_ENTITIES.items():
        text = text.replace(entity, replacement)
    text = re.sub(r"&#\d+;", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()