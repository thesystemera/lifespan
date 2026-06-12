import argparse
import os
import re
import sqlite3
import sys

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_DIR)

import numpy as np
from annoy import AnnoyIndex
from mutagen.flac import FLAC
from mutagen import MutagenError
from sentence_transformers import SentenceTransformer

from core.config import get_settings

settings = get_settings()

def _resolve(path):
    """Resolve a config path against BACKEND_DIR if relative."""
    if os.path.isabs(path):
        return path
    return os.path.normpath(os.path.join(BACKEND_DIR, path))

AUDIO_ROOT = _resolve(os.path.join(settings.VOICE_DATA_DIR, "audio"))
VECTOR_ROOT = _resolve(os.path.join(settings.VOICE_DATA_DIR, "vector"))
DOMAINS = settings.VOICE_DOMAINS  # ["tts", "impulse", "paralanguage", "interrupt", "interject", "prelude", "breath", "interlude"]

_PARA_RE = re.compile(r'\~[^~\n]+\~')

def validate_cache_entry(title, description, domain):

    title = str(title).strip() if title else ""
    desc = str(description).strip() if description else ""

    if domain == "tts" or domain in ("prelude", "breath"):
        text = title
    else:
        text = desc

    if not text:
        return False, "empty content"

    if '\n' in text or '\r' in text:
        return False, "contains newline"

    if 'N/A' in text:
        return False, "contains N/A"

    if '[' in text or ']' in text:
        return False, "contains brackets"

    if _PARA_RE.search(text):
        return False, "contains ~paralanguage~ tag (pre-fix dud)"

    if _PARA_RE.search(title):
        return False, "title contains ~paralanguage~ tag"

    if _PARA_RE.search(desc):
        return False, "description contains ~paralanguage~ tag"

    if domain == "tts":
        if not re.search(r'[.!?]$', text):
            return False, "no terminal punctuation"
        sentences = list(re.finditer(r'[^.!?]*[.!?]+', text))
        if len(sentences) > 1:
            return False, f"multiple sentences ({len(sentences)})"

    return True, "ok"

def clean_domain(domain, dry_run=True):
    directory = os.path.join(AUDIO_ROOT, domain)
    if not os.path.exists(directory):
        print(f"  Directory does not exist: {directory}")
        return 0, 0, []

    kept = 0
    removed = 0
    removed_files = []

    for filename in sorted(os.listdir(directory)):
        if not filename.lower().endswith(".flac"):
            continue
        file_path = os.path.join(directory, filename)
        try:
            audio = FLAC(file_path)
            title = audio.get("TITLE", [None])[0]
            description = audio.get("DESCRIPTION", [None])[0]
        except (MutagenError, OSError, ValueError, RuntimeError):
            print(f"  [DUD] {filename} — unreadable FLAC tags")
            removed += 1
            removed_files.append((filename, "unreadable tags"))
            if not dry_run:
                try:
                    os.remove(file_path)
                except OSError:
                    pass
            continue

        valid, reason = validate_cache_entry(title, description, domain)
        if valid:
            kept += 1
        else:
            print(f"  [DUD] {filename} — {reason}")
            print(f"         title={title!r}")
            removed += 1
            removed_files.append((filename, reason))
            if not dry_run:
                try:
                    os.remove(file_path)
                except OSError:
                    pass

    action = "Would remove" if dry_run else "Removed"
    print(f"  {action} {removed} dud(s), keeping {kept} valid file(s).")
    return kept, removed, removed_files

def run_clean(dry_run=True):
    mode = "DRY RUN" if dry_run else "LIVE DELETE"
    print(f"\n=== CACHE CLEANING ({mode}) ===\n")
    total_kept = 0
    total_removed = 0
    for dom in DOMAINS:
        print(f"--- {dom.upper()} ---")
        kept, removed, _ = clean_domain(dom, dry_run=dry_run)
        total_kept += kept
        total_removed += removed
    print(f"\n=== SUMMARY ===")
    print(f"Total kept:   {total_kept}")
    print(f"Total duds:   {total_removed}")
    if dry_run:
        print("Re-run with --clean to delete duds.")
    print()

def extract_tags_from_flac(directory):
    data = []
    if not os.path.exists(directory):
        print(f"Directory does not exist: {directory}")
        return data

    for filename in sorted(os.listdir(directory)):
        if not filename.lower().endswith(".flac"):
            continue
        file_path = os.path.join(directory, filename)
        try:
            audio = FLAC(file_path)
            title = audio.get("TITLE", [None])[0]
            description = audio.get("DESCRIPTION", [None])[0]
            emoji = audio.get("EMOJI", [None])[0] or ""
            title = str(title).strip() if title else ""
            description = str(description).strip() if description else ""
            emoji = str(emoji).strip()
            if title:
                data.append((filename, title, description, emoji))
        except (MutagenError, OSError, ValueError, RuntimeError):
            pass

    if data:
        print(f"  Extracted {len(data)} FLAC(s)")
    else:
        print(f"  No FLAC files found.")
    return data

