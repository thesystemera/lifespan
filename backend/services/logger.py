import os
import json
import logging
import traceback
from typing import Any

_COLORS = {
    'RESET': '\033[0m',       'BRIGHT': '\033[1m',
    'BLACK': '\033[30m',      'RED': '\033[91m',       'GREEN': '\033[92m',
    'YELLOW': '\033[93m',     'BLUE': '\033[94m',      'MAGENTA': '\033[95m',
    'CYAN': '\033[96m',       'WHITE': '\033[97m',     'GRAY': '\033[90m',
    'BG_RED': '\033[41m',     'BG_GREEN': '\033[42m',  'BG_YELLOW': '\033[43m',
    'BG_BLUE': '\033[44m',    'BG_MAGENTA': '\033[45m','BG_CYAN': '\033[46m',
}

LOG_CATEGORIES = {
    'TTS':       {'color': 'GREEN',                                          'enabled': True},
    'IMPULSE':   {'color': 'CYAN',                                           'enabled': False},
    'INTERRUPT': {'color_fg': 'WHITE', 'color_bg': 'BG_RED',                 'enabled': True},
    'INTERJECT': {'color_fg': 'CYAN',  'color_bg': 'BG_BLUE',                'enabled': False},
    'PARA':      {'color': 'GREEN',                                          'enabled': False},
    'BREATH':    {'color': 'GRAY',                                           'enabled': False},
    'PRELUDE':   {'color': 'GRAY',                                           'enabled': False},
    'INTERLUDE': {'color': 'GRAY',                                           'enabled': False},
    'CACHE':     {'color': 'YELLOW',                                         'enabled': False},
    'CONTEXT':   {'color_fg': 'BLACK', 'color_bg': 'BG_GREEN',               'enabled': True},
    'VECTOR':    {'color_fg': 'YELLOW', 'color_bg': 'BG_BLUE',               'enabled': False},
    'GENERATE':  {'color': 'MAGENTA',                                        'enabled': False},
    'TRANSCRIPT': {'color': 'BLUE',                                           'enabled': True},
    'LATENCY':    {'color': 'GRAY',                                           'enabled': False},
    'STREAM':     {'color': 'CYAN',                                           'enabled': False},
    'INFO':       {'color': 'WHITE',                                          'enabled': True},
    'WARNING':    {'color': 'YELLOW',                                         'enabled': True},
    'ERROR':      {'color_fg': 'WHITE',  'color_bg': 'BG_RED',                'enabled': True},
    'LLM':        {'color_fg': 'WHITE',  'color_bg': 'BG_MAGENTA',            'enabled': True},
    'CHATLOG':      {'color_fg': 'BLACK',  'color_bg': 'BG_CYAN',               'enabled': True},
    'AUTH':         {'color': 'BLUE',                                           'enabled': False},
    'DOCUMENT':     {'color': 'GREEN',                                          'enabled': True},
    'EXTRACT':      {'color_fg': 'BLACK',  'color_bg': 'BG_GREEN',              'enabled': True},
    'EXTRACTRAW':   {'color_fg': 'WHITE',  'color_bg': 'BG_BLUE',               'enabled': True},
    'PROCUREMENT':  {'color_fg': 'BLACK',  'color_bg': 'BG_YELLOW',             'enabled': True},
    'UPLOAD':       {'color_fg': 'BLACK',  'color_bg': 'BG_CYAN',               'enabled': True},
    'INTEGRATION':  {'color': 'MAGENTA',                                       'enabled': True},
    'DB':           {'color': 'GRAY',                                           'enabled': False},
    'SERVER':       {'color_fg': 'BLACK',  'color_bg': 'BG_GREEN',              'enabled': False},
    'TOOL':         {'color_fg': 'BLACK',  'color_bg': 'BG_CYAN',                'enabled': True},
    'TOOLRAW':      {'color_fg': 'WHITE',  'color_bg': 'BG_BLUE',                'enabled': True},
    'REDACTION':    {'color_fg': 'BLACK',  'color_bg': 'BG_YELLOW',              'enabled': True},
    'THINKING':     {'color_fg': 'BLACK',  'color_bg': 'BG_MAGENTA',             'enabled': True},
    'ANOMALY':     {'color': 'GRAY',                                           'enabled': False},
    'SERVICES':    {'color_fg': 'BLACK',  'color_bg': 'BG_GREEN',              'enabled': False},
    'SCHEDULER':   {'color_fg': 'BLACK',  'color_bg': 'BG_CYAN',               'enabled': True},
}

def _enabled(category: str) -> bool:
    cfg = LOG_CATEGORIES.get(category)
    return cfg is not None and cfg.get('enabled', True)

