import re

from services.voice.text_utils import strip_voice_tags

_RULES = [
    # ── Strip visual formatting (belt-and-suspenders — AI should use <spoken> tags) ─

    # Markdown table separator rows: |---|---| or |:---:| etc.
    (re.compile(r'^\s*\|[\s\-:|]+\|\s*$', re.MULTILINE), ''),
    # Markdown table data/header rows: lines starting with | and containing 2+ internal pipes
    (re.compile(r'^\s*\|[^\n|]+\|[^\n|]+\|.*$', re.MULTILINE), ''),

    # <br> variants → space
    (re.compile(r'<br\s*/?>', re.IGNORECASE), ' '),

    # Any remaining HTML tags → strip
    (re.compile(r'</?[a-zA-Z][^>]*>'), ''),

    # Bold/italic markers — keep text, drop syntax
    (re.compile(r'\*\*(.+?)\*\*'), r'\1'),
    (re.compile(r'__(.+?)__'), r'\1'),
    (re.compile(r'(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)'), r'\1'),

    # Bullet list markers at line start → strip marker, keep text
    (re.compile(r'^\s*[-*+]\s+', re.MULTILINE), ''),
    # Numbered list markers (1. 2. etc.)
    (re.compile(r'^\s*\d+\.\s+', re.MULTILINE), ''),

    # Collapse 3+ newlines → 2
    (re.compile(r'\n{3,}'), '\n\n'),

    # ── Existing rules ──────────────────────────────────────────────────────

    # URLs — strip protocol, then fall through to domain rule
    (re.compile(r'https?://(?:www\.)?', re.IGNORECASE), ''),
    (re.compile(r'\bwww\.', re.IGNORECASE), 'www dot '),

    # Email — before domain rule so user@lifespan.live → user at lifespan dot live
    (re.compile(r'([a-zA-Z0-9._%+\-]+)@([a-zA-Z0-9.\-]+\.[a-zA-Z]{2,})'), r'\1 at \2'),

    # word.word → word dot word (domains, file extensions, any dotted identifier)
    # Right side must be all-letters (2+ chars) so decimals like 3.14 are never affected
    (re.compile(r'\b([a-zA-Z0-9][a-zA-Z0-9\-]*)\.([a-zA-Z]{2,})\b', re.IGNORECASE), r'\1 dot \2'),

    # Common abbreviations with trailing period
    (re.compile(r'\bDr\.(?=\s|$)', re.IGNORECASE), 'Doctor '),
    (re.compile(r'\bMr\.(?=\s|$)', re.IGNORECASE), 'Mister '),
    (re.compile(r'\bMrs\.(?=\s|$)', re.IGNORECASE), 'Missus '),
    (re.compile(r'\bMs\.(?=\s|$)', re.IGNORECASE), 'Miss '),
    (re.compile(r'\bProf\.(?=\s|$)', re.IGNORECASE), 'Professor '),
    (re.compile(r'\bvs\.', re.IGNORECASE), 'versus'),
    (re.compile(r'\betc\.', re.IGNORECASE), 'etcetera'),
    (re.compile(r'\be\.g\.', re.IGNORECASE), 'for example'),
    (re.compile(r'\bi\.e\.', re.IGNORECASE), 'that is'),

    # Health acronyms — specific before generic
    (re.compile(r'\bSpO2\b', re.IGNORECASE), 'S P O 2'),
    (re.compile(r'\bVO2\s*max\b', re.IGNORECASE), 'V O 2 max'),
    (re.compile(r'\bHbA1c\b', re.IGNORECASE), 'H b A 1 c'),
    (re.compile(r'\bHRV\b'), 'H R V'),
    (re.compile(r'\bBMI\b'), 'B M I'),
    (re.compile(r'\bECG\b'), 'E C G'),
    (re.compile(r'\bEEG\b'), 'E E G'),
    (re.compile(r'\bCPAP\b'), 'C PAP'),
    (re.compile(r'\bREM\b'), 'R E M'),
    (re.compile(r'\bAPI\b'), 'A P I'),

    # Health compound units — most specific first (before standalone unit rules)
    (re.compile(r'(?<![A-Za-z])[\u03bc\u00b5]g/dL\b'), ' micrograms per deciliter'),
    (re.compile(r'(?<![A-Za-z])mg/dL\b', re.IGNORECASE), ' milligrams per deciliter'),
    (re.compile(r'(?<![A-Za-z])g/dL\b', re.IGNORECASE), ' grams per deciliter'),
    (re.compile(r'(?<![A-Za-z])mmol/L\b', re.IGNORECASE), ' millimoles per litre'),
    (re.compile(r'\bmL/kg/min\b', re.IGNORECASE), 'milliliters per kilogram per minute'),
    (re.compile(r'\bkg/m\s*[²2]\b', re.IGNORECASE), 'kilograms per meter squared'),
    (re.compile(r'\bkm/h\b', re.IGNORECASE), 'kilometers per hour'),
    (re.compile(r'\bm/s\b'), 'meters per second'),
    (re.compile(r'\bmmHg\b'), 'millimeters of mercury'),
    (re.compile(r'\bbpm\b', re.IGNORECASE), 'beats per minute'),

    # Standalone units — with optional preceding number+space (handles 500mg and 500 mg)
    (re.compile(r'(\d+(?:\.\d+)?)\s*kcal\b', re.IGNORECASE), r'\1 kilocalories'),
    (re.compile(r'\bkcal\b', re.IGNORECASE), 'kilocalories'),
    (re.compile(r'(\d+(?:\.\d+)?)\s*kJ\b'), r'\1 kilojoules'),
    (re.compile(r'\bkJ\b'), 'kilojoules'),
    (re.compile(r'(\d+(?:\.\d+)?)\s*[\u03bc\u00b5]g\b'), r'\1 micrograms'),
    (re.compile(r'[\u03bc\u00b5]g\b'), 'micrograms'),
    (re.compile(r'(\d+(?:\.\d+)?)\s*mg\b', re.IGNORECASE), r'\1 milligrams'),
    (re.compile(r'\bmg\b', re.IGNORECASE), 'milligrams'),
    (re.compile(r'(\d+(?:\.\d+)?)\s*mL\b'), r'\1 milliliters'),
    (re.compile(r'(\d+(?:\.\d+)?)\s*ml\b'), r'\1 milliliters'),
    (re.compile(r'\b[mM][lL]\b'), 'milliliters'),
    (re.compile(r'(\d+(?:\.\d+)?)\s*kg\b', re.IGNORECASE), r'\1 kilograms'),
    (re.compile(r'\bkg\b', re.IGNORECASE), 'kilograms'),
    (re.compile(r'(\d+(?:\.\d+)?)\s*km\b', re.IGNORECASE), r'\1 kilometers'),
    (re.compile(r'\bkm\b', re.IGNORECASE), 'kilometers'),

    # Temperature
    (re.compile(r'(\d+(?:\.\d+)?)\s*°C\b'), r'\1 degrees celsius'),
    (re.compile(r'(\d+(?:\.\d+)?)\s*°F\b'), r'\1 degrees fahrenheit'),

    # Currency
    (re.compile(r'\$(\d+(?:\.\d{1,2})?)\b'), r'\1 dollars'),
    (re.compile(r'£(\d+(?:\.\d{1,2})?)\b'), r'\1 pounds'),
    (re.compile(r'€(\d+(?:\.\d{1,2})?)\b'), r'\1 euros'),

    # Percentages
    (re.compile(r'(\d+(?:\.\d+)?)\s*%'), r'\1 percent'),

    # Version numbers: v2.3 → version 2 point 3
    (re.compile(r'\bv(\d+)\.(\d+)\b', re.IGNORECASE), r'version \1 point \2'),

    # Ampersand between words
    (re.compile(r'(?<=\w)\s*&\s*(?=\w)'), ' and '),

    # Tidy extra whitespace from substitutions
    (re.compile(r'  +'), ' '),
]

def normalize_for_tts(text: str) -> str:
    text = strip_voice_tags(text)
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    return text.strip()