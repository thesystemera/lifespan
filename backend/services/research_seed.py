import asyncio
import hashlib
import json
import os
import re as _re
import time
import aiofiles
import numpy as np
import torch

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field
from sentence_transformers import SentenceTransformer
from sqlalchemy import select, func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from services.llm_service import LLMTask, llm_domain_name, llm_generate
from db.database import async_session_maker
from models import health_record as health_models
from models.autocomplete import AutocompleteCache
from services import logger
from services.health_utils import normalise_name
from services.vector_index import AnnoyVectorIndex

def _parse_dosage_hints(research) -> tuple[str | None, float | None, str | None]:
    if isinstance(research, dict):
        formulations = research.get("formulations", [])
        dosage_text = research.get("typical_dosage", "")
        form = None
        if formulations and len(formulations) > 0:
            form = formulations[0].get("form") if isinstance(formulations[0], dict) else None
    else:
        formulations = research.formulations
        dosage_text = research.typical_dosage or ""
        form = None
        if formulations and len(formulations) > 0:
            form = formulations[0].get("form")

    dose_mg = None
    freq = None
    if dosage_text:
        m = _re.search(r"(\d{2,4})\s*(?:-{1,2}\s*\d{2,4}\s*)?mg", str(dosage_text).replace(",", ""))
        if m:
            dose_mg = float(m.group(1))
        if _re.search(r"twice[\s-]?(daily|a\s*day)", str(dosage_text), _re.IGNORECASE):
            freq = "twice_daily"
        elif _re.search(r"(daily|per\s*day|/day)", str(dosage_text), _re.IGNORECASE):
            freq = "daily"
        elif _re.search(r"weekly|/week", str(dosage_text), _re.IGNORECASE):
            freq = "weekly"
        elif _re.search(r"as\s*needed|prn", str(dosage_text), _re.IGNORECASE):
            freq = "as_needed"

    return form, dose_mg, freq

def _get_research_model(category: str):
    cfg = CATEGORY_CONFIGS.get(category)
    model_name = cfg.get("research_model") if cfg else None
    if not model_name:
        return None
    return getattr(health_models, model_name, None)

class EntitySuggestion(BaseModel):
    name: str = Field(description="Display name including common brand/form names")
    canonical: str = Field(description="Canonical scientific name")
    aliases: list[str] = Field(default_factory=list, description="Common alternative names and spellings")
    description: str = Field(description="One-line primary use or function")
    suggested_rating: str | None = Field(default=None, description="Rough evidence rating: Strong, Moderate, Limited, or Insufficient")
    suggested_form: str | None = Field(default=None, description="Formulation (supplement/medication), route (medication), or null (diagnosis)")
    suggested_dose_mg: float | None = Field(default=None, description="Most common single dose in mg, if applicable")
    suggested_frequency: str | None = Field(default=None, description="Typical frequency: daily, twice_daily, weekly, as_needed, if applicable")

class InitialResearchResult(BaseModel):
    suggestions: list[EntitySuggestion] = Field(description="Ordered by likelihood, most likely first")

