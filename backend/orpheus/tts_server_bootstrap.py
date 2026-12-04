import atexit
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Optional
from urllib.parse import urlparse

from core.config import get_settings
_settings = get_settings()
from services import logger

_SERVER_PORT = urlparse(_settings.TTS_SERVER_URL).port or 8080
_SERVER_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tts_server_orpheus.py")
_backend_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_proc: Optional[subprocess.Popen] = None
_lock = threading.Lock()
_atexit_registered = False

def _kill_any_existing():
    if os.name == "nt":
        _kill_any_existing_windows()
    else:
        _kill_any_existing_linux()

def _kill_any_existing_windows():
    def _ps_query(ps_command):
        try:
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", ps_command],
                text=True, stderr=subprocess.DEVNULL, timeout=10,
            )
        except (subprocess.SubprocessError, OSError):
            return []
        return out.splitlines()

    def _kill_pids(pids):
        seen = set()
        for line in pids:
            pid = line.strip()
            if not pid or pid == "0" or pid in seen:
                continue
            seen.add(pid)
            subprocess.run(["taskkill", "/F", "/PID", pid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    _kill_pids(_ps_query(
        f"Get-CimInstance Win32_Process | Where-Object {{ $_.CommandLine -like '*tts_server_orpheus.py*' }} | "
        f"Select-Object -ExpandProperty ProcessId"
    ))
    _kill_pids(_ps_query(
        f"Get-NetTCPConnection -LocalPort {_SERVER_PORT} -State Listen -ErrorAction SilentlyContinue | "
        f"Select-Object -ExpandProperty OwningProcess"
    ))
    time.sleep(0.5)

def _kill_any_existing_linux():
    try:
        out = subprocess.check_output(
            ["lsof", "-ti", f":{_SERVER_PORT}"], text=True, stderr=subprocess.DEVNULL, timeout=5
        )
        for line in out.splitlines():
            pid = line.strip()
            if pid:
                subprocess.run(["kill", "-9", pid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (subprocess.SubprocessError, OSError):
        pass
    try:
        subprocess.run(
            ["pkill", "-f", "tts_server_orpheus.py"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except (subprocess.SubprocessError, OSError):
        pass
    time.sleep(0.5)

def _poll_health(timeout=180, proc: Optional[subprocess.Popen] = None):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if proc is not None and proc.poll() is not None:
            logger.error("TTS server exited with code %s before becoming ready.", proc.returncode)
            return False
        try:
            with urllib.request.urlopen(f"{_settings.TTS_SERVER_URL}/health", timeout=1.5) as r:
                if r.status == 200:
                    data = json.loads(r.read().decode("utf-8"))
                    if data.get("status") == "ok":
                        return True
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
            pass
        time.sleep(0.5)
    return False

def _watch(proc: Optional[subprocess.Popen]):
    if _poll_health(proc=proc):
        logger.info("TTS server is ready (bootstrap /health ok).")
    else:
        logger.error("TTS server FAILED to become ready.")

def start():
    global _proc, _atexit_registered

    if _settings.TTS_SERVER_EXTERNAL:
        logger.info("TTS bootstrap: external server mode -> %s", _settings.TTS_SERVER_URL)
        threading.Thread(target=_watch, args=(None,), daemon=True, name="tts-bootstrap-external").start()
        return

    with _lock:
        if _proc is not None and _proc.poll() is None:
            return

        _kill_any_existing()
        logger.info("TTS bootstrap launching Orpheus subprocess on %s:%s...", _settings.TTS_SERVER_HOST, _SERVER_PORT)
        creationflags = 0
        if os.name == "nt":
            creationflags = subprocess.CREATE_NEW_PROCESS_GROUP
        env = os.environ.copy()
        env["PYTHONPATH"] = _backend_root
        _proc = subprocess.Popen(
            [sys.executable, _SERVER_SCRIPT],
            cwd=_backend_root,
            env=env,
            creationflags=creationflags,
        )
        launched = _proc

    threading.Thread(target=_watch, args=(launched,), daemon=True, name="tts-bootstrap").start()
    if not _atexit_registered:
        atexit.register(stop)
        _atexit_registered = True

def stop():
    if _settings.TTS_SERVER_EXTERNAL:
        return
    global _proc
    with _lock:
        if _proc is not None and _proc.poll() is None:
            try:
                _proc.terminate()
                _proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                _proc.kill()
        _proc = None
        _kill_any_existing()
