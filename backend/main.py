import asyncio
import os
import time
from contextlib import asynccontextmanager

import torch

from fastapi import APIRouter, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import ORJSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from db.database import engine, Base, auto_migrate
from routers import admin, auth, documents, health_data, analysis, integrations, gmail, drive, calendar, ws, chat as chat_router, reports, voice, search, legal, procurement
from core.config import get_settings
from core.background import spawn
from core.process_pool import start_process_pool, shutdown_process_pool
from core.scraper_transport import ScraperTransport
from services import logger

settings = get_settings()
logger.configure()

_inflight: dict[int, tuple[str, str, float]] = {}

import services.document_sync  # noqa: F401
import services.gmail.sync_gmail  # noqa: F401
import services.processing_hub as processing_hub  # noqa: F401
import services.metric_anomaly_service as anomaly_service  # noqa: F401
import services.research_supplement  # noqa: F401
import services.research_medication  # noqa: F401
import services.research_diagnosis  # noqa: F401
import models.procurement  # noqa: F401

from services.voice import set_instance, get_instance
from services.voice.brain_service import BrainService
from services.voice.transcription_service import TranscriptionService
from services.voice.tts_service import TTSService
from services.voice.vector_service import VectorService
from services.voice.whisper_service import WhisperService
from services.voice.orchestrator_service import VoicePipeline
from services.voice.room_tone_service import RoomTonePlayer
from services.voice.spatial_audio_service import StreamingSpatialProcessor

class CacheControlMiddleware(BaseHTTPMiddleware):
    _IMMUTABLE_PREFIXES = ("/api/uploads/", "/icons/")
    _LIVE_API_PREFIXES = (
        "/api/health/",
        "/api/documents/",
        "/api/analysis/",
        "/api/reports/",
        "/api/integrations/",
        "/api/procurement/",
    )
    _SEARCH_PREFIX = "/api/search/"
    _CHAT_PREFIX = "/api/chat/"

    async def dispatch(self, request: Request, call_next):
        t0 = time.time()
        path = request.url.path
        method = request.method
        req_id = id(request)
        _inflight[req_id] = (method, path, t0)
        try:
            response: Response = await call_next(request)
            dt = (time.time() - t0) * 1000
            if dt > 100:
                logger.latency("%s %s → %s (%.0fms)", method, path, response.status_code, dt)
            if method == "GET" and response.status_code < 400:
                if any(path.startswith(p) for p in self._IMMUTABLE_PREFIXES):
                    response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
                elif path.startswith(self._SEARCH_PREFIX):
                    response.headers["Cache-Control"] = "private, max-age=120, stale-while-revalidate=3600"
                elif path.startswith(self._CHAT_PREFIX):
                    pass
                elif any(path.startswith(p) for p in self._LIVE_API_PREFIXES):
                    response.headers["Cache-Control"] = "no-store"
            return response
        finally:
            _inflight.pop(req_id, None)