SUPPLEMENT_PROMPT = (
    "You are a supplement name initial-research engine. "
    "Given a partial or complete supplement name (possibly misspelled), "
    "return the most likely supplement matches.\n\n"
    "Rules:\n"
    "- Complete partial names intelligently (e.g. \"gly\" -> Glycine, GlyNAC)\n"
    "- Correct obvious misspellings (e.g. \"glisin\" -> Glycine)\n"
    "- Include common alternative forms and brand names\n"
    "- Return the canonical scientific name in the canonical field\n"
    "- Include common alternative names and spellings in the aliases field "
    "(e.g. for Glycine include [\"Glicina\", \"Aminoacetic acid\"])\n"
    "- Provide a brief one-line description of what the supplement is used for\n"
    "- suggested_rating: rough evidence quality — one of 'Strong', 'Moderate', 'Limited', 'Insufficient'. "
    "Base this on your knowledge of clinical research. Strong = multiple large RCTs/meta-analyses confirm benefit. "
    "Moderate = some RCT evidence but mixed or small studies. Limited = mostly in vitro, animal, or observational data. "
    "Insufficient = anecdotal or no meaningful clinical evidence. Use null if genuinely unsure.\n"
    "- suggested_form: the most common formulation (e.g. 'Softgel', 'glycinate', 'MK-7', 'citrate'). Use null if unknown.\n"
    "- suggested_dose_mg: the most common single dose in milligrams as a number (e.g. 500, 1000). Use null if unknown.\n"
    "- suggested_frequency: typical use frequency when there is a common practical default "
    "such as daily, twice_daily, weekly, or as_needed. Use null only if frequency genuinely varies too much.\n"
    "- Order by likelihood, most likely first\n"
    "- If the input does not match any known supplement, return an empty list"
)

MEDICATION_PROMPT = (
    "You are a medication name initial-research engine. "
    "Given a partial or complete medication name (possibly misspelled), "
    "return the most likely medication matches.\n\n"
    "Rules:\n"
    "- Complete partial names intelligently (e.g. \"metfor\" -> Metformin, \"atorv\" -> Atorvastatin)\n"
    "- Correct obvious misspellings (e.g. \"metformine\" -> Metformin)\n"
    "- Include both generic and common brand names\n"
    "- Return the generic/canonical name in the canonical field, brand name in name field\n"
    "- Include common brand names and generic synonyms in the aliases field "
    "(e.g. for Metformin include [\"Glucophage\", \"Fortamet\", \"Riomet\"])\n"
    "- Provide a brief one-line description of what the medication is used for\n"
    "- suggested_rating: rough evidence quality — one of 'Strong', 'Moderate', 'Limited', 'Insufficient'. "
    "Base this on your knowledge of clinical evidence. Strong = first-line therapy per major guidelines, "
    "large RCTs/meta-analyses. Moderate = established but not first-line, or some conflicting evidence. "
    "Limited = narrow indication, mostly observational data. Insufficient = experimental or very limited evidence.\n"
    "- suggested_form: the most common route/administration (e.g. 'Oral tablet', 'IV', 'Topical', 'Inhaled'). Use null if unknown.\n"
    "- suggested_dose_mg: the most common starting or typical dose in milligrams as a number (e.g. 500, 10). Use null if unknown.\n"
    "- suggested_frequency: typical dosing frequency — one of 'daily', 'twice_daily', 'weekly', 'as_needed'. Use null if unknown.\n"
    "- Order by likelihood, most likely first\n"
    "- If the input does not match any known medication, return an empty list"
)

DIAGNOSIS_PROMPT = (
    "You are a medical diagnosis/condition initial-research engine. "
    "Given a partial or complete condition name (possibly misspelled), "
    "return the most likely diagnosis matches.\n\n"
    "Rules:\n"
    "- Complete partial names intelligently (e.g. \"type 2 dia\" -> Type 2 Diabetes Mellitus)\n"
    "- Correct obvious misspellings (e.g. \"diabetees\" -> Diabetes Mellitus)\n"
    "- Include both common and formal medical names\n"
    "- Return the canonical medical name in the canonical field\n"
    "- Include common alternative names, abbreviations, and lay terms in the aliases field "
    "(e.g. for Type 2 Diabetes include [\"T2DM\", \"Adult-onset diabetes\", \"Non-insulin dependent diabetes\"])\n"
    "- Provide a brief one-line description of the condition\n"
    "- suggested_rating: rough evidence strength for current understanding — one of 'Strong', 'Moderate', 'Limited', 'Insufficient'. "
    "This reflects how well-established the condition's pathophysiology/treatment is, not severity. "
    "Strong = well-characterized, clear diagnostic criteria, established treatment guidelines. "
    "Moderate = understood but some areas still debated. Limited = rare disease, limited research. "
    "Insufficient = poorly understood or newly recognized.\n"
    "- Leave suggested_form, suggested_dose_mg, and suggested_frequency as null — these don't apply to diagnoses.\n"
    "- Order by likelihood, most likely first\n"
    "- If the input does not match any known condition, return an empty list"
)

