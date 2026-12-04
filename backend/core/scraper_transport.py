import asyncio
import random
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from core.background import spawn
from core.config import get_settings
from core.locale import accept_language, browser_locale

try:
    from playwright.async_api import async_playwright
    from playwright.async_api import Error as PlaywrightError
except ImportError:
    async_playwright = None

    class PlaywrightError(Exception):
        pass

BLOCKED_STATUS_CODES = {401, 403, 407, 408, 409, 425, 429, 451, 503}

@dataclass(frozen=True)
class ScraperProfile:
    name: str
    headers: dict[str, str]

@dataclass(frozen=True)
class ScraperResponse:
    url: str
    final_url: str
    status_code: int
    text: str
    profile: str
    attempt: int
    elapsed_ms: int
    mode: str

class ScraperBlockedError(RuntimeError):
    def __init__(self, message: str, *, url: str, status_code: int | None = None, profile: str | None = None):
        super().__init__(message)
        self.url = url
        self.status_code = status_code
        self.profile = profile

class RenderedScraperUnavailableError(RuntimeError):
    pass

class _RenderedLoopThread:
    def __init__(self):
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        loop = self._loop
        return bool(loop and loop.is_running())

    async def run(self, coro: Any):
        await asyncio.to_thread(self._ensure_started)
        loop = self._loop
        if loop is None:
            raise RenderedScraperUnavailableError("Rendered scraper worker did not start")
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        return await asyncio.wrap_future(future)

    async def close(self):
        loop = self._loop
        if loop is None or not loop.is_running():
            return
        await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(ScraperTransport._close_rendered_browser_in_current_loop(), loop))
        loop.call_soon_threadsafe(loop.stop)
        thread = self._thread
        if thread and thread.is_alive():
            await asyncio.to_thread(thread.join, 5)
        with self._lock:
            self._loop = None
            self._thread = None
            self._ready.clear()

    def _ensure_started(self):
        with self._lock:
            thread = self._thread
            if thread is None or not thread.is_alive():
                self._ready.clear()
                self._thread = threading.Thread(target=self._run_loop, name="scraper-rendered-loop", daemon=True)
                self._thread.start()
        self._ready.wait()

    def _run_loop(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        loop.call_soon(self._ready.set)
        try:
            loop.run_forever()
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()

class ScraperTransport:
    _host_cooldowns: dict[str, datetime] = {}
    _host_next_allowed: dict[str, float] = {}
    _inflight: dict[tuple[Any, ...], asyncio.Task[ScraperResponse]] = {}
    _http_clients: dict[float, httpx.AsyncClient] = {}
    _state_lock = asyncio.Lock()
    _rendered_lock = asyncio.Lock()
    _rendered_playwright: Any = None
    _rendered_browser_instance: Any = None
    _rendered_browser_key: tuple[Any, ...] | None = None
    _rendered_semaphore: asyncio.Semaphore | None = None
    _rendered_semaphore_limit = 0
    _profile_index = 0

    def __init__(self, name: str, *, timeout: float | None = None, profiles: tuple[ScraperProfile, ...] | None = None):
        settings = get_settings()
        self.name = name
        self.timeout = timeout or settings.SCRAPER_HTTP_TIMEOUT
        self.max_retries = settings.SCRAPER_MAX_RETRIES
        self.retry_base_delay = settings.SCRAPER_RETRY_BASE_DELAY
        self.cooldown_seconds = settings.SCRAPER_BLOCKED_COOLDOWN_SECONDS
        self.request_jitter = settings.SCRAPER_REQUEST_JITTER_SECONDS
        self.host_min_interval = settings.SCRAPER_HOST_MIN_INTERVAL_SECONDS
        self.rotate_headers = settings.SCRAPER_ROTATE_HEADERS
        self.inflight_dedupe = settings.SCRAPER_INFLIGHT_DEDUPE
        self.profiles = profiles or DEFAULT_SCRAPER_PROFILES

    async def fetch_text(
        self,
        url: str,
        *,
        locale: str | None = None,
        headers: dict[str, str] | None = None,
        blocked_markers: tuple[str, ...] = (),
        mode: str = "http",
    ) -> ScraperResponse:
        clean_mode = _scraper_mode(mode)
        if not self.inflight_dedupe:
            return await self._fetch_by_mode(clean_mode, url, locale=locale, headers=headers, blocked_markers=blocked_markers)
        key = _request_key(clean_mode, url, locale, headers, blocked_markers)
        async with ScraperTransport._state_lock:
            task = ScraperTransport._inflight.get(key)
            if task is None:
                task = asyncio.create_task(self._fetch_by_mode(clean_mode, url, locale=locale, headers=headers, blocked_markers=blocked_markers))
                ScraperTransport._inflight[key] = task
                task.add_done_callback(lambda done, request_key=key: spawn(ScraperTransport._drop_inflight(request_key, done)))
        return await asyncio.shield(task)

    async def _fetch_by_mode(
        self,
        clean_mode: str,
        url: str,
        *,
        locale: str | None,
        headers: dict[str, str] | None,
        blocked_markers: tuple[str, ...],
    ) -> ScraperResponse:
        if clean_mode == "rendered":
            return await self._fetch_rendered_text(url, locale=locale, headers=headers, blocked_markers=blocked_markers)
        if clean_mode == "auto":
            try:
                return await self._fetch_text(url, locale=locale, headers=headers, blocked_markers=blocked_markers, cooldown_on_block=False)
            except ScraperBlockedError:
                return await self._fetch_rendered_text(url, locale=locale, headers=headers, blocked_markers=blocked_markers)
        return await self._fetch_text(url, locale=locale, headers=headers, blocked_markers=blocked_markers, cooldown_on_block=True)

    async def _fetch_text(
        self,
        url: str,
        *,
        locale: str | None,
        headers: dict[str, str] | None,
        blocked_markers: tuple[str, ...],
        cooldown_on_block: bool,
    ) -> ScraperResponse:
        host = _host(url)
        cooldown_remaining = await self._cooldown_remaining(host)
        if cooldown_remaining > 0:
            raise ScraperBlockedError(
                f"Scraper host cooling down for {round(cooldown_remaining)}s after a block: {host}",
                url=url,
            )
        last_error: Exception | None = None
        for attempt in range(1, self.max_retries + 2):
            await self._request_pause()
            await self._wait_for_host_slot(host)
            profile = await self._next_profile(locale)
            merged_headers = {**profile.headers, **(headers or {})}
            started = time.perf_counter()
            try:
                client = await self._get_http_client()
                response = await client.get(url, headers=merged_headers)
                elapsed_ms = round((time.perf_counter() - started) * 1000)
                text = response.text or ""
                if response.status_code in BLOCKED_STATUS_CODES or _contains_marker(text, blocked_markers):
                    error = ScraperBlockedError(
                        f"Scraper blocked for {url} status={response.status_code}",
                        url=url,
                        status_code=response.status_code,
                        profile=profile.name,
                    )
                    if cooldown_on_block and attempt > self.max_retries:
                        await self._cooldown_host(host)
                    raise error
                response.raise_for_status()
                return ScraperResponse(
                    url=url,
                    final_url=str(response.url),
                    status_code=response.status_code,
                    text=text,
                    profile=profile.name,
                    attempt=attempt,
                    elapsed_ms=elapsed_ms,
                    mode="http",
                )
            except (httpx.HTTPError, OSError, ScraperBlockedError) as e:
                last_error = e
                if attempt > self.max_retries or _is_permanent_http_error(e):
                    raise
                await self._retry_delay(attempt)
        if last_error:
            raise last_error
        raise RuntimeError(f"Scraper failed for {url}")

    async def _fetch_rendered_text(
        self,
        url: str,
        *,
        locale: str | None,
        headers: dict[str, str] | None,
        blocked_markers: tuple[str, ...],
    ) -> ScraperResponse:
        settings = get_settings()
        if not settings.SCRAPER_RENDERED_ENABLED:
            raise RenderedScraperUnavailableError("Rendered scraper is disabled")
        if async_playwright is None:
            raise RenderedScraperUnavailableError("Playwright is not installed")
        host = _host(url)
        cooldown_remaining = await self._cooldown_remaining(host)
        if cooldown_remaining > 0:
            raise ScraperBlockedError(
                f"Scraper host cooling down for {round(cooldown_remaining)}s after a block: {host}",
                url=url,
            )
        last_error: Exception | None = None
        for attempt in range(1, self.max_retries + 2):
            await self._request_pause()
            await self._wait_for_host_slot(host)
            profile = await self._next_profile(locale)
            try:
                if settings.SCRAPER_RENDERED_WORKER_THREAD:
                    return await _rendered_worker.run(self._fetch_rendered_text_direct(
                        url,
                        locale=locale,
                        headers=headers,
                        blocked_markers=blocked_markers,
                        profile=profile,
                    ))
                return await self._fetch_rendered_text_direct(
                    url,
                    locale=locale,
                    headers=headers,
                    blocked_markers=blocked_markers,
                    profile=profile,
                )
            except ScraperBlockedError:
                await self._cooldown_host(host)
                raise
            except RenderedScraperUnavailableError:
                raise
            except (PlaywrightError, OSError) as e:
                last_error = e
                if attempt > self.max_retries:
                    raise RuntimeError(f"Rendered scraper failed for {url}: {e}") from e
                await self._retry_delay(attempt)
        if last_error:
            raise RuntimeError(f"Rendered scraper failed for {url}: {last_error}") from last_error
        raise RuntimeError(f"Rendered scraper failed for {url}")

    async def _fetch_rendered_text_direct(
        self,
        url: str,
        *,
        locale: str | None,
        headers: dict[str, str] | None,
        blocked_markers: tuple[str, ...],
        profile: ScraperProfile,
    ) -> ScraperResponse:
        settings = get_settings()
        semaphore = await self._rendered_context_semaphore()
        async with semaphore:
            started = time.perf_counter()
            launch_options = _rendered_launch_options(settings)
            extra_headers = {**profile.headers, **(headers or {})}
            extra_headers.pop("User-Agent", None)
            timeout_ms = int(settings.SCRAPER_RENDERED_TIMEOUT * 1000)
            context = None
            page = None
            playwright = None
            try:
                if settings.SCRAPER_RENDERED_USER_DATA_DIR:
                    playwright = await async_playwright().start()
                    context = await playwright.chromium.launch_persistent_context(
                        settings.SCRAPER_RENDERED_USER_DATA_DIR,
                        user_agent=profile.headers.get("User-Agent"),
                        locale=browser_locale(locale),
                        extra_http_headers=extra_headers,
                        timeout=timeout_ms,
                        **launch_options,
                    )
                else:
                    browser = await self._get_rendered_browser(launch_options, timeout_ms)
                    context = await browser.new_context(
                        user_agent=profile.headers.get("User-Agent"),
                        locale=browser_locale(locale),
                        extra_http_headers=extra_headers,
                    )
                blocked_types = _rendered_blocked_resource_types(settings)
                if blocked_types:
                    async def route_handler(route: Any):
                        if route.request.resource_type in blocked_types:
                            await route.abort()
                            return
                        await route.continue_()
                    await context.route("**/*", route_handler)
                page = await context.new_page()
                response = await page.goto(
                    url,
                    wait_until=settings.SCRAPER_RENDERED_WAIT_UNTIL,
                    timeout=timeout_ms,
                )
                if settings.SCRAPER_RENDERED_SETTLE_MS > 0:
                    await page.wait_for_timeout(settings.SCRAPER_RENDERED_SETTLE_MS)
                await self._scroll_rendered_page(page)
                text = await page.content()
                status_code = response.status if response else 0
                elapsed_ms = round((time.perf_counter() - started) * 1000)
                if status_code in BLOCKED_STATUS_CODES or _contains_marker(text, blocked_markers):
                    raise ScraperBlockedError(
                        f"Rendered scraper blocked for {url} status={status_code}",
                        url=url,
                        status_code=status_code,
                        profile=profile.name,
                    )
                return ScraperResponse(
                    url=url,
                    final_url=page.url,
                    status_code=status_code,
                    text=text,
                    profile=profile.name,
                    attempt=1,
                    elapsed_ms=elapsed_ms,
                    mode="rendered",
                )
            finally:
                if page:
                    await page.close()
                if context:
                    await context.close()
                if playwright:
                    await playwright.stop()

    async def _scroll_rendered_page(self, page: Any):
        settings = get_settings()
        if settings.SCRAPER_RENDERED_SCROLL_PASSES <= 0:
            return
        for _ in range(settings.SCRAPER_RENDERED_SCROLL_PASSES):
            await page.evaluate("window.scrollBy(0, Math.max(window.innerHeight, 900))")
            if settings.SCRAPER_RENDERED_SCROLL_SETTLE_MS > 0:
                await page.wait_for_timeout(settings.SCRAPER_RENDERED_SCROLL_SETTLE_MS)
        await page.evaluate("window.scrollTo(0, 0)")

    async def _rendered_context_semaphore(self) -> asyncio.Semaphore:
        settings = get_settings()
        limit = 1 if settings.SCRAPER_RENDERED_USER_DATA_DIR else max(1, settings.SCRAPER_RENDERED_MAX_CONTEXTS)
        async with ScraperTransport._rendered_lock:
            if ScraperTransport._rendered_semaphore is None or ScraperTransport._rendered_semaphore_limit != limit:
                ScraperTransport._rendered_semaphore = asyncio.Semaphore(limit)
                ScraperTransport._rendered_semaphore_limit = limit
            return ScraperTransport._rendered_semaphore

    async def _get_rendered_browser(self, launch_options: dict[str, Any], timeout_ms: int):
        key = _rendered_browser_key(launch_options)
        async with ScraperTransport._rendered_lock:
            browser = ScraperTransport._rendered_browser_instance
            if browser and ScraperTransport._rendered_browser_key == key and browser.is_connected():
                return browser
            await ScraperTransport._close_rendered_browser_direct()
            playwright = await async_playwright().start()
            try:
                browser = await playwright.chromium.launch(timeout=timeout_ms, **launch_options)
            except (PlaywrightError, OSError, RuntimeError, asyncio.TimeoutError, asyncio.CancelledError):
                await playwright.stop()
                raise
            ScraperTransport._rendered_playwright = playwright
            ScraperTransport._rendered_browser_instance = browser
            ScraperTransport._rendered_browser_key = key
            return browser

    @classmethod
    async def close_rendered_browser(cls):
        if _rendered_worker.running:
            await _rendered_worker.close()
            return
        await cls._close_rendered_browser_in_current_loop()

    @classmethod
    async def _close_rendered_browser_in_current_loop(cls):
        async with cls._rendered_lock:
            await cls._close_rendered_browser_direct()

    @classmethod
    async def _close_rendered_browser_direct(cls):
        browser = cls._rendered_browser_instance
        playwright = cls._rendered_playwright
        cls._rendered_browser_instance = None
        cls._rendered_playwright = None
        cls._rendered_browser_key = None
        if browser:
            await browser.close()
        if playwright:
            await playwright.stop()

    async def _get_http_client(self) -> httpx.AsyncClient:
        async with ScraperTransport._state_lock:
            client = ScraperTransport._http_clients.get(self.timeout)
            if client is None or client.is_closed:
                client = httpx.AsyncClient(timeout=self.timeout, follow_redirects=True)
                ScraperTransport._http_clients[self.timeout] = client
            return client

    @classmethod
    async def close_http_clients(cls):
        async with cls._state_lock:
            clients = list(cls._http_clients.values())
            cls._http_clients.clear()
        for client in clients:
            if not client.is_closed:
                await client.aclose()

    async def _next_profile(self, locale: str | None) -> ScraperProfile:
        async with self._state_lock:
            if self.rotate_headers:
                profile = self.profiles[self._profile_index % len(self.profiles)]
                ScraperTransport._profile_index += 1
            else:
                profile = self.profiles[0]
        headers = dict(profile.headers)
        headers["Accept-Language"] = accept_language(locale)
        return ScraperProfile(profile.name, headers)

    async def _request_pause(self):
        if self.request_jitter > 0:
            await asyncio.sleep(random.uniform(0, self.request_jitter))

    async def _wait_for_host_slot(self, host: str):
        if self.host_min_interval <= 0:
            return
        async with ScraperTransport._state_lock:
            now = time.monotonic()
            next_allowed = self._host_next_allowed.get(host, now)
            wait = max(0.0, next_allowed - now)
            self._host_next_allowed[host] = max(now, next_allowed) + self.host_min_interval
        if wait > 0:
            await asyncio.sleep(wait)

    async def _cooldown_host(self, host: str):
        async with ScraperTransport._state_lock:
            self._host_cooldowns[host] = datetime.now(timezone.utc) + timedelta(seconds=self.cooldown_seconds)

    async def _cooldown_remaining(self, host: str) -> float:
        async with ScraperTransport._state_lock:
            cooldown_until = self._host_cooldowns.get(host)
        if not cooldown_until:
            return 0.0
        return max(0.0, (cooldown_until - datetime.now(timezone.utc)).total_seconds())

    async def _retry_delay(self, attempt: int):
        delay = self.retry_base_delay * (2 ** max(0, attempt - 1))
        jitter = random.uniform(0, self.request_jitter) if self.request_jitter > 0 else 0
        await asyncio.sleep(delay + jitter)

    @classmethod
    async def _drop_inflight(cls, key: tuple[Any, ...], task: asyncio.Task[ScraperResponse]):
        async with cls._state_lock:
            if cls._inflight.get(key) is task:
                cls._inflight.pop(key, None)

_rendered_worker = _RenderedLoopThread()

def _host(url: str) -> str:
    parsed = urlparse(url)
    return parsed.netloc.lower()

def _scraper_mode(mode: str | None) -> str:
    clean = (mode or "http").strip().lower()
    return clean if clean in {"http", "rendered", "auto"} else "http"

def _request_key(
    mode: str,
    url: str,
    locale: str | None,
    headers: dict[str, str] | None,
    blocked_markers: tuple[str, ...],
) -> tuple[Any, ...]:
    return (
        mode,
        url,
        locale or "",
        tuple(sorted((headers or {}).items())),
        tuple(sorted(marker.lower() for marker in blocked_markers)),
    )

def _is_permanent_http_error(error: Exception) -> bool:
    return isinstance(error, httpx.HTTPStatusError) and 400 <= error.response.status_code < 500

def _contains_marker(text: str, markers: tuple[str, ...]) -> bool:
    clean = text.lower()
    return any(marker.lower() in clean for marker in markers)

def _rendered_launch_options(settings: Any) -> dict[str, Any]:
    launch_options = {
        "headless": settings.SCRAPER_RENDERED_HEADLESS,
        "args": ["--no-sandbox", "--disable-dev-shm-usage"],
    }
    executable_path = _browser_executable_path(settings.SCRAPER_RENDERED_EXECUTABLE_PATH)
    if executable_path:
        launch_options["executable_path"] = executable_path
    return launch_options

def _rendered_browser_key(launch_options: dict[str, Any]) -> tuple[Any, ...]:
    return (
        launch_options.get("headless"),
        launch_options.get("executable_path"),
        tuple(launch_options.get("args") or []),
    )

def _rendered_blocked_resource_types(settings: Any) -> set[str]:
    raw = getattr(settings, "SCRAPER_RENDERED_BLOCK_RESOURCE_TYPES", "") or ""
    return {part.strip().lower() for part in raw.split(",") if part.strip()}

def _browser_executable_path(configured: str | None) -> str | None:
    candidates = [
        configured,
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/usr/bin/google-chrome",
        "C:/Program Files/Google/Chrome/Application/chrome.exe",
        "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
        "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
        "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return None

DEFAULT_SCRAPER_PROFILES = (
    ScraperProfile(
        "chrome_windows",
        {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "Upgrade-Insecure-Requests": "1",
        },
    ),
    ScraperProfile(
        "edge_windows",
        {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36 Edg/125.0",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "Upgrade-Insecure-Requests": "1",
        },
    ),
    ScraperProfile(
        "chrome_macos",
        {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "Upgrade-Insecure-Requests": "1",
        },
    ),
    ScraperProfile(
        "firefox_linux",
        {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:126.0) Gecko/20100101 Firefox/126.0",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "Upgrade-Insecure-Requests": "1",
        },
    ),
    ScraperProfile(
        "safari_macos",
        {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "Upgrade-Insecure-Requests": "1",
        },
    ),
)