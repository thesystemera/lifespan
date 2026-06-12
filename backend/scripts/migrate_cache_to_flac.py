"""One-time migration: convert all .mp3 cache files to .flac at 24kHz, update SQLite filenames.

Run BEFORE starting the server with the 24kHz-native code.
Domains: tts, impulse, paralanguage, interrupt, interject, breath, prelude, interlude, ambiance

Usage: python scripts/migrate_cache_to_flac.py [--dry-run] [--keep-mp3]
"""

import os
import sqlite3
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading

import numpy as np
import soundfile as sf
from pydub import AudioSegment
from pydub.exceptions import CouldntDecodeError

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "voice")
AUDIO_DIR = os.path.join(DATA_DIR, "audio")
VECTOR_DIR = os.path.join(DATA_DIR, "vector")
TARGET_SR = 24000
DOMAINS = ["tts", "impulse", "paralanguage", "interrupt", "interject", "breath", "prelude", "interlude", "ambiance"]

_print_lock = threading.Lock()

def _log(msg):
    with _print_lock:
        print(msg)

def convert_file(domain, mp3_name, dry_run=False, keep_mp3=False):
    audio_dir = os.path.join(AUDIO_DIR, domain)
    db_path = os.path.join(VECTOR_DIR, f"{domain}_embeddings.db")
    table_name = f"{domain}_embeddings"

    mp3_path = os.path.join(audio_dir, mp3_name)
    flac_name = mp3_name.rsplit(".", 1)[0] + ".flac"
    flac_path = os.path.join(audio_dir, flac_name)

    try:
        audio = AudioSegment.from_file(mp3_path, format="mp3")
        if audio.frame_rate != TARGET_SR:
            audio = audio.set_frame_rate(TARGET_SR)
        if audio.channels != 1:
            audio = audio.set_channels(1)

        samples = np.array(audio.get_array_of_samples(), dtype=np.int16)

        if not dry_run:
            sf.write(flac_path, samples, TARGET_SR, subtype="PCM_16", format="FLAC")

        if not dry_run and os.path.isfile(db_path):
            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    f"UPDATE {table_name} SET filename = ? WHERE filename = ?",
                    (flac_name, mp3_name),
                )
                conn.commit()
            finally:
                conn.close()

        if not dry_run and not keep_mp3:
            os.remove(mp3_path)

        _log(f"  [{domain}] {mp3_name} -> {flac_name}  ({len(samples) / TARGET_SR:.1f}s)")
        return True

    except (OSError, ValueError, RuntimeError, sqlite3.Error, CouldntDecodeError) as e:
        _log(f"  [{domain}] ERROR {mp3_name}: {e}")
        return False

def main():
    parser = argparse.ArgumentParser(description="Migrate voice cache from MP3 to FLAC")
    parser.add_argument("--dry-run", action="store_true", help="Preview only, no writes")
    parser.add_argument("--keep-mp3", action="store_true", help="Keep original .mp3 files")
    args = parser.parse_args()

    if args.dry_run:
        print("DRY RUN -- no files will be modified\n")

    all_jobs = []
    for domain in DOMAINS:
        audio_dir = os.path.join(AUDIO_DIR, domain)
        if not os.path.isdir(audio_dir):
            print(f"[{domain}] audio dir not found, skipping")
            continue
        mp3_files = [f for f in os.listdir(audio_dir) if f.lower().endswith(".mp3")]
        if not mp3_files:
            print(f"[{domain}] no .mp3 files, skipping")
            continue
        print(f"[{domain}] {len(mp3_files)} files")
        for mp3_name in mp3_files:
            all_jobs.append((domain, mp3_name))

    if not all_jobs:
        print("No files to convert.")
        return

    print(f"\nProcessing {len(all_jobs)} files across {len(DOMAINS)} domains...\n")

    converted = 0
    errors = 0
    with ThreadPoolExecutor(max_workers=16) as pool:
        futures = {pool.submit(convert_file, d, f, args.dry_run, args.keep_mp3): (d, f) for d, f in all_jobs}
        for future in as_completed(futures):
            if future.result():
                converted += 1
            else:
                errors += 1

    print(f"\nTotal: {converted} converted, {errors} errors")
    if args.dry_run:
        print("Dry run complete. Run without --dry-run to apply.")

if __name__ == "__main__":
    main()