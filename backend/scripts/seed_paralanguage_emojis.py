import sqlite3
import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
os.chdir(str(BACKEND_DIR))

from services.llm_service import LLMTask, gemini_generate_response_sync, parse_llm_json
from google.genai import types

PARALANGUAGE_DB = str(BACKEND_DIR / "data" / "voice" / "vector" / "paralanguage_embeddings.db")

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

def main():
    if not os.path.exists(PARALANGUAGE_DB):
        print(f"Paralanguage DB not found at {PARALANGUAGE_DB}")
        return

    conn = sqlite3.connect(PARALANGUAGE_DB)
    c = conn.cursor()

    try:
        c.execute("ALTER TABLE paralanguage_embeddings ADD COLUMN emoji TEXT")
        conn.commit()
        print("Added emoji column.\n")
    except sqlite3.OperationalError:
        pass

    c.execute("SELECT count(*) FROM paralanguage_embeddings WHERE emoji IS NOT NULL AND emoji != ''")
    existing = c.fetchone()[0]
    c.execute("SELECT count(*) FROM paralanguage_embeddings WHERE emoji IS NULL OR emoji = ''")
    missing = c.fetchone()[0]
    total = existing + missing

    print(f"{total} paralanguage tags total: {existing} have emojis, {missing} missing.")

    if missing == 0:
        print("All tags have emojis.")
        if input("Overwrite ALL from scratch? [y/N]: ").strip().lower() != 'y':
            print("Nothing to do.")
            conn.close()
            return
        c.execute("UPDATE paralanguage_embeddings SET emoji = ''")
        conn.commit()
        print("Cleared all emojis.\n")

    c.execute("SELECT title FROM paralanguage_embeddings WHERE emoji IS NULL OR emoji = ''")
    rows = c.fetchall()
    tags = sorted(set(row[0] for row in rows if row[0]))

    print(f"{len(tags)} paralanguage tags to process.\n")

    batch_size = 25

    for i in range(0, len(tags), batch_size):
        batch = tags[i : i + batch_size]
        tag_list = "\n".join(f"  {tag}" for tag in batch)
        prompt = PROMPT.format(tags=tag_list)

        try:
            result = gemini_generate_response_sync(
                model="gemini-2.5-flash",
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.4,
                    max_output_tokens=4096,
                    response_mime_type="application/json",
                ),
                task=LLMTask.SEED_PARALANGUAGE.value,
            )
            text = result.text.strip()

            mapping = parse_llm_json(text)
            if "_error" in mapping:
                print(f"Batch {i // batch_size + 1} parse failed: {text[:200]}\n")
                continue

            updated = 0
            for tag in batch:
                if tag in mapping:
                    emoji = mapping[tag]
                    print(f"  {tag:40s} → {emoji}")
                    c.execute("UPDATE paralanguage_embeddings SET emoji = ? WHERE title = ?", (emoji, tag))
                    updated += 1
                else:
                    print(f"  {tag:40s} → MISSING")
            conn.commit()
            print(f"  Batch {i // batch_size + 1}: {updated}/{len(batch)} updated\n")
        except Exception as e:
            print(f"  Batch {i // batch_size + 1} failed: {e}\n")

    conn.close()
    print("Done.")

if __name__ == "__main__":
    main()
