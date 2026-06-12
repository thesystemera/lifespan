import re
from datetime import datetime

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

    text = re.sub(r"<style[^>]*>.*?</style>", "", body, flags=re.DOTALL)
    text = re.sub(r"<script[^>]*>.*?</script>", "", text, flags=re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"&nbsp;|&amp;|&lt;|&gt;|&quot;", " ", text)
    text = re.sub(r"\s+", " ", text).strip()

    return frontmatter + text

def parse_email_date(date_str: str) -> datetime | None:
    formats = [
        "%a, %d %b %Y %H:%M:%S %z",
        "%d %b %Y %H:%M:%S %z",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
    ]
    for fmt in formats:
        try:
            return datetime.strptime(date_str.strip(), fmt)
        except ValueError:
            continue
    return None