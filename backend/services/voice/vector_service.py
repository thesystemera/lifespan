import os
import sqlite3
import random
import queue
import threading
import re
import asyncio
import numpy as np
from annoy import AnnoyIndex
from sentence_transformers import SentenceTransformer
from core.config import get_settings
from core.gpu import torch_device
from services import logger

settings = get_settings()

_SCHEMA_COLUMNS = ("emoji TEXT", "sequence_group TEXT", "sequence_index INTEGER")
_migrated_domains: set[str] = set()
_migrate_lock = threading.Lock()

def _resolve_future(future, result):
    if not future.done():
        future.set_result(result)

class VectorService:
    def __init__(self, embed_model=None):
        if embed_model is not None:
            self.model = embed_model
            logger.vector("VectorService: using shared embed model")
        else:
            logger.vector("VectorService: loading %s on %s...", settings.VOICE_EMBED_MODEL, torch_device())
            self.model = SentenceTransformer(settings.VOICE_EMBED_MODEL, device=torch_device())
            self.model.eval()

        self.indices = {}

        for dom in settings.VOICE_DOMAINS:
            idx_path = os.path.join(os.path.join(settings.VOICE_DATA_DIR, "vector"), f"{dom}_embeddings_index.ann")
            self.indices[dom] = self._load_annoy(idx_path)

        self._purge_dead_entries()
        self.rebuild_all()

        per_domain = ", ".join(f"{d}={self.indices[d].get_n_items()}" for d in settings.VOICE_DOMAINS)
        total = sum(i.get_n_items() for i in self.indices.values())
        logger.vector("VectorService: ready (%d items across %d domains - %s).", total, len(settings.VOICE_DOMAINS), per_domain)

        self._rng = random.Random()
        self._new_embeddings_log = {}
        self._log_lock = threading.Lock()
        self._request_queue = queue.Queue()
        self._worker_thread = threading.Thread(target=self._worker, daemon=True, name="vector-worker")
        self._worker_thread.start()

    @staticmethod
    def _load_annoy(path):
        index = AnnoyIndex(settings.VOICE_EMBED_DIM, 'angular')
        if os.path.exists(path):
            try:
                index.load(path)
            except OSError:
                logger.vector("Failed to load index %s (dimension mismatch? run rebuild to regenerate)", path)
        return index

    def rebuild_index(self, domain: str):
        idx = self.indices.get(domain)
        if idx is None:
            return
        conn = self._get_db_conn(domain)
        if conn is None:
            return
        c = conn.cursor()
        table_name = f"{domain}_embeddings"
        c.execute(f"SELECT rowid, embedding FROM {table_name}")
        rows = c.fetchall()
        conn.close()
        if not rows:
            return
        idx = AnnoyIndex(settings.VOICE_EMBED_DIM, 'angular')
        for rowid, emb_bytes in rows:
            embedding = np.frombuffer(emb_bytes, dtype=np.float32)
            idx.add_item(rowid - 1, embedding)
        idx.build(settings.VECTOR_TREE_COUNT)
        idx_path = os.path.join(os.path.join(settings.VOICE_DATA_DIR, "vector"), f"{domain}_embeddings_index.ann")
        idx.save(idx_path)
        self.indices[domain] = idx
        logger.vector("%s: rebuilt Annoy index (%d items)", domain, len(rows))

    def rebuild_all(self):
        for dom in settings.VOICE_DOMAINS:
            self.rebuild_index(dom)

    def _generate_embedding(self, text: str) -> np.ndarray:
        return self.model.encode(
            text,
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False,
        )

    @staticmethod
    def _get_db_conn(domain: str, create=False):
        db_path = os.path.join(os.path.join(settings.VOICE_DATA_DIR, "vector"), f"{domain}_embeddings.db")
        if not os.path.exists(db_path) and not create:
            return None
        conn = sqlite3.connect(db_path)
        table_name = f"{domain}_embeddings"
        if create:
            conn.execute(
                f'''CREATE TABLE IF NOT EXISTS {table_name} (
                    filename TEXT PRIMARY KEY, title TEXT, description TEXT, embedding BLOB,
                    emoji TEXT, sequence_group TEXT, sequence_index INTEGER
                )'''
            )
            conn.commit()
        if domain not in _migrated_domains:
            with _migrate_lock:
                existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table_name})")}
                if existing:
                    for column_sql in _SCHEMA_COLUMNS:
                        if column_sql.split()[0] not in existing:
                            conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_sql}")
                    conn.commit()
                    _migrated_domains.add(domain)
        return conn

    def save_embedding(self, filename: str, title: str, description: str, domain: str,
                       emoji: str = "", sequence_group: str | None = None, sequence_index: int | None = None):
        title = " ".join(str(title or "").split())
        description = " ".join(str(description or title).split())
        if not title or not domain:
            return

        try:
            embedding = self._generate_embedding(title)
            conn = self._get_db_conn(domain, create=True)
            if conn:
                c = conn.cursor()
                table_name = f"{domain}_embeddings"
                c.execute(
                    f"INSERT OR REPLACE INTO {table_name} "
                    f"(filename, title, description, emoji, embedding, sequence_group, sequence_index) "
                    f"VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (os.path.basename(filename), title, description, emoji or None,
                     embedding.tobytes(), sequence_group, sequence_index),
                )
                conn.commit()
                conn.close()

            with self._log_lock:
                domain_log = self._new_embeddings_log.setdefault(domain, [])
                domain_log.append((os.path.basename(filename), title, description, embedding,
                                   emoji or "", sequence_group, sequence_index))
                if len(domain_log) >= settings.VECTOR_REBUILD_THRESHOLD:
                    self.rebuild_index(domain)
                    self._new_embeddings_log[domain] = []

            seq_suffix = f" seq={sequence_group}:{sequence_index}" if sequence_group is not None else ""
            logger.vector("%s: embedded %s -> %s%s", domain, logger.preview(title, limit=40),
                          logger.preview(description, limit=40), seq_suffix)
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as e:
            logger.error("vector embed failed (%s): %s", domain, e)

    def delete_embedding(self, filename: str, domain: str):
        with self._log_lock:
            domain_log = self._new_embeddings_log.get(domain)
            if domain_log:
                self._new_embeddings_log[domain] = [entry for entry in domain_log if entry[0] != filename]
        try:
            conn = self._get_db_conn(domain)
        except sqlite3.Error:
            return
        if not conn:
            return
        try:
            table_name = f"{domain}_embeddings"
            conn.execute(f"DELETE FROM {table_name} WHERE filename = ?", (filename,))
            conn.commit()
            logger.vector("%s: deleted stale embedding %s", domain, filename)
        except sqlite3.Error:
            pass
        finally:
            conn.close()

    def _purge_dead_entries(self):
        audio_root = os.path.join(settings.VOICE_DATA_DIR, "audio")
        total_deleted = 0
        for domain in settings.VOICE_DOMAINS:
            conn = self._get_db_conn(domain)
            if conn is None:
                continue
            c = conn.cursor()
            table_name = f"{domain}_embeddings"
            c.execute(f"SELECT filename FROM {table_name}")
            rows = c.fetchall()
            dead = []
            for (filename,) in rows:
                file_path = os.path.join(audio_root, domain, filename)
                if not os.path.exists(file_path):
                    dead.append(filename)
            for filename in dead:
                c.execute(f"DELETE FROM {table_name} WHERE filename = ?", (filename,))
            conn.commit()
            remaining = len(rows) - len(dead)
            if dead:
                logger.vector("%s: purged %d dead embedding(s) (%d remain)", domain, len(dead), remaining)
            total_deleted += len(dead)
            conn.close()
        if total_deleted:
            logger.vector("purge complete: %d dead embedding(s) across all domains", total_deleted)

    async def query(self, text, domain, top_n=5, threshold=0.0, force_best=False):
        future = asyncio.get_running_loop().create_future()
        self._request_queue.put((text, domain, top_n, threshold, force_best, future))
        return await future

    def _worker(self):
        while True:
            item = self._request_queue.get()
            if item is None:
                break
            text, domain, top_n, threshold, force_best, future = item
            try:
                if domain not in self.indices:
                    result = []
                    logger.vector("%s: %s -> unknown domain", domain, logger.preview(text, limit=60))
                else:
                    query_embedding = self._generate_embedding(text)
                    index = self.indices[domain]
                    item_ids = (
                        index.get_nns_by_vector(query_embedding, top_n * 10)
                        if index.get_n_items() > 0
                        else []
                    )

                    results = []
                    best_miss = None
                    conn = self._get_db_conn(domain) if item_ids else None
                    if conn:
                        table_name = f"{domain}_embeddings"
                        placeholders = ",".join("?" * len(item_ids))
                        try:
                            rows = conn.execute(
                                f"SELECT filename, title, description, emoji, embedding, sequence_group, sequence_index "
                                f"FROM {table_name} WHERE rowid IN ({placeholders})",
                                [item_id + 1 for item_id in item_ids],
                            ).fetchall()
                        finally:
                            conn.close()
                        for row in rows:
                            if row:
                                filename, title, description, emoji, embedding_bytes, seq_group, seq_index = row
                                title = title or os.path.basename(filename)
                                description = description or title
                                embedding = np.frombuffer(embedding_bytes, dtype=np.float32)
                                norm = np.linalg.norm(embedding)
                                if norm > 0:
                                    embedding = embedding / norm
                                similarity = float(np.dot(query_embedding, embedding))

                                result_row = (filename, title, description, similarity, emoji or '', seq_group, seq_index)
                                if similarity >= threshold or force_best:
                                    results.append(result_row)

                                if best_miss is None or similarity > best_miss[3]:
                                    best_miss = result_row

                    with self._log_lock:
                        for log_entry in self._new_embeddings_log.get(domain, []):
                            log_filename, log_title, log_description, log_embedding, log_emoji, log_group, log_index = log_entry
                            log_title = log_title or os.path.basename(log_filename)
                            log_description = log_description or log_title
                            log_emb_norm = log_embedding / np.linalg.norm(log_embedding) if np.linalg.norm(log_embedding) > 0 else log_embedding
                            similarity = float(np.dot(query_embedding, log_emb_norm))

                            log_row = (log_filename, log_title, log_description, similarity, log_emoji or '', log_group, log_index)
                            if similarity >= threshold or force_best:
                                results.append(log_row)

                            if best_miss is None or similarity > best_miss[3]:
                                best_miss = log_row

                    if not results:
                        result = []
                        best_label = str(best_miss[1]) if best_miss and best_miss[1] else (os.path.basename(best_miss[0]) if best_miss else "")
                        best_sim = f" sim={best_miss[3]:.2f}" if best_miss else ""
                        if item_ids:
                            logger.vector("%s: %s -> miss (%s%s)", domain, logger.preview(text, limit=60), best_label, best_sim)
                        else:
                            logger.vector("%s: %s -> miss, index empty (%s%s)", domain, logger.preview(text, limit=60), best_label, best_sim)
                    else:
                        results.sort(key=lambda x: x[3], reverse=True)
                        if domain in settings.VOICE_BEST_MATCH_DOMAINS:
                            result = results[:10]
                        else:
                            result = results[:5]
                        top = result[0]
                        matched_text = str(top[2]) if top[2] else (str(top[1]) if top[1] else os.path.basename(top[0]))
                        emoji = top[4] if len(top) > 4 else ''
                        logger.vector(
                            "%s: %s -> hit %s %s sim=%.2f (%d results)",
                            domain, logger.preview(text, limit=60), logger.preview(matched_text, limit=60),
                            emoji, top[3], len(result),
                        )
            except (OSError, ValueError, RuntimeError, sqlite3.Error) as e:
                logger.error("vector query failed (%s): %s", domain, e)
                result = []

            loop = future.get_loop()
            if not loop.is_closed():
                loop.call_soon_threadsafe(_resolve_future, future, result)

    async def render_paralanguage_emojis(self, text: str) -> str:
        tags = [(m.start(), m.end(), m.group(1).strip()) for m in re.finditer(r'~([^~\n]+)~', text)]
        if not tags:
            return text

        async def _lookup(tag):
            try:
                matches = await self.query(tag, domain="paralanguage", force_best=True)
            except (OSError, RuntimeError, ValueError):
                return ""
            if matches and len(matches[0]) > 4:
                return matches[0][4] or ""
            return ""

        replacements = await asyncio.gather(*[_lookup(tag) for _, _, tag in tags])

        for (start, end, _), repl in reversed(list(zip(tags, replacements))):
            text = text[:start] + repl + text[end:]
        return text

    def get_common_generated_responses(self, domain: str, limit: int = 5, min_count: int = 2):
        if domain not in settings.VOICE_DOMAINS or limit <= 0:
            return []
        conn = self._get_db_conn(domain)
        if conn is None:
            return []
        try:
            c = conn.cursor()
            table_name = f"{domain}_embeddings"
            c.execute(
                f"""
                SELECT description, COUNT(*) AS count
                FROM {table_name}
                WHERE description IS NOT NULL
                  AND TRIM(description) != ''
                  AND UPPER(TRIM(description)) != 'SILENCE'
                GROUP BY description
                HAVING COUNT(*) >= ?
                ORDER BY count DESC, description ASC
                LIMIT ?
                """,
                (min_count, limit),
            )
            return [{"text": row[0], "count": int(row[1])} for row in c.fetchall()]
        except (sqlite3.OperationalError, sqlite3.DatabaseError):
            return []
        finally:
            conn.close()

    _FALLBACK_PARALANGUAGE_TAGS = [
        "laughs", "sighs", "chuckles", "groans", "scoffs",
        "clears throat", "whispers", "gasps", "yawns", "snickers",
    ]

    def get_random_paralanguage_tags(self, num_tags=10):
        conn = self._get_db_conn("paralanguage")
        all_tags = []
        if conn:
            c = conn.cursor()
            c.execute("SELECT title FROM paralanguage_embeddings")
            all_tags = [row[0] for row in c.fetchall() if row[0]]
            conn.close()
        if not all_tags:
            all_tags = self._FALLBACK_PARALANGUAGE_TAGS
        random.shuffle(all_tags)
        selected = [all_tags.pop() for _ in range(min(num_tags, len(all_tags)))]
        return (
            "Use paralanguage tags only when applicable. Wrap each tag in tildes. "
            "Paralanguage examples:\n"
        ) + "\n".join([f"~{tag}~" for tag in selected])