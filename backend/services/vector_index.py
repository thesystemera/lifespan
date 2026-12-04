import asyncio
import threading
import numpy as np
from annoy import AnnoyIndex

from core.config import get_settings
from services import logger

_settings = get_settings()

class AnnoyVectorIndex:
    def __init__(
        self,
        name: str,
        dim: int,
        metric: str = "angular",
        rebuild_threshold: int | None = None,
        tree_count: int | None = None,
    ):
        rebuild_threshold = rebuild_threshold if rebuild_threshold is not None else _settings.VECTOR_REBUILD_THRESHOLD
        tree_count = tree_count if tree_count is not None else _settings.VECTOR_TREE_COUNT
        self.name = name
        self.dim = dim
        self.metric = metric
        self.rebuild_threshold = rebuild_threshold
        self.tree_count = tree_count
        self._index = AnnoyIndex(dim, metric)
        self._key_to_rowid: dict[str, int] = {}
        self._rowid_to_key: dict[int, str] = {}
        self._pending: list[tuple[str, np.ndarray]] = []
        self._lock = threading.Lock()
        self._next_rowid = 0
        self._built = False
        self._rebuilding = False
        self._generation = 0

    def hydrate(self, rows: list[tuple[str, bytes]]):
        new_index = AnnoyIndex(self.dim, self.metric)
        key_to_rowid: dict[str, int] = {}
        vectors: list[np.ndarray] = []
        for key, emb_bytes in rows:
            if not emb_bytes:
                continue
            emb = np.frombuffer(emb_bytes, dtype=np.float32)
            if emb.shape[0] != self.dim:
                continue
            if key in key_to_rowid:
                vectors[key_to_rowid[key]] = emb
                continue
            key_to_rowid[key] = len(vectors)
            vectors.append(emb)
        for rowid, emb in enumerate(vectors):
            new_index.add_item(rowid, emb)
        if vectors:
            new_index.build(self.tree_count)
        with self._lock:
            self._generation += 1
            self._index = new_index
            self._key_to_rowid = key_to_rowid
            self._rowid_to_key = {rowid: key for key, rowid in key_to_rowid.items()}
            self._pending.clear()
            self._next_rowid = len(vectors)
            self._built = bool(vectors)
            self._rebuilding = False
        logger.vector("%s: hydrated %d items", self.name, len(vectors))

    def _drop_key_locked(self, key: str):
        rowid = self._key_to_rowid.pop(key, None)
        if rowid is not None:
            self._rowid_to_key.pop(rowid, None)
        self._pending = [(k, e) for k, e in self._pending if k != key]

    def add(self, key: str, embedding):
        if not isinstance(embedding, np.ndarray):
            embedding = np.asarray(embedding, dtype=np.float32)
        if embedding.dtype != np.float32:
            embedding = embedding.astype(np.float32)
        if embedding.shape[0] != self.dim:
            return
        with self._lock:
            self._drop_key_locked(key)
            self._pending.append((key, embedding))
            if len(self._pending) < self.rebuild_threshold or self._rebuilding:
                return
            self._rebuilding = True
            generation = self._generation
            base_index = self._index if self._built else None
            live_rowids = sorted(self._rowid_to_key)
            base_count = self._next_rowid
            batch = list(self._pending)
        threading.Thread(
            target=self._rebuild,
            args=(generation, base_index, live_rowids, base_count, batch),
            name=f"annoy-rebuild-{self.name}",
            daemon=True,
        ).start()

    def _rebuild(self, generation: int, base_index, live_rowids: list[int], base_count: int, batch: list[tuple[str, np.ndarray]]):
        try:
            new_index = AnnoyIndex(self.dim, self.metric)
            if base_index is not None:
                for rowid in live_rowids:
                    new_index.add_item(rowid, base_index.get_item_vector(rowid))
            for offset, (_key, emb) in enumerate(batch):
                new_index.add_item(base_count + offset, emb)
            new_index.build(self.tree_count)
        except (IndexError, ValueError, RuntimeError) as e:
            with self._lock:
                self._rebuilding = False
            logger.warning("%s: index rebuild failed: %s", self.name, e)
            return
        with self._lock:
            self._rebuilding = False
            if generation != self._generation:
                return
            still_pending = {id(emb) for _key, emb in self._pending}
            batch_ids = {id(emb) for _key, emb in batch}
            for offset, (key, emb) in enumerate(batch):
                if id(emb) not in still_pending:
                    continue
                rowid = base_count + offset
                self._key_to_rowid[key] = rowid
                self._rowid_to_key[rowid] = key
            self._pending = [(k, e) for k, e in self._pending if id(e) not in batch_ids]
            self._index = new_index
            self._next_rowid = base_count + len(batch)
            self._built = True
            count = len(self._key_to_rowid)
        logger.vector("%s: rebuilt index, %d items", self.name, count)

    def query(self, query_embedding, top_n: int = 10, search_k: int = -1) -> list[tuple[str, float]]:
        if not isinstance(query_embedding, np.ndarray):
            query_embedding = np.asarray(query_embedding, dtype=np.float32)
        if query_embedding.dtype != np.float32:
            query_embedding = query_embedding.astype(np.float32)
        if query_embedding.shape[0] != self.dim:
            return []
        results: list[tuple[str, float]] = []
        with self._lock:
            if self._built and self._next_rowid > 0:
                fetch_n = max(top_n * 2, top_n + 5)
                ids = self._index.get_nns_by_vector(query_embedding, fetch_n, search_k=search_k)
                for rowid in ids:
                    key = self._rowid_to_key.get(rowid)
                    if key is None:
                        continue
                    vec = np.asarray(self._index.get_item_vector(rowid), dtype=np.float32)
                    sim = float(np.dot(query_embedding, vec))
                    results.append((key, sim))
            for key, emb in self._pending:
                sim = float(np.dot(query_embedding, emb))
                results.append((key, sim))
        results.sort(key=lambda x: x[1], reverse=True)
        return results[:top_n]

    def remove(self, key: str):
        with self._lock:
            self._drop_key_locked(key)

    def size(self) -> int:
        with self._lock:
            return len(self._key_to_rowid) + len(self._pending)

    async def query_async(self, query_embedding, top_n: int = 10) -> list[tuple[str, float]]:
        return await asyncio.to_thread(self.query, query_embedding, top_n)

    async def add_async(self, key: str, embedding):
        await asyncio.to_thread(self.add, key, embedding)

    async def hydrate_async(self, rows: list[tuple[str, bytes]]):
        await asyncio.to_thread(self.hydrate, rows)