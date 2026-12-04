import asyncio
import os
import sqlite3
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
os.chdir(str(BACKEND_DIR))

import httpx
from google.genai.errors import APIError
from mutagen import MutagenError
from mutagen.flac import FLAC

from core.config import get_settings
from services.llm_service import LLMTask, llm_generate, parse_llm_json

settings = get_settings()

SEED_LLM_SPEC = "LLM_VOICE"
BATCH_SIZE = 25
PARALANGUAGE_AUDIO_DIR = BACKEND_DIR / settings.VOICE_DATA_DIR / "audio" / "paralanguage"
PARALANGUAGE_DB = BACKEND_DIR / settings.VOICE_DATA_DIR / "vector" / "paralanguage_embeddings.db"
_LLM_ERRORS = (httpx.HTTPError, APIError, OSError, RuntimeError, ValueError)

PROMPT = """Map each paralanguage tag below to 1-3 emojis that capture its emotional and physical meaning. Be DIVERSE and SPECIFIC — avoid repeating the same emoji. Complex tags with multiple cues (tone + action + emotion) should use 2-3 emojis to capture all dimensions. Use the tag itself as the JSON key.

Dig into the full emoji palette — faces, gestures, body parts, symbols, animals, nature, objects. Every tag should feel individually chosen, not templated.

Examples:
  chuckles → "chuckles": "😄"
  sighs → "sighs": "😮‍💨"
  laughs hysterically → "laughs hysterically": "😂"
  whispers → "whispers": "🤫"
  cries → "cries": "😢"
  groans → "groans": "😩"
  gasps → "gasps": "😱"
  thinks → "thinks": "🤔"
  yawns → "yawns": "🥱"
  nervous chuckle → "nervous chuckle": "😅💦"
  soft, relieved sigh → "soft, relieved sigh": "😌✨"
  voice trembles → "voice trembles": "🫨🗣️"
  clears throat nervously → "clears throat nervously": "😰👔"
  a beat of silence → "a beat of silence": "⏸️🫥"
  nods → "nods": "🙂‍↕️"
  shifts weight uncomfortably → "shifts weight uncomfortably": "🫤🦵"
  stammers → "stammers": "🤐💬"
  breathes shallowly → "breathes shallowly": "🫁😰"
  wrings hands → "wrings hands": "🤲😣"
  soft, curious hum → "soft, curious hum": "🤔🎵"

Return ONLY a JSON object with tag→emoji pairs:

{tags}"""


def read_flac_tags() -> list[tuple[Path, str, str]]:
    entries = []
    if not PARALANGUAGE_AUDIO_DIR.is_dir():
        return entries
    for path in sorted(PARALANGUAGE_AUDIO_DIR.glob("*.flac")):
        try:
            audio = FLAC(str(path))
        except (MutagenError, OSError, ValueError):
            print(f"  unreadable FLAC tags: {path.name}")
            continue
        title = (audio.get("TITLE", [""])[0] or "").strip()
        emoji = (audio.get("EMOJI", [""])[0] or "").strip()
        if title:
            entries.append((path, title, emoji))
    return entries


def write_emoji(files: list[Path], tag: str, emoji: str) -> int:
    written = 0
    for path in files:
        try:
            audio = FLAC(str(path))
            audio["EMOJI"] = emoji
            audio.save()
            written += 1
        except (MutagenError, OSError, ValueError) as e:
            print(f"  failed to tag {path.name}: {e}")
    if PARALANGUAGE_DB.exists():
        conn = sqlite3.connect(str(PARALANGUAGE_DB))
        try:
            conn.execute("UPDATE paralanguage_embeddings SET emoji = ? WHERE title = ?", (emoji, tag))
            conn.commit()
        except sqlite3.Error as e:
            print(f"  vector DB update failed for {tag!r}: {e}")
        finally:
            conn.close()
    return written


async def map_batch(batch: list[str]) -> dict:
    tag_list = "\n".join(f"  {tag}" for tag in batch)
    text = await llm_generate(
        spec=SEED_LLM_SPEC,
        task=LLMTask.SEED_PARALANGUAGE.value,
        prompt=PROMPT.format(tags=tag_list),
        json_mode=True,
    )
    mapping = parse_llm_json(text or "")
    if not mapping or "_error" in mapping:
        print(f"  parse failed: {(text or '')[:200]}")
        return {}
    return mapping


async def run():
    entries = read_flac_tags()
    if not entries:
        print(f"No paralanguage FLAC files found in {PARALANGUAGE_AUDIO_DIR}")
        return

    files_by_tag: dict[str, list[Path]] = {}
    tagged: set[str] = set()
    for path, title, emoji in entries:
        files_by_tag.setdefault(title, []).append(path)
        if emoji:
            tagged.add(title)
    missing = sorted(tag for tag in files_by_tag if tag not in tagged)

    print(f"{len(files_by_tag)} paralanguage tags across {len(entries)} files: "
          f"{len(tagged)} have emojis, {len(missing)} missing.")
    if not missing:
        if input("All tags have emojis. Overwrite ALL from scratch? [y/N]: ").strip().lower() != "y":
            print("Nothing to do.")
            return
        missing = sorted(files_by_tag)

    print(f"{len(missing)} tags to process with {SEED_LLM_SPEC} ({getattr(settings, SEED_LLM_SPEC)}).\n")
    for i in range(0, len(missing), BATCH_SIZE):
        batch = missing[i:i + BATCH_SIZE]
        batch_no = i // BATCH_SIZE + 1
        try:
            mapping = await map_batch(batch)
        except _LLM_ERRORS as e:
            print(f"  Batch {batch_no} failed: {e}\n")
            continue
        updated = 0
        for tag in batch:
            emoji = str(mapping.get(tag) or "").strip()
            if not emoji:
                print(f"  {tag:40s} → MISSING")
                continue
            written = write_emoji(files_by_tag[tag], tag, emoji)
            print(f"  {tag:40s} → {emoji} ({written} file(s))")
            updated += 1
        print(f"  Batch {batch_no}: {updated}/{len(batch)} updated\n")

    print("Done. Emojis live in the FLAC EMOJI tags, so tools/tts_cache_management.py --rebuild keeps them.")


if __name__ == "__main__":
    asyncio.run(run())
