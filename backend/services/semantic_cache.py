import asyncio
import hashlib
import inspect
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

import numpy as np

from services.vector_index import AnnoyVectorIndex


def normalise_ws(text: str) -> str:
    return " ".join(text.lower().split())


def md5_hex(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()


def trigram_similarity(a: str, b: str) -> float:
    def _trigrams(s: str) -> set[str]:
        s = "  " + s.lower() + " "
        return {s[i : i + 3] for i in range(len(s) - 2)}

    ta = _trigrams(a)
    tb = _trigrams(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / min(len(ta), len(tb))


async def embed_text(model, text: str) -> np.ndarray | None:
    if model is None:
        return None
    return await asyncio.to_thread(
        model.encode, text, convert_to_numpy=True, normalize_embeddings=True, show_progress_bar=False
    )


@dataclass
class SemanticMatch:
    key: str
    row: Any
    tier: str
    similarity: float
    trigram: float


async def match_semantic(
    index: AnnoyVectorIndex,
    embedding,
    *,
    semantic_threshold: float,
    trigram_threshold: float,
    resolve: Callable[[list[str]], dict[str, Any] | Awaitable[dict[str, Any]]],
    trigram_of: Callable[[Any], float],
    semantic_min_trigram: float = 0.0,
    fallback_ratio: float = 0.85,
    top_n: int = 10,
) -> SemanticMatch | None:
    """Run the shared two-tier cache cascade against a vector index.

    1. Semantic tier: nearest neighbour with cosine >= semantic_threshold and
       (when the caller demands a secondary gate) trigram >= semantic_min_trigram.
    2. Trigram fallback: only when the nearest neighbour is within
       fallback_ratio of the semantic threshold, the highest-trigram candidate
       above trigram_threshold wins.

    `resolve(keys)` maps candidate keys to caller-owned rows (DB rows or in-memory
    entries) and may be sync or async. `trigram_of(row)` scores a row against the
    query the caller is closing over.
    """
    if embedding is None:
        return None
    candidates = await index.query_async(embedding, top_n=top_n)
    if not candidates:
        return None

    keys = [key for key, _sim in candidates]
    resolved = resolve(keys)
    if inspect.isawaitable(resolved):
        resolved = await resolved
    rows = resolved or {}

    ranked = [(key, sim, rows[key]) for key, sim in candidates if key in rows]
    if not ranked:
        return None

    best_key, best_sim, best_row = ranked[0]
    best_trigram = trigram_of(best_row)

    if best_sim >= semantic_threshold and best_trigram >= semantic_min_trigram:
        return SemanticMatch(best_key, best_row, "semantic", best_sim, best_trigram)

    if best_sim >= semantic_threshold * fallback_ratio:
        scored = [(key, sim, row, trigram_of(row)) for key, sim, row in ranked]
        scored.sort(key=lambda item: item[3], reverse=True)
        key, sim, row, trigram = scored[0]
        if trigram > trigram_threshold:
            return SemanticMatch(key, row, "trigram", sim, trigram)

    return None