@asynccontextmanager
async def lifespan(_app: FastAPI):
    if settings.SECRET_KEY == "super-secret-change-me-in-production":
        raise RuntimeError(
            "SECRET_KEY is set to the default value. "
            "Set a secure random key via SECRET_KEY in .env or environment."
        )

    loop = asyncio.get_running_loop()
    loop.slow_callback_duration = 0.2
    start_process_pool()
    logger.service("CPU process pool ready (%s workers)", settings.CPU_PROCESS_WORKERS)

    if settings.EVENT_LOOP_WATCHDOG_ENABLED:
        logger.info("Event loop watchdog enabled (200ms threshold)")

        async def _watchdog():
            while True:
                t0 = time.time()
                await asyncio.sleep(0.1)
                dt = (time.time() - t0) * 1000
                if dt > 200:
                    inflight = [(m, p, (time.time() - ts) * 1000) for m, p, ts in _inflight.values()]
                    inflight.sort(key=lambda x: -x[2])
                    top = inflight[:3]
                    labels = ", ".join(f"{m} {p.split('?')[0]} ({age:.0f}ms)" for m, p, age in top) if top else "no requests in-flight"
                    logger.error("🔴 EVENT LOOP BLOCKED for %.0fms — %s", dt, labels)

        spawn(_watchdog())

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await auto_migrate()

    try:
        from orpheus import tts_server_bootstrap
        tts_server_bootstrap.start()
        logger.service("Orpheus TTS server starting...")
    except (ImportError, OSError, ValueError, RuntimeError) as _e_orpheus:
        logger.service("Orpheus TTS server not available: %s", _e_orpheus)

    if not torch.cuda.is_available():
        raise RuntimeError("CUDA GPU is required for voice services. No CPU fallback.")

    from sentence_transformers import SentenceTransformer
    _embed_device = str(torch.device('cuda'))
    logger.service("Loading shared embed model (%s) on %s...", settings.VOICE_EMBED_MODEL, _embed_device)
    _embed_model = await asyncio.to_thread(
        SentenceTransformer, settings.VOICE_EMBED_MODEL, device=_embed_device
    )
    _embed_model.eval()
    logger.service("Shared embed model ready")
    anomaly_service.set_embedding_model(_embed_model)
    anomaly_service.set_progress_tools(
        processing_hub.ProgressTracker,
        processing_hub.make_group_key,
    )
    anomaly_service.set_data_change_emitter(processing_hub.emit_data_changed)

    _voice_dirs = [settings.VOICE_DATA_DIR,
                   os.path.join(settings.VOICE_DATA_DIR, "vector"),
                   os.path.join(settings.VOICE_DATA_DIR, "audio"),
                   *(os.path.join(settings.VOICE_DATA_DIR, "audio", name) for name in settings.VOICE_AUDIO_SUBDIRS)]
    for _d in _voice_dirs:
        await asyncio.to_thread(os.makedirs, _d, exist_ok=True)

    _autocomplete_dir = settings.AUTOCOMPLETE_DATA_DIR
    _autocomplete_cache_dir = os.path.join(_autocomplete_dir, "cache")
    for _d in [_autocomplete_dir, _autocomplete_cache_dir]:
        await asyncio.to_thread(os.makedirs, _d, exist_ok=True)

    async def _init_voice_services():
        try:
            vector_svc = await asyncio.to_thread(VectorService, embed_model=_embed_model)
            set_instance("vector", vector_svc)
            logger.service("VectorService ready")
        except (OSError, ValueError, RuntimeError) as _e_vector:
            logger.service("VectorService unavailable: %s", _e_vector)

        try:
            if settings.VOICE_SPATIAL_AUDIO_ENABLED:
                spatial_proc = StreamingSpatialProcessor(
                    settings.VOICE_FS_OUTPUT,
                    speaker=settings.TTS_VOICE,
                    start_mix=settings.VOICE_DEFAULT_MIC_PROXIMITY,
                )
                set_instance("spatial", spatial_proc)
                logger.service("StreamingSpatialProcessor ready")
            else:
                logger.service("Spatial audio disabled")
        except (OSError, ValueError, RuntimeError) as _e_spatial:
            logger.service("StreamingSpatialProcessor unavailable: %s", _e_spatial)

        try:
            _tone_flac = os.path.join(settings.VOICE_DATA_DIR, "audio", "ambiance", "ambiance.flac")
            _tone_mp3 = os.path.join(settings.VOICE_DATA_DIR, "audio", "ambiance", "ambiance.mp3")
            _flac_exists = await asyncio.to_thread(os.path.exists, _tone_flac)
            _tone_path = _tone_flac if _flac_exists else _tone_mp3
            if await asyncio.to_thread(os.path.exists, _tone_path):
                room_tone = await asyncio.to_thread(RoomTonePlayer, _tone_path)
                set_instance("room_tone", room_tone)
                logger.service("RoomTonePlayer ready")
            else:
                logger.service("Room tone file not found, skipping")
        except (OSError, ValueError, RuntimeError) as _e_room_tone:
            logger.service("RoomTonePlayer unavailable: %s", _e_room_tone)

        try:
            tts_svc = TTSService(vector_service=get_instance("vector"))
            set_instance("tts", tts_svc)
            logger.service("TTSService ready")
        except (OSError, ValueError, RuntimeError) as _e_tts:
            logger.service("TTSService unavailable: %s", _e_tts)

        try:
            brain_svc = await asyncio.to_thread(BrainService)
            set_instance("brain", brain_svc)
            logger.service("BrainService ready")
        except (OSError, ValueError, RuntimeError) as _e_brain:
            logger.service("BrainService unavailable: %s", _e_brain)

        try:
            whisper_svc = await asyncio.to_thread(WhisperService)
            set_instance("whisper", whisper_svc)
            logger.service("WhisperService ready")
        except (OSError, ValueError, RuntimeError) as _e_whisper:
            logger.service("WhisperService unavailable: %s", _e_whisper)

        try:
            stt_svc = await asyncio.to_thread(
                TranscriptionService, whisper_service=get_instance("whisper")
            )
            set_instance("transcription", stt_svc)
            logger.service("TranscriptionService ready")
        except (OSError, ValueError, RuntimeError) as _e_stt:
            logger.service("TranscriptionService unavailable: %s", _e_stt)

        try:
            pipeline = VoicePipeline(
                vector_service=get_instance("vector"),
                tts_service=get_instance("tts"),
            )
            set_instance("pipeline", pipeline)
            logger.service("VoicePipeline ready")
        except (OSError, ValueError, RuntimeError) as _e_pipeline:
            logger.service("VoicePipeline unavailable: %s", _e_pipeline)

    spawn(_init_voice_services())

    try:
        from services.document_redaction import _get_reader
        await asyncio.to_thread(_get_reader)
        logger.service("EasyOCR redaction reader ready")
    except (OSError, ValueError, RuntimeError) as e:
        logger.service("EasyOCR redaction reader unavailable: %s", e)

    try:
        from services.research_seed import initial_research_service
        await initial_research_service.initialize(embed_model=_embed_model)
        logger.service("InitialResearchService ready")
    except (OSError, ValueError, RuntimeError) as e:
        logger.service("InitialResearchService unavailable: %s", e)

    try:
        from services.context import set_context_embed_model, hydrate_context_cache
        set_context_embed_model(_embed_model)
        await hydrate_context_cache()
        logger.service("ContextCache embed model registered + Annoy index hydrated")
    except (OSError, ValueError, RuntimeError) as e:
        logger.service("ContextCache embed model registration failed: %s", e)

    async def _sweep_supplements_safe():
        try:
            from services.research_supplement import sweep_unresearched_supplements
            await sweep_unresearched_supplements()
        except (OSError, ValueError, RuntimeError) as _e_sweep:
            logger.warning("Supplement research sweep failed: %s", _e_sweep)

    spawn(_sweep_supplements_safe())

    async def _sweep_medications_safe():
        try:
            from services.research_medication import sweep_unresearched_medications
            await sweep_unresearched_medications()
        except (OSError, ValueError, RuntimeError) as _e_sweep:
            logger.warning("Medication research sweep failed: %s", _e_sweep)

    spawn(_sweep_medications_safe())

    async def _sweep_diagnoses_safe():
        try:
            from services.research_diagnosis import sweep_unresearched_diagnoses
            await sweep_unresearched_diagnoses()
        except (OSError, ValueError, RuntimeError) as _e_sweep:
            logger.warning("Diagnosis research sweep failed: %s", _e_sweep)

    spawn(_sweep_diagnoses_safe())

    try:
        from services.system_documents import seed_legal_documents
        await seed_legal_documents()
        logger.service("System legal documents seeded")
    except (OSError, ValueError, RuntimeError) as e:
        logger.service("System document seeding failed: %s", e)

    yield

    try:
        from orpheus import tts_server_bootstrap
        tts_server_bootstrap.stop()
    except (OSError, ValueError, RuntimeError):
        pass
    await ScraperTransport.close_rendered_browser()
    await ScraperTransport.close_http_clients()
    shutdown_process_pool()
    await engine.dispose()