CATEGORY_CONFIGS = {
    "supplements": {
        "system_prompt": SUPPLEMENT_PROMPT,
        "response_schema": InitialResearchResult,
        "normalizer": normalise_name,
        "research_model": "SupplementResearch",
    },
    "medications": {
        "system_prompt": MEDICATION_PROMPT,
        "response_schema": InitialResearchResult,
        "normalizer": normalise_name,
        "research_model": "MedicationResearch",
    },
    "diagnoses": {
        "system_prompt": DIAGNOSIS_PROMPT,
        "response_schema": InitialResearchResult,
        "normalizer": normalise_name,
        "research_model": "DiagnosisResearch",
    },
}

class InitialResearchService:
    def __init__(self):
        self.model: Optional[SentenceTransformer] = None
        self.cache: dict[str, dict] = {}
        self.indices: dict[str, AnnoyVectorIndex] = {}
        self.exact_hits = 0
        self.semantic_hits = 0
        self.trigram_hits = 0
        self.llm_calls = 0
        self._write_lock = asyncio.Lock()
        self._initialized = False

    def _get_index(self, category: str) -> AnnoyVectorIndex:
        idx = self.indices.get(category)
        if idx is None:
            idx = AnnoyVectorIndex(
                name=f"autocomplete:{category}",
                dim=get_settings().AUTOCOMPLETE_EMBED_DIM,
            )
            self.indices[category] = idx
        return idx

    async def _hydrate_indices(self):
        by_category: dict[str, list[tuple[str, bytes]]] = {}
        for query_hash, entry in self.cache.items():
            emb = entry.get("embedding")
            cat = entry.get("category")
            if emb is None or not cat:
                continue
            arr = emb if isinstance(emb, np.ndarray) else np.asarray(emb, dtype=np.float32)
            by_category.setdefault(cat, []).append((query_hash, arr.astype(np.float32).tobytes()))
        for cat, rows in by_category.items():
            await self._get_index(cat).hydrate_async(rows)

    async def initialize(self, embed_model=None):
        if self._initialized:
            return

        _settings = get_settings()
        data_dir = _settings.AUTOCOMPLETE_DATA_DIR
        cache_dir = os.path.join(data_dir, "cache")
        for d in [data_dir, cache_dir]:
            await asyncio.to_thread(os.makedirs, d, exist_ok=True)

        if embed_model is not None:
            self.model = embed_model
            logger.cache("InitialResearch: using shared embed model")
        else:
            device = str(torch.device('cuda'))
            logger.cache("InitialResearch: loading %s on %s...", _settings.AUTOCOMPLETE_EMBED_MODEL, device)
            self.model = await asyncio.to_thread(
                SentenceTransformer, _settings.AUTOCOMPLETE_EMBED_MODEL, device=device
            )
            self.model.eval()

        await self._load_cache_from_db()
        await self._import_json_backups(cache_dir)
        await self._hydrate_indices()

        logger.cache(
            "InitialResearch ready - %d cached queries (%d exact / %d semantic / %d trigram / %d LLM)",
            len(self.cache), self.exact_hits, self.semantic_hits, self.trigram_hits, self.llm_calls,
        )
        self._initialized = True

    async def _load_cache_from_db(self):
        try:
            async with async_session_maker() as db:
                result = await db.execute(select(AutocompleteCache))
                rows = result.scalars().all()
                for row in rows:
                    self.cache[row.query_hash] = {
                        "query_text": row.query_text,
                        "category": row.category,
                        "embedding": np.frombuffer(bytes(row.embedding), dtype=np.float32)
                        if row.embedding else None,
                        "suggestions": row.suggestions,
                        "source": row.source,
                        "created_at": row.created_at,
                        "times_reused": row.times_reused,
                        "last_used": row.last_used,
                    }
            logger.cache("InitialResearch: loaded %d entries from PostgreSQL", len(rows))
        except (OSError, ValueError, RuntimeError) as e:
            logger.error("InitialResearch DB load failed: %s", e)

    async def _import_json_backups(self, cache_dir: str):
        try:
            files = await asyncio.to_thread(
                lambda: sorted(
                    [f for f in os.listdir(cache_dir) if f.endswith(".json")],
                    reverse=True,
                )
            )
        except (OSError, ValueError):
            return

        imported = 0
        for filename in files:
            filepath = os.path.join(cache_dir, filename)
            try:
                with open(filepath, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, ValueError, json.JSONDecodeError):
                continue

            query_text = data.get("query_text", "")
            category = data.get("category", "supplements")
            query_hash = self._hash_query(query_text, category)
            if not query_text or query_hash in self.cache:
                continue
            suggestions = data.get("suggestions", [])

            embedding = None
            if self.model and query_text:
                embedding = await self._embed(query_text)

            self.cache[query_hash] = {
                "query_text": query_text,
                "category": category,
                "embedding": embedding,
                "suggestions": suggestions,
                "source": "json_import",
                "created_at": data.get("created_at", time.time()),
                "times_reused": data.get("times_reused", 0),
                "last_used": data.get("last_used", time.time()),
            }
            imported += 1

        if imported:
            logger.cache("InitialResearch: imported %d entries from JSON backups", imported)

    async def _embed(self, text: str) -> np.ndarray:
        return await asyncio.to_thread(
            self.model.encode,
            text,
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False,
        )

    def _hash_query(self, query: str, category: str) -> str:
        return hashlib.md5(f"{category}:{normalise_name(query)}".encode()).hexdigest()

    @staticmethod
    def _trigram_similarity(a: str, b: str) -> float:
        def _trigrams(s):
            s = "  " + s.lower() + " "
            return {s[i : i + 3] for i in range(len(s) - 2)}

        ta = _trigrams(a)
        tb = _trigrams(b)
        if not ta or not tb:
            return 0.0
        return len(ta & tb) / min(len(ta), len(tb))

    async def suggest(
        self,
        query: str,
        category: str,
        db: AsyncSession,
        limit: int = 5,
    ) -> dict:
        _settings = get_settings()
        query = query.strip()
        if not query or len(query) < _settings.AUTOCOMPLETE_MIN_QUERY_LENGTH:
            return {"suggestions": [], "meta": {"source": "too_short"}}

        cfg = CATEGORY_CONFIGS.get(category)
        if not cfg:
            return {"suggestions": [], "meta": {"source": "unknown_category"}}

        norm = cfg["normalizer"](query) if cfg.get("normalizer") else query.lower().strip()
        if not norm:
            return {"suggestions": [], "meta": {"source": "empty_after_normalize"}}

        t0 = time.perf_counter()

        if _settings.AUTOCOMPLETE_ENABLE_DB_PREFIX:
            db_results = await self._db_prefix_search(norm, category, db, limit)
            if db_results:
                enriched = await self._enrich_with_research(db_results, category, db)
                return {
                    "suggestions": enriched[:limit],
                    "meta": {
                        "source": "db_prefix",
                        "query_ms": round((time.perf_counter() - t0) * 1000, 1),
                    },
                }

        query_hash = self._hash_query(norm, category)

        cached = self.cache.get(query_hash)
        if cached and cached.get("category") == category:
            cached["times_reused"] += 1
            cached["last_used"] = time.time()
            self.exact_hits += 1
            self._update_db_stats_async(query_hash, cached)
            enriched = await self._enrich_with_research(cached["suggestions"], category, db)
            self._log_stats()
            return {
                "suggestions": enriched[:limit],
                "meta": {
                    "source": "cache",
                    "cache_hit": "exact",
                    "reused": cached["times_reused"],
                    "query_ms": round((time.perf_counter() - t0) * 1000, 1),
                },
            }

        if self.model and self.cache:
            query_embedding = await self._embed(norm)

            is_short = len(norm) <= _settings.AUTOCOMPLETE_SHORT_QUERY_LENGTH
            threshold = (
                _settings.AUTOCOMPLETE_CACHE_SHORT_SIMILARITY_THRESHOLD
                if is_short
                else _settings.AUTOCOMPLETE_CACHE_SIMILARITY_THRESHOLD
            )

            candidates = await self._get_index(category).query_async(query_embedding, top_n=10)
            best_match = None
            best_similarity = 0.0
            best_hash = None
            if candidates:
                best_hash, best_similarity = candidates[0]
                best_match = self.cache.get(best_hash)

            if best_match and best_similarity >= threshold:
                best_match["times_reused"] += 1
                best_match["last_used"] = time.time()
                self.semantic_hits += 1
                self._update_db_stats_async(best_hash, best_match)
                enriched = await self._enrich_with_research(best_match["suggestions"], category, db)
                self._log_stats()
                return {
                    "suggestions": enriched[:limit],
                    "meta": {
                        "source": "cache",
                        "cache_hit": "semantic",
                        "matched_query": best_match["query_text"],
                        "similarity": round(best_similarity, 4),
                        "query_ms": round((time.perf_counter() - t0) * 1000, 1),
                    },
                }

            if best_match and best_similarity >= threshold * 0.85:
                for cache_hash, _ in candidates:
                    cached = self.cache.get(cache_hash)
                    if not cached or cached.get("category") != category:
                        continue
                    trigram_sim = self._trigram_similarity(norm, cached["query_text"])
                    if trigram_sim > 0.80:
                        cached["times_reused"] += 1
                        cached["last_used"] = time.time()
                        self.trigram_hits += 1
                        self._update_db_stats_async(cache_hash, cached)
                        enriched = await self._enrich_with_research(cached["suggestions"], category, db)
                        self._log_stats()
                        return {
                            "suggestions": enriched[:limit],
                            "meta": {
                                "source": "cache",
                                "cache_hit": "trigram",
                                "matched_query": cached["query_text"],
                                "trigram_sim": round(trigram_sim, 4),
                                "query_ms": round((time.perf_counter() - t0) * 1000, 1),
                            },
                        }

        self.llm_calls += 1
        suggestions, llm_provider = await self._llm_generate(norm, category, cfg, limit)

        await self._save_to_cache(norm, category, suggestions, db, source=llm_provider)

        enriched = await self._enrich_with_research(suggestions, category, db)
        self._log_stats()
        return {
            "suggestions": enriched[:limit],
            "meta": {
                "source": "llm",
                "query_ms": round((time.perf_counter() - t0) * 1000, 1),
            },
        }

    async def _db_prefix_search(self, query: str, category: str, db: AsyncSession, limit: int) -> list[dict]:
        model = _get_research_model(category)
        if not model:
            return []

        try:
            result = await db.execute(
                select(model.canonical_name, model.aliases)
                .where(model.canonical_name.ilike(f"{query}%"))
                .limit(limit)
            )
            rows = result.all()
        except (OSError, ValueError, RuntimeError):
            return []

        suggestions = []
        for canonical_name, aliases in rows:
            suggestions.append({
                "name": canonical_name,
                "canonical": canonical_name,
                "description": "",
            })
            for alias in (aliases or [])[:2]:
                if alias.lower() != canonical_name.lower():
                    suggestions.append({
                        "name": alias,
                        "canonical": canonical_name,
                        "description": "",
                    })
        return suggestions[:limit]

    async def _llm_generate(self, query: str, category: str, cfg: dict, limit: int) -> tuple[list[dict], str]:
        _settings = get_settings()
        suggestions = await self._run_autocomplete_research(query, category, cfg, limit)
        return suggestions, llm_domain_name(_settings.LLM_AUTOCOMPLETE).lower()

    async def _run_autocomplete_research(self, query: str, category: str, cfg: dict, limit: int) -> list[dict]:
        _settings = get_settings()
        system_prompt = cfg["system_prompt"]
        category_label = {
            "supplements": "supplement",
            "medications": "medication",
            "diagnoses": "diagnosis or condition",
        }.get(category, "health entity")
        user_prompt = f'The user typed "{query}" in a {category_label} search. What {category_label}(s) are they looking for?'

        try:
            raw = await llm_generate(
                spec=_settings.LLM_AUTOCOMPLETE,
                system=system_prompt,
                prompt=user_prompt,
                json_mode=True,
                response_schema=InitialResearchResult,
                task=f"{LLMTask.AUTOCOMPLETE.value}.{category}",
            )

            text = raw.strip() if raw else ""
            if not text:
                return []

            data = json.loads(text)
            raw_suggestions = data.get("suggestions", [])
            return [
                {
                    "name": s.get("name", s.get("canonical", "")),
                    "canonical": s.get("canonical", s.get("name", "")),
                    "aliases": s.get("aliases", []),
                    "description": s.get("description", ""),
                    "suggested_rating": s.get("suggested_rating"),
                    "suggested_form": s.get("suggested_form"),
                    "suggested_dose_mg": s.get("suggested_dose_mg"),
                    "suggested_frequency": s.get("suggested_frequency"),
                }
                for s in raw_suggestions[:limit]
            ]

        except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as e:
            logger.error("InitialResearch LLM failed: %s", e)
            return []

    async def _save_to_cache(
        self, query: str, category: str, suggestions: list[dict], db: AsyncSession, source: str = "llm"
    ):
        _settings = get_settings()
        query_hash = self._hash_query(query, category)
        current_time = time.time()

        embedding = None
        if self.model:
            embedding = await self._embed(query)

        entry = {
            "query_text": query,
            "category": category,
            "embedding": embedding,
            "suggestions": suggestions,
            "source": source,
            "created_at": current_time,
            "times_reused": 0,
            "last_used": current_time,
        }

        async with self._write_lock:
            self.cache[query_hash] = entry
        if embedding is not None:
            await self._get_index(category).add_async(query_hash, embedding)

        try:
            stmt = pg_insert(AutocompleteCache).values(
                query_hash=query_hash,
                query_text=query,
                category=category,
                embedding=embedding.tobytes() if embedding is not None else None,
                suggestions=suggestions,
                source=source,
                created_at=current_time,
                times_reused=0,
                last_used=current_time,
            ).on_conflict_do_update(
                index_elements=["query_hash"],
                set_={
                    "query_text": query,
                    "category": category,
                    "embedding": embedding.tobytes() if embedding is not None else None,
                    "suggestions": suggestions,
                    "source": source,
                    "last_used": current_time,
                },
            )
            await db.execute(stmt)
            await db.commit()
        except Exception as e:
            try:
                await db.rollback()
            except (OSError, RuntimeError):
                pass
            logger.error("InitialResearch cache save failed for %s: %s", logger.preview(query, limit=60), e)

        if _settings.AUTOCOMPLETE_JSON_BACKUPS_ENABLED:
            await self._save_json_backup(query_hash, query, category, suggestions, current_time)

        logger.cache("InitialResearch: cached %s -> %d suggestions", logger.preview(query, limit=60), len(suggestions))

    async def _save_json_backup(
        self, query_hash: str, query: str, category: str,
        suggestions: list[dict], created_at: float,
    ):
        _settings = get_settings()
        timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        filename = f"{timestamp}_{query_hash[:8]}.json"
        filepath = os.path.join(_settings.AUTOCOMPLETE_DATA_DIR, "cache", filename)

        data = {
            "query_hash": query_hash,
            "query_text": query,
            "category": category,
            "suggestions": suggestions,
            "created_at": created_at,
            "times_reused": 0,
            "last_used": created_at,
        }

        try:
            async with aiofiles.open(filepath, "w", encoding="utf-8") as f:
                await f.write(json.dumps(data, indent=2, ensure_ascii=False))
        except (OSError, ValueError, RuntimeError):
            pass

    async def _enrich_with_research(self, suggestions: list[dict], category: str, db: AsyncSession) -> list[dict]:
        if not suggestions:
            return []

        model = _get_research_model(category)

        canonicals_norm = [normalise_name(s["canonical"]) for s in suggestions]
        canonicals_norm = [c for c in canonicals_norm if c]
        if not canonicals_norm or not model:
            return [
                {
                    "name": s["name"],
                    "canonical": s["canonical"],
                    "description": s.get("description", ""),
                    "scientific_rating": None,
                    "rating_source": None,
                    "quick_summary": None,
                    "in_research_db": False,
                }
                for s in suggestions
            ]

        normalised_col = func.regexp_replace(
            func.regexp_replace(
                func.lower(model.canonical_name),
                '[^a-z0-9\\s]', '', 'g'
            ),
            '\\s+', ' ', 'g'
        )
        try:
            result = await db.execute(
                select(model).where(normalised_col.in_(canonicals_norm))
            )
            rows = result.scalars().all()
        except (OSError, ValueError, RuntimeError):
            rows = []

        research_map = {}
        for r in rows:
            key = normalise_name(r.canonical_name)
            if key:
                research_map[key] = r
            for alias in (r.aliases or []):
                alias_key = normalise_name(alias)
                if alias_key:
                    research_map[alias_key] = r

        enriched = []
        for s in suggestions:
            research = research_map.get(normalise_name(s["canonical"]))
            llm_aliases = s.get("aliases", [])
            llm_rating = s.get("suggested_rating")
            llm_form = s.get("suggested_form")
            llm_dose = s.get("suggested_dose_mg")
            llm_freq = s.get("suggested_frequency")
            if research:
                db_aliases = [a for a in (research.aliases or []) if a.lower() != research.canonical_name.lower()]
                merged_aliases = db_aliases if db_aliases else llm_aliases
                db_form, db_dose, db_freq = _parse_dosage_hints(research)
                rating_value = research.scientific_rating or llm_rating
                if research.scientific_rating:
                    rating_source = "research"
                elif llm_rating:
                    rating_source = "autocomplete"
                else:
                    rating_source = None
                enriched.append({
                    "name": s["name"],
                    "canonical": s["canonical"],
                    "aliases": merged_aliases,
                    "description": s.get("description", research.quick_summary or ""),
                    "scientific_rating": rating_value,
                    "rating_source": rating_source,
                    "quick_summary": research.quick_summary,
                    "suggested_form": db_form or llm_form,
                    "suggested_dose_mg": db_dose or llm_dose,
                    "suggested_frequency": db_freq or llm_freq,
                    "in_research_db": True,
                })
            else:
                enriched.append({
                    "name": s["name"],
                    "canonical": s["canonical"],
                    "aliases": llm_aliases,
                    "description": s.get("description", ""),
                    "scientific_rating": llm_rating,
                    "rating_source": "autocomplete" if llm_rating else None,
                    "quick_summary": None,
                    "suggested_form": llm_form,
                    "suggested_dose_mg": llm_dose,
                    "suggested_frequency": llm_freq,
                    "in_research_db": False,
                })
        return enriched

    def _update_db_stats_async(self, query_hash: str, cached: dict):
        async def _update():
            try:
                async with async_session_maker() as db:
                    result = await db.execute(
                        select(AutocompleteCache).where(
                            AutocompleteCache.query_hash == query_hash
                        )
                    )
                    row = result.scalar_one_or_none()
                    if row:
                        row.times_reused = cached["times_reused"]
                        row.last_used = cached["last_used"]
                        await db.commit()
            except (OSError, ValueError, RuntimeError):
                pass

        asyncio.create_task(_update())

    def _log_stats(self):
        total = self.exact_hits + self.semantic_hits + self.trigram_hits + self.llm_calls
        if total > 0 and total % get_settings().AUTOCOMPLETE_STATS_LOG_INTERVAL == 0:
            hit_rate = (
                (self.exact_hits + self.semantic_hits + self.trigram_hits) / total
            ) * 100
            logger.cache(
                f"InitialResearch stats: {hit_rate:.1f}% hit rate "
                f"(exact={self.exact_hits} semantic={self.semantic_hits} "
                f"trigram={self.trigram_hits} LLM={self.llm_calls})"
            )

    async def push_research(
        self, canonical_name: str, aliases: list[str], rating: str | None,
        quick_summary: str | None, category: str, db: AsyncSession,
        form: str | None = None, dose_mg: float | None = None,
        frequency: str | None = None,
    ):

        norm = normalise_name(canonical_name)
        if not norm:
            return

        suggestions = [{
            "name": canonical_name,
            "canonical": canonical_name,
            "aliases": aliases or [],
            "description": quick_summary or "",
            "scientific_rating": rating,
            "rating_source": "research" if rating else None,
            "quick_summary": quick_summary,
            "suggested_form": form,
            "suggested_dose_mg": dose_mg,
            "suggested_frequency": frequency,
            "in_research_db": True,
        }]

        current_time = time.time()
        embedding = None
        if self.model:
            embedding = await self._embed(norm)

        entry = {
            "query_text": norm,
            "category": category,
            "embedding": embedding,
            "suggestions": suggestions,
            "source": "research",
            "created_at": current_time,
            "times_reused": 0,
            "last_used": current_time,
        }

        query_hash = self._hash_query(norm, category)
        async with self._write_lock:
            self.cache[query_hash] = entry
        if embedding is not None:
            await self._get_index(category).add_async(query_hash, embedding)

        try:
            stmt = pg_insert(AutocompleteCache).values(
                query_hash=query_hash,
                query_text=norm,
                category=category,
                embedding=embedding.tobytes() if embedding is not None else None,
                suggestions=suggestions,
                source="research",
                created_at=current_time,
                times_reused=0,
                last_used=current_time,
            ).on_conflict_do_update(
                index_elements=["query_hash"],
                set_={
                    "query_text": norm,
                    "category": category,
                    "embedding": embedding.tobytes() if embedding is not None else None,
                    "suggestions": suggestions,
                    "source": "research",
                    "last_used": current_time,
                },
            )
            await db.execute(stmt)
            await db.commit()
        except (OSError, ValueError, RuntimeError):
            try:
                await db.rollback()
            except (OSError, RuntimeError):
                pass

        parts = [f"rating={rating}"]
        if form:
            parts.append(f"form={form}")
        if dose_mg:
            parts.append(f"dose={dose_mg}mg")
        if frequency:
            parts.append(f"freq={frequency}")
        logger.cache("InitialResearch: research push name=%s %s", canonical_name, ", ".join(parts))

    def get_stats(self) -> dict:
        total = self.exact_hits + self.semantic_hits + self.trigram_hits + self.llm_calls
        return {
            "cached_entries": len(self.cache),
            "exact_hits": self.exact_hits,
            "semantic_hits": self.semantic_hits,
            "trigram_hits": self.trigram_hits,
            "llm_calls": self.llm_calls,
            "hit_rate": round(
                ((self.exact_hits + self.semantic_hits + self.trigram_hits) / total) * 100, 1
            ) if total > 0 else 0,
            "popular_queries": sorted(
                [(v["query_text"], v["times_reused"]) for v in self.cache.values()],
                key=lambda x: x[1],
                reverse=True,
            )[:10],
        }

initial_research_service = InitialResearchService()