def log(category: str, message: str):
    if not _enabled(category):
        return
    cfg = LOG_CATEGORIES[category]
    header_color = _COLORS['BRIGHT']
    if 'color_bg' in cfg and 'color_fg' in cfg:
        header_color += _COLORS[cfg['color_bg']] + _COLORS[cfg['color_fg']]
    elif 'color' in cfg:
        header_color += _COLORS[cfg['color']]
    label = category.ljust(5)
    line = f"{header_color}[{label}]{_COLORS['RESET']} {_COLORS['WHITE']}{message}{_COLORS['RESET']}"
    print(line)

def _fmt(msg, *args):
    if args:
        try:
            return msg % args
        except (TypeError, ValueError):
            return " ".join([str(msg), *[repr(arg) for arg in args]])
    return msg

def _serialise(value: Any, *, json_mode: bool = False) -> str:
    if isinstance(value, str) and not json_mode:
        return value
    try:
        return json.dumps(value, default=str, ensure_ascii=False) if json_mode else str(value)
    except (TypeError, ValueError):
        return repr(value)

def shape(value: Any) -> str:
    if isinstance(value, dict):
        keys = list(value.keys())
        suffix = f": {keys[:8]}" if keys else ""
        return f"dict[{len(value)} keys]{suffix}"
    if isinstance(value, (list, tuple, set)):
        return f"{type(value).__name__}[{len(value)} items]"
    text = _serialise(value)
    return f"{len(text)} chars"

def stats(value: Any, *, json_mode: bool = False) -> dict[str, Any]:
    text = _serialise(value, json_mode=json_mode)
    return {
        "text": text,
        "chars": len(text),
        "tokens": len(text) // 4,
        "shape": shape(value),
    }

def preview(value: Any, limit: int = 400, *, json_mode: bool = False, single_line: bool = True) -> str:
    data = stats(value, json_mode=json_mode)
    text = data["text"].replace("\n", " ") if single_line else data["text"]
    truncated = len(text) > limit
    snippet = text[:limit]
    suffix = f", truncated={len(text) - limit} chars" if truncated else ""
    ellipsis = "..." if truncated else ""
    return f"[{data['shape']}, {data['chars']} chars (~{data['tokens']} tok){suffix}] {snippet}{ellipsis}"

def preview_json(value: Any, limit: int = 400, *, single_line: bool = True) -> str:
    return preview(value, limit=limit, json_mode=True, single_line=single_line)

def _category_logger(category: str):
    def emit(msg, *args, **_kwargs):
        if _enabled(category):
            log(category, _fmt(msg, *args))
    return emit

info = _category_logger('INFO')
warning = _category_logger('WARNING')
error = _category_logger('ERROR')

def exception(msg, *args, **kwargs):
    tb = traceback.format_exc().strip()
    body = _fmt(msg, *args)
    log('ERROR', f"{body}\n{tb}")

llm = _category_logger('LLM')
chatlog = _category_logger('CHATLOG')
tts = _category_logger('TTS')
impulse = _category_logger('IMPULSE')
interrupt = _category_logger('INTERRUPT')
interject = _category_logger('INTERJECT')
para = _category_logger('PARA')
breath = _category_logger('BREATH')
prelude = _category_logger('PRELUDE')
interlude = _category_logger('INTERLUDE')
cache = _category_logger('CACHE')
context = _category_logger('CONTEXT')
vector = _category_logger('VECTOR')
generate = _category_logger('GENERATE')
transcript = _category_logger('TRANSCRIPT')
latency = _category_logger('LATENCY')
stream = _category_logger('STREAM')
auth = _category_logger('AUTH')
document = _category_logger('DOCUMENT')
extract = _category_logger('EXTRACT')
extractraw = _category_logger('EXTRACTRAW')
procurement = _category_logger('PROCUREMENT')
upload = _category_logger('UPLOAD')
integration = _category_logger('INTEGRATION')
db = _category_logger('DB')
server = _category_logger('SERVER')
tool = _category_logger('TOOL')
toolraw = _category_logger('TOOLRAW')
redaction = _category_logger('REDACTION')
thinking = _category_logger('THINKING')
anomaly = _category_logger('ANOMALY')
service = _category_logger('SERVICES')
scheduler = _category_logger('SCHEDULER')

def configure():
    logging.basicConfig(level=logging.WARNING)
    os.environ.setdefault("TQDM_DISABLE", "1")

def silence_external(name: str, level: str = "ERROR"):
    resolved = getattr(logging, level.upper(), logging.ERROR)
    logging.getLogger(name).setLevel(resolved)