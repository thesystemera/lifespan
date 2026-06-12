import time
import queue
import threading
import uuid

import llama_patches  # noqa: F401  — patches PATH, DLL dirs, and llama_cpp

import numpy as np
from flask import Flask, Response, request, jsonify
from core.config import get_settings
from services import logger
_settings = get_settings()
logger.silence_external("werkzeug")
from orpheus_cpp import OrpheusCpp
import orpheus_cpp.model as _orph_model

_MODEL_MAP = {
    "FASTEST": ("lex-au/Orpheus-3b-FT-Q2_K.gguf",   "Orpheus-3b-FT-Q2_K.gguf"),
    "AVERAGE": ("isaiahbjork/orpheus-3b-0.1-ft-Q4_K_M-GGUF", "orpheus-3b-0.1-ft-q4_k_m.gguf"),
    "BEST":    ("lex-au/Orpheus-3b-FT-Q8_0.gguf",   "Orpheus-3b-FT-Q8_0.gguf"),
}

_chosen = _settings.TTS_QUALITY.upper()
if _chosen not in _MODEL_MAP:
    _chosen = "AVERAGE"
_repo_id, _filename = _MODEL_MAP[_chosen]
_orph_model.OrpheusCpp.lang_to_model["en"] = _repo_id

_orig_hf_hub_download = _orph_model.hf_hub_download
def _patched_hf_hub_download(repo_id, filename=None, **kwargs):
    if repo_id == _repo_id and filename and filename.lower() == _filename.lower():
        filename = _filename
    return _orig_hf_hub_download(repo_id, filename=filename, **kwargs)
_orph_model.hf_hub_download = _patched_hf_hub_download

logger.server("  [model] Quality: %s -> %s", _chosen, _repo_id)

HOST = "0.0.0.0"
PORT = 8080
SAMPLE_RATE = _settings.TTS_SAMPLE_RATE
VOICES = ["tara", "leah", "jess", "leo", "dan", "mia", "zac", "zoe"]

DEFAULT_VOICE = _settings.TTS_VOICE
DEFAULT_TEMP = 0.8
DEFAULT_TOP_P = _settings.TTS_TOP_P
DEFAULT_MIN_P = _settings.TTS_MIN_P
DEFAULT_MAX_TOKENS = 2000
DEFAULT_PRE_BUFFER = 0
MAX_QUEUE_DEPTH = 16

class Job:
    __slots__ = ("id", "text", "voice", "temperature", "top_p", "max_tokens", "min_p",
                 "out_q", "cancelled", "enqueued_at", "started_at")

    def __init__(self, text, voice, temperature, top_p, max_tokens, min_p):
        self.id = uuid.uuid4().hex[:8]
        self.text = text
        self.voice = voice
        self.temperature = temperature
        self.top_p = top_p
        self.max_tokens = max_tokens
        self.min_p = min_p
        self.out_q: "queue.Queue[bytes | None]" = queue.Queue(maxsize=64)
        self.cancelled = False
        self.enqueued_at = time.perf_counter()
        self.started_at = None

job_queue: "queue.Queue[Job | None]" = queue.Queue()
engines: list[OrpheusCpp] = []
current_jobs: set[Job] = set()
_current_jobs_lock = threading.Lock()

def worker_loop(worker_id: int, engine: OrpheusCpp):
    while True:
        job = job_queue.get()
        if job is None:
            return

        with _current_jobs_lock:
            current_jobs.add(job)

        job.started_at = time.perf_counter()
        wait_ms = (job.started_at - job.enqueued_at) * 1000

        logger.server(
            "TTS-Perf: [%s] worker=%s start | voice=%s min_p=%s wait=%.0fms %s",
            job.id, worker_id, job.voice, job.min_p, wait_ms, logger.preview(job.text, limit=60),
        )

        try:
            if job.cancelled:
                job.out_q.put(None)
                continue

            options = {
                "voice_id": job.voice,
                "temperature": job.temperature,
                "top_p": job.top_p,
                "max_tokens": job.max_tokens,
                "min_p": job.min_p,
                "pre_buffer_size": DEFAULT_PRE_BUFFER,
            }

            t_gen_start = time.perf_counter()
            t_first = None
            total_pcm_samples = 0
            acc = bytearray()

            for sr, chunk in engine.stream_tts_sync(job.text, options=options):  # type: ignore[arg-type]
                if job.cancelled:
                    break
                pcm = chunk.flatten().astype(np.int16)
                total_pcm_samples += pcm.size
                out_bytes = pcm.tobytes()

                if out_bytes:
                    if t_first is None:
                        t_first = time.perf_counter()
                    acc.extend(out_bytes)
                    if len(acc) >= 4096:
                        try:
                            job.out_q.put(bytes(acc), timeout=30)
                        except queue.Full:
                            job.cancelled = True
                            break
                        acc.clear()

            if acc:
                try:
                    job.out_q.put(bytes(acc), timeout=30)
                except queue.Full:
                    job.cancelled = True

            audio_s = total_pcm_samples / SAMPLE_RATE if total_pcm_samples else 0
            gen_s = time.perf_counter() - t_gen_start
            ttfa_ms = (t_first - t_gen_start) * 1000 if t_first else 0
            rtf = (gen_s / audio_s) if audio_s > 0 else 0
            status = "cancelled" if job.cancelled else "ok"
            logger.server(
                "TTS-Perf: [%s] worker=%s %s | ttfa=%.0fms audio=%.1fs rtf=%.2fx",
                job.id, worker_id, status, ttfa_ms, audio_s, rtf,
            )

        except Exception as e:
            logger.server("TTS-Perf: [%s] worker=%s ERROR: %s", job.id, worker_id, e)
        finally:
            job.out_q.put(None)  # signal end
            with _current_jobs_lock:
                current_jobs.discard(job)

