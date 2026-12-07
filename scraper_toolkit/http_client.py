"""Polite HTTP client with custom UA, robots.txt, rate limiting + jitter,
exponential backoff retry, timeout, SSRF guard, and optional caching.

Adapted and extended from the cloud-scheduled-crawler template.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import os
import random
import socket
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests

log = logging.getLogger("scraper_toolkit.http")

RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_REDIRECTS = 5


class FetchError(Exception):
    """Raised when an HTTP request fails after retries or hits a non-retryable error."""


class Disallowed(Exception):
    """Raised when robots.txt disallows fetching the target URL."""


class MemoryCache:
    """In-memory response cache with optional TTL (seconds)."""

    def __init__(self, ttl_seconds: Optional[float] = 3600.0, clock: Callable[[], float] = time.monotonic):
        self.ttl_seconds = ttl_seconds
        self.clock = clock
        self._store: dict[str, tuple[float, bytes]] = {}

    def get(self, url: str) -> Optional[bytes]:
        entry = self._store.get(url)
        if entry is None:
            return None
        ts, data = entry
        if self.ttl_seconds is not None and (self.clock() - ts) > self.ttl_seconds:
            self._store.pop(url, None)
            return None
        return data

    def set(self, url: str, data: bytes) -> None:
        self._store[url] = (self.clock(), data)

    def clear(self) -> None:
        self._store.clear()


class FileCache:
    """Simple filesystem response cache with optional TTL (seconds)."""

    def __init__(self, cache_dir: str | Path, ttl_seconds: Optional[float] = 3600.0,
                 clock: Callable[[], float] = time.time):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.ttl_seconds = ttl_seconds
        self.clock = clock

    def _paths(self, url: str) -> tuple[Path, Path]:
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
        return self.cache_dir / f"{digest}.bin", self.cache_dir / f"{digest}.meta.json"

    def get(self, url: str) -> Optional[bytes]:
        data_path, meta_path = self._paths(url)
        if not data_path.exists() or not meta_path.exists():
            return None
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            ts = float(meta["ts"])
        except (ValueError, KeyError, OSError):
            return None
        if self.ttl_seconds is not None and (self.clock() - ts) > self.ttl_seconds:
            return None
        try:
            return data_path.read_bytes()
        except OSError:
            return None

    def set(self, url: str, data: bytes) -> None:
        data_path, meta_path = self._paths(url)
        # 先寫暫存檔再 os.replace，讀者不會看到半成品；先換資料、最後換 meta（meta 是命中條件）
        for path, payload in (
            (data_path, data),
            (meta_path, json.dumps({"url": url, "ts": self.clock()}, ensure_ascii=False).encode("utf-8")),
        ):
            tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_bytes(payload)
            os.replace(tmp, path)


def guard_url(url: str, *, allow_private: bool = False) -> None:
    """基本 SSRF 防護：只允許 http/https，且解析後須為公開 IP（allow_private=True 時略過）。

    shortcut: 檢查與實際連線之間仍有 DNS rebinding 空窗，高敏感環境請加出口 proxy／防火牆。
    """
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise FetchError(f"{url} 只支援 http/https")
    if allow_private:
        return
    try:
        infos = socket.getaddrinfo(
            p.hostname,
            p.port or (443 if p.scheme == "https" else 80),
            proto=socket.IPPROTO_TCP,
        )
    except socket.gaierror as e:
        raise FetchError(f"{url} DNS 解析失敗：{e}") from e
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global:
            raise FetchError(f"{url} 解析到非公開位址 {ip}，已封鎖")


class PoliteClient:
    """Polite HTTP client supporting robots.txt, rate limit + jitter,
    exponential backoff retry, timeout, SSRF guard, and optional caching.
    """

    def __init__(
        self,
        user_agent: str = "ScraperToolkit/0.1 (+https://github.com/soymilk0211/scraper-toolkit)",
        min_delay: float = 1.5,
        jitter: float = 0.5,
        max_retries: int = 3,
        backoff_base: float = 1.0,
        timeout: float = 10.0,
        respect_robots: bool = True,
        allow_private: bool = False,
        max_bytes: int = 10_000_000,
        cache: Optional[MemoryCache | FileCache] = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        session: Optional[requests.Session] = None,
    ):
        self.ua = user_agent
        self.min_delay = min_delay
        self.jitter = jitter
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.timeout = timeout
        self.respect_robots = respect_robots
        self.allow_private = allow_private
        self.max_bytes = max_bytes
        self.cache = cache
        self.sleep = sleep
        self.clock = clock
        self.session = session or requests.Session()
        self._last: Optional[float] = None
        self._robots: dict[str, RobotFileParser] = {}

    def _guard(self, url: str) -> None:
        guard_url(url, allow_private=self.allow_private)

    def _http(self, url: str, check_robots: bool = True, headers: Optional[dict[str, str]] = None) -> tuple[int, bytes]:
        """GET with manual redirect handling (SSRF & robots checked on every hop)."""
        req_headers = {"User-Agent": self.ua}
        if headers:
            req_headers.update(headers)
        for _ in range(MAX_REDIRECTS + 1):
            self._guard(url)
            r = self.session.get(
                url,
                headers=req_headers,
                timeout=self.timeout,
                allow_redirects=False,
                stream=True,
            )
            try:
                if r.is_redirect and "location" in r.headers:
                    url = urljoin(url, r.headers["location"])
                    if check_robots and self.respect_robots and not self.allowed(url):
                        raise Disallowed(url)
                    continue
                declared = r.headers.get("content-length", "")
                if declared.isdigit() and int(declared) > self.max_bytes:
                    raise FetchError(f"{url} 宣告大小 {declared} 位元組，超過上限 {self.max_bytes}")
                body: list[bytes] = []
                total = 0
                for chunk in r.iter_content(65536):
                    total += len(chunk)
                    if total > self.max_bytes:
                        raise FetchError(f"{url} 回應超過上限 {self.max_bytes} 位元組")
                    body.append(chunk)
                return r.status_code, b"".join(body)
            finally:
                r.close()
        raise FetchError(f"{url} exceeded {MAX_REDIRECTS} redirects")

    def _wait(self, url: str) -> None:
        """Ensure at least max(min_delay, Crawl-delay) + jitter since last request."""
        if self._last is None:
            return
        gap = max(self.min_delay, self._crawl_delay(url)) + random.uniform(0, self.jitter)
        remaining = gap - (self.clock() - self._last)
        if remaining > 0:
            self.sleep(remaining)

    def _crawl_delay(self, url: str) -> float:
        rp = self._robots.get(self._origin(url))
        return float((rp and rp.crawl_delay(self.ua)) or 0)

    @staticmethod
    def _origin(url: str) -> str:
        p = urlparse(url)
        return f"{p.scheme}://{p.netloc}"

    def allowed(self, url: str) -> bool:
        """Check robots.txt for the target URL, caching per origin."""
        origin = self._origin(url)
        if origin not in self._robots:
            rp = RobotFileParser()
            try:
                self._wait(url)
                status, body = self._http(origin + "/robots.txt", check_robots=False)
                if status == 200:
                    rp.parse(body.decode("utf-8", "replace").splitlines())
                elif 400 <= status < 500:
                    rp.parse([])  # No robots.txt -> allow
                else:
                    rp.disallow_all = True  # 5xx -> fail closed
            except (requests.RequestException, FetchError):
                rp.disallow_all = True
            finally:
                self._last = self.clock()
            rp.modified()
            self._robots[origin] = rp
        return self._robots[origin].can_fetch(self.ua, url)

    def get(self, url: str, *, use_cache: bool = True, headers: Optional[dict[str, str]] = None) -> bytes:
        """Fetch URL and return raw bytes.

        Raises Disallowed if blocked by robots.txt, or FetchError on failure.
        """
        if self.respect_robots and not self.allowed(url):
            raise Disallowed(url)

        if use_cache and self.cache is not None:
            cached = self.cache.get(url)
            if cached is not None:
                return cached

        err: Optional[str] = None
        for attempt in range(self.max_retries + 1):
            self._wait(url)
            try:
                status, body = self._http(url, headers=headers)
                if status in RETRY_STATUS:
                    err = f"HTTP {status}"
                elif status >= 400:
                    raise FetchError(f"{url} HTTP {status} (not retried)")
                else:
                    if use_cache and self.cache is not None:
                        self.cache.set(url, body)
                    return body
            except requests.RequestException as e:
                err = repr(e)
            finally:
                self._last = self.clock()
            if attempt < self.max_retries:
                delay = self.backoff_base * (2 ** attempt) + random.uniform(0, self.jitter)
                log.warning("%s failed (%s), retrying in %.2fs (%d/%d)", url, err, delay, attempt + 1, self.max_retries)
                self.sleep(delay)
        raise FetchError(f"{url} failed after {self.max_retries} retries: {err}")

    def get_text(self, url: str, encoding: str = "utf-8", **kwargs: Any) -> str:
        return self.get(url, **kwargs).decode(encoding, errors="replace")

    def get_json(self, url: str, **kwargs: Any) -> Any:
        return json.loads(self.get_text(url, **kwargs))

    def close(self) -> None:
        self.session.close()

    def __enter__(self) -> "PoliteClient":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()