def store_embeddings(db_path, table_name, embeddings_data, has_emoji=False):
    try:
        conn = sqlite3.connect(db_path)
        c = conn.cursor()
        if has_emoji:
            try:
                c.execute(f"ALTER TABLE {table_name} ADD COLUMN emoji TEXT")
            except sqlite3.OperationalError:
                pass
            for filename, title, description, emoji, embedding in embeddings_data:
                c.execute(
                    f"INSERT OR REPLACE INTO {table_name} (filename, title, description, emoji, embedding) VALUES (?, ?, ?, ?, ?)",
                    (filename, title, description, emoji, embedding.tobytes()),
                )
        else:
            for filename, title, description, emoji, embedding in embeddings_data:
                c.execute(
                    f"INSERT OR REPLACE INTO {table_name} (filename, title, description, embedding) VALUES (?, ?, ?, ?)",
                    (filename, title, description, embedding.tobytes()),
                )
        conn.commit()
        conn.close()
    except sqlite3.Error as e:
        print(f"Error storing embeddings: {e}")

def build_annoy_index(db_path, index_path, table_name, dim):
    try:
        idx = AnnoyIndex(dim, 'angular')
        conn = sqlite3.connect(db_path)
        c = conn.cursor()
        c.execute(f"SELECT filename, embedding FROM {table_name}")
        rows = c.fetchall()
        for i, (filename, embedding_blob) in enumerate(rows):
            embedding = np.frombuffer(embedding_blob, dtype=np.float32)
            idx.add_item(i, embedding)
        idx.build(10)
        idx.save(index_path)
        conn.close()
        print(f"  Annoy index saved ({len(rows)} items) → {index_path}")
    except (sqlite3.Error, OSError) as e:
        print(f"Error building Annoy index: {e}")

def process_domain(domain, model):
    dir_path = os.path.join(AUDIO_ROOT, domain)
    db_path = os.path.join(VECTOR_ROOT, f"{domain}_embeddings.db")
    idx_path = os.path.join(VECTOR_ROOT, f"{domain}_embeddings_index.ann")
    table_name = f"{domain}_embeddings"

    os.makedirs(os.path.dirname(db_path), exist_ok=True)

    data = extract_tags_from_flac(dir_path)
    if not data:
        return 0

    titles = [t for _, t, _, _ in data]
    embeddings = model.encode(titles, convert_to_numpy=True, normalize_embeddings=True, show_progress_bar=False)

    has_emoji = (domain == "paralanguage")
    embeddings_data = [
        (fn, t, d, e, emb)
        for (fn, t, d, e), emb in zip(data, embeddings)
    ]

    if os.path.exists(db_path):
        os.remove(db_path)
    conn = sqlite3.connect(db_path)
    c = conn.cursor()
    if has_emoji:
        c.execute(
            f"CREATE TABLE IF NOT EXISTS {table_name} (filename TEXT PRIMARY KEY, title TEXT, description TEXT, emoji TEXT, embedding BLOB)"
        )
    else:
        c.execute(
            f"CREATE TABLE IF NOT EXISTS {table_name} (filename TEXT PRIMARY KEY, title TEXT, description TEXT, embedding BLOB)"
        )
    conn.commit()
    conn.close()

    store_embeddings(db_path, table_name, embeddings_data, has_emoji=has_emoji)
    build_annoy_index(db_path, idx_path, table_name, dim=embeddings[0].shape[0])
    return len(data)

def run_rebuild():
    model_name = settings.VOICE_EMBED_MODEL
    print(f"Loading {model_name}...")
    model = SentenceTransformer(model_name)
    print(f"Model loaded on {model.device}")

    print(f"\n=== REBUILDING VECTORS ===\n")
    total = 0
    per_domain = []
    for dom in DOMAINS:
        print(f"--- {dom.upper()} ---")
        count = process_domain(dom, model)
        total += count
        per_domain.append(f"{dom}={count}")

    print(f"\n=== REBUILD SUMMARY ===")
    print(f"Total embeddings: {total}")
    print(f"Per domain: {', '.join(per_domain)}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="TTS cache audit and management")
    parser.add_argument("--dry-run", action="store_true", help="Audit duds without deleting")
    parser.add_argument("--clean", action="store_true", help="Delete dud FLAC files")
    parser.add_argument("--rebuild", action="store_true", help="Rebuild vector DBs + Annoy indices")
    args = parser.parse_args()

    if args.dry_run:
        run_clean(dry_run=True)
    elif args.clean:
        print("This will PERMANENTLY delete dud FLAC files.")
        confirm = input("Type 'yes' to confirm: ").strip().lower()
        if confirm == "yes":
            run_clean(dry_run=False)
        else:
            print("Cancelled.")
    elif args.rebuild:
        run_rebuild()
    else:
        while True:
            print("\n" + "=" * 50)
            print("  TTS CACHE & VECTOR MANAGEMENT")
            print("=" * 50)
            print("  1. Dry run — preview duds (no files deleted)")
            print("  2. Clean — delete dud FLAC files")
            print("  3. Rebuild vectors — regenerate DBs + Annoy indices")
            print("  4. Clean + Rebuild — delete duds, then rebuild")
            print("  5. Exit")
            print("=" * 50)
            choice = input("\nSelect option: ").strip()

            if choice == "1":
                run_clean(dry_run=True)
            elif choice == "2":
                confirm = input("  This will PERMANENTLY delete files. Type 'yes' to confirm: ").strip().lower()
                if confirm == "yes":
                    run_clean(dry_run=False)
                else:
                    print("  Cancelled.")
            elif choice == "3":
                run_rebuild()
            elif choice == "4":
                confirm = input("  This will PERMANENTLY delete dud files AND rebuild. Type 'yes' to confirm: ").strip().lower()
                if confirm == "yes":
                    run_clean(dry_run=False)
                    run_rebuild()
                else:
                    print("  Cancelled.")
            elif choice == "5":
                print("  Exiting.")
                break
            else:
                print("  Invalid option.")