app = Flask(__name__)

@app.route("/tts", methods=["POST", "GET"])
def tts():
    if request.method == "POST":
        data = request.get_json(force=True, silent=True) or {}
    else:
        data = request.args

    text = (data.get("text") or "").strip()
    voice = data.get("voice") or _settings.TTS_VOICE
    try:
        temperature = float(data.get("temperature", DEFAULT_TEMP))
        top_p = float(data.get("top_p", _settings.TTS_TOP_P))
        max_tokens = int(data.get("max_tokens", DEFAULT_MAX_TOKENS))
        min_p = float(data.get("min_p", _settings.TTS_MIN_P))
    except (TypeError, ValueError):
        return jsonify({"error": "bad numeric params"}), 400
    min_p = max(0.0, min(1.0, min_p))

    if not text:
        return jsonify({"error": "empty text"}), 400
    if voice not in VOICES:
        voice = _settings.TTS_VOICE

    if job_queue.qsize() >= MAX_QUEUE_DEPTH:
        return jsonify({"error": "queue full", "queue_depth": job_queue.qsize()}), 503

    job = Job(text, voice, temperature, top_p, max_tokens, min_p)
    job_queue.put(job)

    def stream():
        t_first_yield = None
        total_bytes = 0
        chunks_out = 0
        try:
            while True:
                chunk = job.out_q.get()
                if chunk is None:
                    break
                if t_first_yield is None:
                    t_first_yield = time.perf_counter()
                    dt_first = (t_first_yield - job.started_at) * 1000 if job.started_at else 0
                    logger.server("TTS-Stream: [%s] first-yield | dt_first=%.0fms queued=%d", job.id, dt_first, job_queue.qsize())
                total_bytes += len(chunk)
                chunks_out += 1
                yield chunk
        except GeneratorExit:
            job.cancelled = True
        finally:
            dt_total = (time.perf_counter() - job.started_at) * 1000 if job.started_at and t_first_yield else 0
            logger.server("TTS-Stream: [%s] done | chunks=%d bytes=%d dt_total=%.0fms", job.id, chunks_out, total_bytes, dt_total)

    content_type = f"audio/L16;rate={SAMPLE_RATE};channels=1"

    headers = {
        "Content-Type": content_type,
        "X-Job-Id": job.id,
        "X-Sample-Rate": str(SAMPLE_RATE),
        "Cache-Control": "no-store",
    }
    return Response(stream(), headers=headers)

@app.route("/abort", methods=["POST"])
def abort():
    drained = 0
    while not job_queue.empty():
        try:
            j = job_queue.get_nowait()
            if j is not None:
                j.cancelled = True
                j.out_q.put(None)
                drained += 1
        except queue.Empty:
            break

    with _current_jobs_lock:
        cancelled_count = len(current_jobs)
        for job in current_jobs:
            job.cancelled = True

    return jsonify({
        "status": "ok",
        "drained": drained,
        "current_cancelled": cancelled_count,
    })

@app.route("/health", methods=["GET"])
def health():
    with _current_jobs_lock:
        active = len(current_jobs)
    return jsonify({
        "status": "ok" if len(engines) == _settings.TTS_NUM_WORKERS else "loading",
        "workers": len(engines),
        "active_jobs": active,
        "queue_depth": job_queue.qsize(),
        "voices": VOICES,
        "sample_rate": SAMPLE_RATE,
    })

def load_engines_and_warm():
    global engines
    logger.server("Loading up to %d Orpheus engines (llama.cpp + CUDA)...", _settings.TTS_NUM_WORKERS)
    for i in range(_settings.TTS_NUM_WORKERS):
        t0 = time.perf_counter()
        try:
            engine = OrpheusCpp(n_gpu_layers=-1, verbose=False, lang="en")
        except Exception as e:
            logger.server("  engine %d FAILED: %s", i + 1, e)
            logger.server("  stopping at %d engine(s).", len(engines))
            break
        logger.server("  engine %d/%d loaded in %.1fs", i + 1, _settings.TTS_NUM_WORKERS, time.perf_counter() - t0)
        engines.append(engine)
        time.sleep(1)

    if not engines:
        raise RuntimeError("No Orpheus engines could be loaded. Check VRAM and that no other TTS server is running.")

    actual_workers = len(engines)
    logger.server("Warming up %d engine(s)...", actual_workers)
    for i, engine in enumerate(engines):
        for _ in engine.stream_tts_sync(  # type: ignore[arg-type]
            "Hello.",
            options={"voice_id": DEFAULT_VOICE, "temperature": DEFAULT_TEMP,
                     "top_p": DEFAULT_TOP_P, "max_tokens": 200, "min_p": DEFAULT_MIN_P, "pre_buffer_size": 0},
        ):
            pass
        logger.server("  engine %d/%d warm", i + 1, actual_workers)
    logger.server("Ready.")

def main():
    load_engines_and_warm()

    actual_workers = len(engines)
    for i in range(actual_workers):
        worker = threading.Thread(
            target=worker_loop,
            args=(i, engines[i]),
            daemon=True,
            name=f"orpheus-worker-{i}",
        )
        worker.start()

    logger.server("Orpheus TTS server on %s:%s", HOST, PORT)
    logger.server("Workers: %d (requested %d)", actual_workers, _settings.TTS_NUM_WORKERS)
    logger.server("Voices: %s", ", ".join(VOICES))
    logger.server("Max queue depth: %d", MAX_QUEUE_DEPTH)
    app.run(host=HOST, port=PORT, threaded=True, use_reloader=False)

if __name__ == "__main__":
    main()
