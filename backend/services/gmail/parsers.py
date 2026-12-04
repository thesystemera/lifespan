import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

def email_to_markdown(headers: dict, body: str, attachments: list[dict]) -> str:
    from_addr = headers.get("from", "")
    subject = headers.get("subject", "")
    date = headers.get("date", "")
    to = headers.get("to", "")

    frontmatter = f"""---
from: {from_addr}
subject: {subject}
date: {date}
to: {to}
attachment_count: {len(attachments)}
attachment_names: {[a['filename'] for a in attachments]}
---

"""

    text = re.sub(r"[ \t\r\f\v]+", " ", body or "")
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()

    return frontmatter + text

def parse_email_date(date_str: str) -> datetime | None:
    if not date_str or not date_str.strip():
        return None
    try:
        parsed = parsedate_to_datetime(date_str.strip())
    except (TypeError, ValueError, IndexError):
        return None
    if parsed is None:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