app = FastAPI(
    title="Lifespan API",
    description="Backend for Lifespan.live health platform",
    version="0.1.0",
    lifespan=lifespan,
    default_response_class=ORJSONResponse,
)

_cors_origins = [
    "http://localhost:5173",
    "http://localhost:3000",
    "http://localhost:8002",
    "https://lifespan.ink",
    "https://www.lifespan.ink",
]
if settings.CORS_EXTRA_ORIGINS:
    _cors_origins.extend(o.strip() for o in settings.CORS_EXTRA_ORIGINS.split(",") if o.strip())

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.add_middleware(GZipMiddleware, minimum_size=1024)

app.add_middleware(CacheControlMiddleware)

api_router = APIRouter(prefix="/api")

@api_router.get("/health")
async def health_check():
    return {"status": "ok", "version": "0.1.0"}

api_router.include_router(auth.router)
api_router.include_router(documents.router)
api_router.include_router(health_data.router)
api_router.include_router(analysis.router)
api_router.include_router(integrations.router)
api_router.include_router(gmail.router)
api_router.include_router(drive.router)
api_router.include_router(calendar.router)
api_router.include_router(chat_router.router)
api_router.include_router(reports.router)
api_router.include_router(search.router)
api_router.include_router(legal.router)
api_router.include_router(procurement.router)
api_router.include_router(admin.router)
app.include_router(api_router)
app.include_router(legal.router)
app.include_router(ws.router)
app.include_router(voice.router)

upload_dir = settings.LOCAL_UPLOAD_DIR
os.makedirs(upload_dir, exist_ok=True)
app.mount("/api/uploads", StaticFiles(directory=upload_dir), name="uploads")
