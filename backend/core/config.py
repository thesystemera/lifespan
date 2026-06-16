import os
from pydantic import field_validator
from pydantic_settings import BaseSettings
from functools import lru_cache

def _load_key(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read().strip()
    except FileNotFoundError:
        return ""

class Settings(BaseSettings):
    DATABASE_URL: str = "postgresql+asyncpg://lifespan:lifespan_dev@db:5432/lifespan"
    REDIS_URL: str = "redis://redis:6379/0"
    SECRET_KEY: str = "super-secret-change-me-in-production"
    REGISTRATION_ENABLED: bool = True
    INVITE_CODE: str = ""
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    GEMINI_API_KEY: str = (
        os.environ.get("GEMINI_API_KEY", "")
        or _load_key("keys/gemini_key.txt")
    )

    # -- LLM Domains: each owns its spec, temperature, and max_tokens.
    # Change provider/model/tuning per domain via .env — zero scaffolding changes.
    LLM_EXTRACTION:              str   = "gemini:gemini-2.5-flash-lite"
    LLM_EXTRACTION_TEMPERATURE:  float = 0.0
    LLM_EXTRACTION_MAX_TOKENS:   int   = 32768
    LLM_EXTRACTION_THINKING_BUDGET: int = -1

    LLM_RESEARCH:              str   = "deepseek:deepseek-v4-pro,gemini:gemini-3.5-flash"
    LLM_RESEARCH_TEMPERATURE:  float = 0.2
    LLM_RESEARCH_MAX_TOKENS:   int   = 32768

    LLM_AUTOCOMPLETE:              str   = "gemini:gemini-2.5-flash-lite,deepseek:deepseek-v4-flash"
    LLM_AUTOCOMPLETE_TEMPERATURE:  float = 0.3
    LLM_AUTOCOMPLETE_MAX_TOKENS:   int   = 8192

    LLM_CONTEXT:              str   = "gemini:gemini-3.5-flash,deepseek:deepseek-v4-pro"
    LLM_CONTEXT_TEMPERATURE:  float = 0.2
    LLM_CONTEXT_MAX_TOKENS:   int   = 8192

    LLM_CONTEXT_ENRICH:              str   = "gemini:gemini-2.5-flash-lite"
    LLM_CONTEXT_ENRICH_TEMPERATURE:  float = 0.3
    LLM_CONTEXT_ENRICH_MAX_TOKENS:   int   = 2048

    LLM_ANALYSIS:              str   = "deepseek:deepseek-v4-pro,gemini:gemini-3.5-flash"
    LLM_ANALYSIS_TEMPERATURE:  float = 0.3
    LLM_ANALYSIS_MAX_TOKENS:   int   = 8192

    LLM_VOICE:              str   = "gemini:gemini-2.5-flash-lite"
    LLM_VOICE_TEMPERATURE:  float = 0.7
    LLM_VOICE_MAX_TOKENS:   int   = 8192

    LLM_CHAT:              str   = "gemini:gemini-2.5-flash,deepseek:deepseek-v4-flash"
    LLM_CHAT_TEMPERATURE:  float = 0.7
    LLM_CHAT_MAX_TOKENS:   int   = 16384

    LLM_CHAT_LOW:              str   = "gemini:gemini-2.5-flash-lite,deepseek:deepseek-v4-flash"
    LLM_CHAT_LOW_TEMPERATURE:  float = 0.7
    LLM_CHAT_LOW_MAX_TOKENS:   int   = 16384

    LLM_CHAT_HIGH:              str   = "gemini:gemini-3.5-flash,deepseek:deepseek-v4-pro"
    LLM_CHAT_HIGH_TEMPERATURE:  float = 0.7
    LLM_CHAT_HIGH_MAX_TOKENS:   int   = 16384

    LLM_DOMAIN_LABELS: dict[str, str] = {
        "LLM_EXTRACTION": "Extraction model",
        "LLM_RESEARCH": "Research model",
        "LLM_AUTOCOMPLETE": "Autocomplete model",
        "LLM_CONTEXT": "Context model",
        "LLM_CONTEXT_ENRICH": "Context enrich model",
        "LLM_ANALYSIS": "Analysis model",
        "LLM_CHAT": "Chat model",
        "LLM_CHAT_LOW": "Chat model",
        "LLM_CHAT_HIGH": "Chat model",
    }
    LLM_ACTIVITY_DOMAINS: list[str] = [
        "LLM_EXTRACTION",
        "LLM_RESEARCH",
        "LLM_AUTOCOMPLETE",
        "LLM_CONTEXT",
        "LLM_CONTEXT_ENRICH",
        "LLM_ANALYSIS",
        "LLM_CHAT",
        "LLM_CHAT_LOW",
        "LLM_CHAT_HIGH",
    ]
    LLM_THINKING_DOMAINS: list[str] = [
        "LLM_EXTRACTION",
        "LLM_RESEARCH",
        "LLM_AUTOCOMPLETE",
        "LLM_CONTEXT",
        "LLM_ANALYSIS",
        "LLM_CHAT",
        "LLM_CHAT_LOW",
        "LLM_CHAT_HIGH",
    ]

    GEMINI_THINKING_BUDGET: int = -1

    # Script / creative constants (not tied to a domain)
    LLM_TEMPERATURE_CREATIVE: float = 0.9
    LLM_TEMPERATURE_META:     float = 0.4

    LLM_TOOL_LOOP_MAX_ROUNDS: int = 20

    # -- Chat history & embedding --
    CHAT_HISTORY_LOAD_LIMIT: int = 20
    CHAT_HISTORY_SEARCH_LIMIT: int = 2000
    CHAT_CONVERSATION_TITLE_CHARS: int = 60
    CHAT_EMBED_PRIOR_CONTEXT_CHARS: int = 300
    CHAT_EMBED_CURRENT_CONTEXT_CHARS: int = 500
    CHAT_EMBED_PRIOR_MESSAGES: int = 3

    # -- Chat system-instruction cache (Gemini caches.create) --
    GEMINI_CACHE_ENABLED: bool = True
    CHAT_CACHE_UNSUPPORTED_MODELS: list[str] = ["gemini-2.5-flash-lite"]

    # -- Scratchpad / visuals --
    VISUAL_DEDUPE_SECONDS: int = 30
    SCRATCHPAD_DOCUMENT_TTL_DAYS: int = 7

    # -- Integration sync concurrency --
    INTEGRATION_PARALLEL_FETCH: int = 4

    # -- Vector index (Annoy) --
    VECTOR_REBUILD_THRESHOLD: int = 25
    VECTOR_TREE_COUNT: int = 10

    # -- LLM Timeouts & Retries: Realtime / Chat (fail fast, immediate fallback) --
    GEMINI_CHAT_HTTP_TIMEOUT: float = 60.0
    LLM_CHAT_MAX_RETRIES: int = 0
    LLM_STREAM_TTFB_DEADLINE: float = 6.0
    LLM_STREAM_IDLE_TIMEOUT: float = 5.0

    # -- LLM Timeouts & Retries: Research / Insights --
    GEMINI_HTTP_TIMEOUT: float = 45.0
    LLM_MAX_RETRIES: int = 0

    # -- LLM General --
    LLM_MAX_CONCURRENT: int = 10
    LLM_RETRY_BACKOFF_BASE: float = 1.5
    LLM_FALLBACK_ENABLED: bool = False
    LLM_CIRCUIT_FAILURE_THRESHOLD: int = 5
    LLM_CIRCUIT_WINDOW_SECONDS: int = 300
    LLM_CIRCUIT_COOLDOWN_SECONDS: int = 900
    LLM_RECOVERY_MAX_STRIKES: int = 2

    STORAGE_TYPE: str = "local"
    LOCAL_UPLOAD_DIR: str = "uploads"
    AWS_ACCESS_KEY_ID: str = ""
    AWS_SECRET_ACCESS_KEY: str = ""
    S3_BUCKET: str = ""
    S3_ENDPOINT_URL: str = ""
    FRONTEND_URL: str = "http://localhost:5173"
    CORS_EXTRA_ORIGINS: str = ""
    ADMIN_EMAIL_WHITELIST: list[str] = [
        "thesystemera@gmail.com",
        "simon@realityvirtual.co",
        "info@realityvirtual.co",
    ]

    DEEPSEEK_API_BASE_URL: str = "https://api.deepseek.com/v1/chat/completions"

    MAX_DOCUMENT_SIZE: int = 100 * 1024 * 1024
    MAX_IMPORT_SIZE: int = 4 * 1024 * 1024 * 1024
    IMPORT_INSERT_BATCH_SIZE: int = 1000
    MAX_AVATAR_SIZE: int = 5 * 1024 * 1024
    EXTRACTION_TOOL_LOOP_ENABLED: bool = True
    EXTRACTION_TOOL_LOOP_MAX_ROUNDS: int = 5
    EXTRACTION_TOOL_LOOP_MAX_CALLS: int = 8
    EXTRACTION_TOOL_LOOP_MAX_CROPS: int = 8
    EXTRACTION_TOOL_LOOP_MAX_TOKENS: int = 32768
    EXTRACTION_TOOL_LOOP_THINKING_BUDGET: int = -1
    EXTRACTION_TOOL_LOOP_MAX_SCALE: float = 6.0
    EXTRACTION_TOOL_LOOP_DEFAULT_SCALE: float = 3.0
    EXTRACTION_TOOL_LOOP_JPEG_QUALITY: int = 88
    EXTRACTION_TOOL_LOOP_OVERVIEW_MAX_PAGES: int = 48
    EXTRACTION_TOOL_LOOP_OVERVIEW_DPI: int = 48
    EXTRACTION_TOOL_LOOP_OVERVIEW_THUMB_WIDTH: int = 320
    EXTRACTION_TOOL_LOOP_OVERVIEW_THUMB_MAX_HEIGHT: int = 900

    GMAIL_CLIENT_ID: str = ""
    GMAIL_CLIENT_SECRET: str = ""
    GMAIL_REDIRECT_URI: str = "http://localhost:8000/integrations/gmail/callback"
    GMAIL_DEFAULT_LOOKBACK_DAYS: int = 1825  # 5 years
    DRIVE_REDIRECT_URI: str = "http://localhost:8000/integrations/drive/callback"
    CALENDAR_REDIRECT_URI: str = "http://localhost:8000/integrations/calendar/callback"
    CALENDAR_SYNC_LOOKBACK_DAYS: int = 730
    CALENDAR_SYNC_LOOKAHEAD_DAYS: int = 90
    SYNC_STALE_HOURS: int = 6
    SYNC_HEARTBEAT_MINUTES: int = 30
    SYNC_MAX_EMAILS_PER_RUN: int = 50
    SYNC_MAX_DRIVE_FILES_PER_RUN: int = 50
    SYNC_MAX_CALENDAR_EVENTS_PER_RUN: int = 500
    DB_POOL_SIZE: int = 25
    DB_POOL_OVERFLOW: int = 50
    CPU_PROCESS_WORKERS: int = 4
    EVENT_LOOP_WATCHDOG_ENABLED: bool = False
    SCRAPER_HTTP_TIMEOUT: float = 20.0
    SCRAPER_MAX_RETRIES: int = 2
    SCRAPER_RETRY_BASE_DELAY: float = 0.8
    SCRAPER_BLOCKED_COOLDOWN_SECONDS: int = 900
    SCRAPER_BLOCKED_CACHE_TTL_HOURS: int = 1
    SCRAPER_REQUEST_JITTER_SECONDS: float = 0.35
    SCRAPER_HOST_MIN_INTERVAL_SECONDS: float = 0.75
    SCRAPER_ROTATE_HEADERS: bool = True
    SCRAPER_INFLIGHT_DEDUPE: bool = True
    SCRAPER_RENDERED_ENABLED: bool = True
    SCRAPER_RENDERED_HEADLESS: bool = True
    SCRAPER_RENDERED_TIMEOUT: float = 45.0
    SCRAPER_RENDERED_WAIT_UNTIL: str = "domcontentloaded"
    SCRAPER_RENDERED_SETTLE_MS: int = 2500
    SCRAPER_RENDERED_SCROLL_PASSES: int = 6
    SCRAPER_RENDERED_SCROLL_SETTLE_MS: int = 350
    SCRAPER_RENDERED_MAX_CONTEXTS: int = 4
    SCRAPER_RENDERED_WORKER_THREAD: bool = True
    SCRAPER_RENDERED_BLOCK_RESOURCE_TYPES: str = "image,media,font"
    SCRAPER_RENDERED_EXECUTABLE_PATH: str = ""
    SCRAPER_RENDERED_USER_DATA_DIR: str = ""
    IHERB_HTTP_TIMEOUT: float = 15.0
    IHERB_SCRAPER_MODE: str = "rendered"
    IHERB_SEARCH_CACHE_TTL_HOURS: int = 720
    IHERB_DETAIL_CACHE_TTL_HOURS: int = 2160
    IHERB_MAX_SEARCH_RESULTS: int = 360
    IHERB_MAX_SEARCH_PAGES: int = 15
    IHERB_SEARCH_PAGE_CONCURRENCY: int = 4
    IHERB_STACK_FETCH_CONCURRENCY: int = 4
    IHERB_STACK_BACKGROUND_FETCH_LIMIT: int = 25
    IHERB_DETAIL_HYDRATE_LIMIT: int = 0
    PROVIDER_HTTP_TIMEOUT: float = 15.0
    PROVIDER_SCRAPER_MODE: str = "rendered"
    PROVIDER_SEARCH_CACHE_TTL_HOURS: int = 720
    PROVIDER_DETAIL_CACHE_TTL_HOURS: int = 2160
    PROVIDER_MAX_SEARCH_RESULTS: int = 240
    PROVIDER_MAX_SEARCH_PAGES: int = 6
    PROVIDER_SEARCH_PAGE_CONCURRENCY: int = 3
    PROVIDER_SEARCH_FANOUT_CONCURRENCY: int = 3
    VITACOST_ENABLED: bool = True
    MYPROTEIN_ENABLED: bool = True
    CHEMISTWAREHOUSE_ENABLED: bool = True

    # Rate limiting
    REDIS_RETRY_INTERVAL: int = 30
    AUTH_ATTEMPTS_MAX: int = 10
    AUTH_ATTEMPTS_WINDOW: int = 900

    # WebSocket ticket auth
    WS_TICKET_TTL_SECONDS: int = 30

    FITBIT_CLIENT_ID: str = ""
    FITBIT_CLIENT_SECRET: str = ""
    FITBIT_REDIRECT_URI: str = "http://localhost:8000/integrations/fitbit/callback"

    OURA_CLIENT_ID: str = ""
    OURA_CLIENT_SECRET: str = ""
    OURA_REDIRECT_URI: str = "http://localhost:8000/integrations/oura/callback"

    WITHINGS_CLIENT_ID: str = ""
    WITHINGS_CLIENT_SECRET: str = ""
    WITHINGS_REDIRECT_URI: str = "http://localhost:8000/integrations/withings/callback"

    DEEPSEEK_API_KEY: str = ""

    LOG_LEVEL: str = "INFO"

    STRIPE_SECRET_KEY: str = ""
    STRIPE_PUBLISHABLE_KEY: str = ""
    STRIPE_WEBHOOK_SECRET: str = ""
    STRIPE_PRICE_ID: str = ""


    # Voice / TTS
    VOICE_DATA_DIR: str = "data/voice"
    VOICE_GEMINI_TASK_MODEL: str = "gemini-2.5-flash-lite"
    VOICE_GEMINI_CHAT_MODEL: str = "gemini-2.5-flash-lite"
    GEMINI_CACHE_TTL: str = "86400s"
    GEMINI_CACHE_MIN_TOKENS: int = 1024
    VOICE_EMBED_MODEL: str = "sentence-transformers/all-MiniLM-L6-v2"
    VOICE_EMBED_DIM: int = 384
    VOICE_SPATIAL_AUDIO_ENABLED: bool = True
    VOICE_INTERJECTION_COOLDOWN: float = 2.0
    VOICE_COOLDOWN_DURATION: int = 300
    VOICE_DEFAULT_MIC_PROXIMITY: float = 0.3
    VOICE_INTERLUDE_MONITOR_INTERVAL: float = 0.5
    VOICE_INTERLUDE_SILENCE_THRESHOLD: float = 1.0
    VOICE_INTERLUDE_MAX_PER_TURN: int = 3
    VOICE_INTERLUDE_SEQUENCE_COUNT: int = 3
    VOICE_ADVANCED_TEMPERATURE: float = 0.7
    VOICE_MOOD_TEMPERATURE: float = 0.2
    VOICE_REALTIME_TEMPERATURE: float = 0.7
    TTS_SERVER_EXTERNAL: bool = False
    TTS_SERVER_URL: str = "http://localhost:8080"
    TTS_VOICE: str = "tara"
    TTS_SAMPLE_RATE: int = 24000
    TTS_QUALITY: str = "AVERAGE"
    TTS_NUM_WORKERS: int = 2
    TTS_SIMILARITY_THRESHOLD: float = 0.9
    TTS_CACHE_SIMILARITY_THRESHOLD: float = 0.6
    TTS_TOKENS_PER_SECOND: int = 130
    VOICE_GENERATE_TTS: bool = True
    VOICE_GENERATE_IMPULSE_FOR_CACHE: bool = True
    VOICE_GENERATE_PARA_FOR_CACHE: bool = True
    VOICE_GENERATE_INTERJECT_FOR_CACHE: bool = True
    VOICE_DISABLE_EXTRACT_BACKSTORY: bool = False
    VOICE_DISABLE_PARALANGUAGE_MATCHING: bool = True
    VOICE_PLAY_RANDOM_IDLE_SOUND: bool = True
    VOICE_FS: int = 16000
    VOICE_FS_OUTPUT: int = 24000
    VOICE_DOMAINS: list[str] = ["tts", "impulse", "paralanguage", "interrupt", "interject", "prelude", "breath", "interlude"]
    VOICE_BEST_MATCH_DOMAINS: list[str] = ["impulse", "interrupt", "interject", "paralanguage", "prelude", "breath", "interlude"]
    VOICE_AUDIO_SUBDIRS: list[str] = ["tts", "impulse", "paralanguage", "interrupt", "interject", "prelude", "breath", "interlude", "ambiance"]
    VOICE_METADATA_EDITOR_AI_SUGGESTIONS: bool = False
    VOICE_METADATA_EDITOR_MODEL: str = "gemini-2.5-flash-lite"
    VOICE_METADATA_EDITOR_SUGGESTION_DELAY_MS: int = 350
    VOICE_METADATA_EDITOR_MAX_SUGGESTIONS: int = 8
    VOICE_METADATA_EDITOR_SYNC_VECTOR_ON_SAVE: bool = True
    VOICE_DOMAIN_FALLBACK_TITLES: dict[str, str] = {
        "tts": "assistant spoken sentence",
        "impulse": "thinking impulse",
        "paralanguage": "paralanguage sound",
        "interrupt": "interruption reaction",
        "interject": "listening interjection",
        "prelude": "pre-speech filler",
        "breath": "between-sentence breath",
        "interlude": "waiting filler",
    }
    VOICE_PRELUDE_FALLBACK_PROMPTS: list[str] = ["...hff...", "--hm...", "..ah...", "...hhh..."]
    VOICE_MAX_FILES: dict[str, int] = {"prelude": 100}
    VOICE_DOMAIN_MAX_TOKENS: dict[str, int] = {
        "interject": 100,
        "impulse": 150,
        "interrupt": 100,
        "paralanguage": 150,
        "prelude": 150,
        "breath": 100,
        "interlude": 200,
    }
    VOICE_VAD_SPEECH_THRESHOLD: float = 0.4
    VOICE_MIN_FRAME_RMS: float = 0.003
    VOICE_MIN_CHUNK_RMS: float = 0.005
    VOICE_MIN_SPEECH_DURATION_MS: int = 150
    VOICE_MIN_BUFFER_DURATION_MS: int = 250
    VOICE_MAX_BUFFER_DURATION_MS: int = 5000
    VOICE_OPUS_BITRATE_IN: int = 32000
    VOICE_AUDIO_CHUNK_SIZE: int = 2048
    VOICE_TTS_FLUSH_MS: int = 20
    VOICE_SILENCE_CACHE_DURATION: float = 0.1
    VOICE_MAX_AUDIO_BUFFER_BYTES: int = 2 * 1024 * 1024
    VOICE_MAX_TASKS_PER_USER: int = 8
    VOICE_TTS_CONCURRENCY: int = 2
    VOICE_BG_GEN_CONCURRENCY: int = 2
    VOICE_STREAMING_CONCURRENCY: int = 1
    TTS_REPEAT_PENALTY: float = 1.2
    TTS_FREQUENCY_PENALTY: float = 0.1
    TTS_MIN_P: float = 0.1
    TTS_TOP_P: float = 0.9
    TTS_N_CTX: int = 4096
    TTS_N_BATCH: int = 128
    TTS_N_UBATCH: int = 128
    TTS_REQUEST_MAX_TOKENS: int = 2000

    VOICE_SPATIAL_REVERB: dict = {"room_size": 0.35, "damping": 0.65, "wet_level": 0.05, "dry_near": 1.0, "dry_far": 0.15}
    VOICE_SPATIAL_COMPRESSOR: dict = {"threshold_db": -22, "ratio": 4.0, "attack_ms": 2.0, "release_ms": 50.0}
    VOICE_SPATIAL_EQ: dict = {"high_cut_near": 0, "high_cut_far": -3, "high_cut_freq_near": 5000, "high_cut_freq_far": 8000, "low_boost_near": 6, "low_boost_far": 0, "low_boost_freq_near": 80, "low_boost_freq_far": 250}
    VOICE_SPEAKER_PAN: dict = {"tara": -0.05, "leah": 0.05, "jess": -0.08, "leo": 0.08, "dan": 0.0, "mia": -0.03, "zac": 0.06, "zoe": -0.06}
    VOICE_EMOTIONAL_STATES: list[str] = ["angry", "disgusted", "fearful", "happy", "neutral", "sad", "surprised", "contemptuous"]
    VOICE_EMOTIONAL_COLORS: dict = {"angry": [255, 0, 0], "disgusted": [102, 51, 0], "fearful": [0, 128, 255], "happy": [255, 255, 128], "neutral": [255, 255, 255], "sad": [0, 0, 255], "surprised": [255, 165, 0], "contemptuous": [153, 0, 76]}

    # Wearable / integration API clients
    WEARABLE_HTTP_TIMEOUT: float = 30.0
    WEARABLE_HTTP_RETRIES: int = 2
    WEARABLE_HTTP_RETRY_DELAY: float = 1.0
    OAUTH_HTTP_TIMEOUT: float = 15.0

    # Autocomplete / universal search cache
    AUTOCOMPLETE_DATA_DIR: str = "data/autocomplete"
    AUTOCOMPLETE_EMBED_MODEL: str = "sentence-transformers/all-MiniLM-L6-v2"
    AUTOCOMPLETE_EMBED_DIM: int = 384
    AUTOCOMPLETE_MIN_QUERY_LENGTH: int = 3
    AUTOCOMPLETE_MAX_SUGGESTIONS: int = 5
    AUTOCOMPLETE_CACHE_SIMILARITY_THRESHOLD: float = 0.95
    AUTOCOMPLETE_CACHE_SHORT_SIMILARITY_THRESHOLD: float = 0.88
    AUTOCOMPLETE_SHORT_QUERY_LENGTH: int = 3
    AUTOCOMPLETE_ENABLE_DB_PREFIX: bool = False
    AUTOCOMPLETE_JSON_BACKUPS_ENABLED: bool = True
    AUTOCOMPLETE_STATS_LOG_INTERVAL: int = 10

    # Context intelligence / conversation routing brain
    CONTEXT_CACHE_ENABLED: bool = True
    CONTEXT_CACHE_SIMILARITY_THRESHOLD: float = 0.85
    CONTEXT_INITIAL_MESSAGE_COUNT: int = 4
    CONTEXT_REFRESH_MESSAGE_COUNT: int = 10
    CONTEXT_MESSAGE_WINDOW: int = 6
    CONTEXT_STATS_LOG_INTERVAL: int = 10
    CONTEXT_INTELLIGENCE_ENABLED: bool = True
    CONTEXT_INTELLIGENCE_MAX_TOOLS: int = 6
    CONTEXT_INTELLIGENCE_ROADMAP_CHARS: int = 3000

    DOCUMENT_REDACTION_ENABLED: bool = True
    DOCUMENT_REDACTION_REPLACEMENT_NAME: str = "John Doe"
    DOCUMENT_REDACTION_SAVE_DIAGNOSTIC: bool = False

    ANOMALY_MIN_BASELINE_WEEKS: int = 4
    ANOMALY_CLEAN_BASELINE_DISTANCE: float = 0.08
    ANOMALY_REPORT_DISTANCE: float = 0.08
    ANOMALY_SIMILARITY_THRESHOLD: float = 0.92
    ANOMALY_FLAG_TREND_THRESHOLD: float = 0.3
    ANOMALY_TREND_EPSILON: float = 1e-6

    @field_validator("ADMIN_EMAIL_WHITELIST", mode="before")
    @classmethod
    def _parse_admin_emails(cls, v):
        if isinstance(v, str):
            return [e.strip() for e in v.split(",") if e.strip()]
        return v

    class Config:
        env_file = "../.env"
        extra = "ignore"

@lru_cache()
def get_settings() -> Settings:
    return Settings()
