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

    def hydrate(self, rows: list[tuple[str, bytes]]):
        with self._lock:
            self._index = AnnoyIndex(self.dim, self.metric)
            self._key_to_rowid.clear()
            self._rowid_to_key.clear()
            self._pending.clear()
            self._next_rowid = 0
            for key, emb_bytes in rows:
                if not emb_bytes:
                    continue
                emb = np.frombuffer(emb_bytes, dtype=np.float32)
                if emb.shape[0] != self.dim:
                    continue
                self._index.add_item(self._next_rowid, emb)
                self._key_to_rowid[key] = self._next_rowid
                self._rowid_to_key[self._next_rowid] = key
                self._next_rowid += 1
            if self._next_rowid > 0:
                self._index.build(self.tree_count)
                self._built = True
        logger.vector("%s: hydrated %d items", self.name, self._next_rowid)

    def add(self, key: str, embedding):
        if not isinstance(embedding, np.ndarray):
            embedding = np.asarray(embedding, dtype=np.float32)
        if embedding.dtype != np.float32:
            embedding = embedding.astype(np.float32)
        if embedding.shape[0] != self.dim:
            return
        with self._lock:
            self._pending.append((key, embedding))
            if len(self._pending) >= self.rebuild_threshold:
                self._rebuild_locked()

    def _rebuild_locked(self):
        new_index = AnnoyIndex(self.dim, self.metric)
        for rowid in range(self._next_rowid):
            try:
                vec = self._index.get_item_vector(rowid)
            except IndexError:
                continue
            new_index.add_item(rowid, vec)
        for key, emb in self._pending:
            new_index.add_item(self._next_rowid, emb)
            self._key_to_rowid[key] = self._next_rowid
            self._rowid_to_key[self._next_rowid] = key
            self._next_rowid += 1
        new_index.build(self.tree_count)
        self._index = new_index
        self._pending.clear()
        self._built = True
        logger.vector("%s: rebuilt index, %d items", self.name, self._next_rowid)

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
            rowid = self._key_to_rowid.pop(key, None)
            if rowid is not None:
                self._rowid_to_key.pop(rowid, None)
            self._pending = [(k, e) for k, e in self._pending if k != key]

    def size(self) -> int:
        with self._lock:
            return len(self._key_to_rowid) + len(self._pending)

    async def query_async(self, query_embedding, top_n: int = 10) -> list[tuple[str, float]]:
        return await asyncio.to_thread(self.query, query_embedding, top_n)

    async def add_async(self, key: str, embedding):
        await asyncio.to_thread(self.add, key, embedding)

    async def hydrate_async(self, rows: list[tuple[str, bytes]]):
        await asyncio.to_thread(self.hydrate, rows)
