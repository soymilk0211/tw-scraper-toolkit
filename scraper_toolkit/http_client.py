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
import posixpath
import random
import re
import socket
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import unquote, urljoin, urlparse
from urllib.request import getproxies

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool

log = logging.getLogger("scraper_toolkit.http")

RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_REDIRECTS = 5
MAX_CRAWL_DELAY = 60.0  # robots.txt 的 Crawl-delay 上限（秒），避免惡意站台讓程式睡死
_QUERY_RE = re.compile(r"\?\S*")  # 到空白為止（寧可多遮蔽：' ) 等字元都可能是查詢字串的一部分）


def redact_url(url: str) -> str:
    """遮蔽 URL 的帳密與查詢字串（常夾帶 token），供錯誤訊息與日誌使用。"""
    try:
        p = urlparse(url)
        port = p.port
    except ValueError:
        return _redact_text(url)
    if not p.scheme or not p.hostname:
        return _redact_text(url)
    host = f"{p.hostname}:{port}" if port else p.hostname
    return f"{p.scheme}://{host}{p.path}" + ("?…" if p.query else "")


def _iter_body(r: requests.Response):  # type: ignore[no-untyped-def]
    """逐段讀回應；用 read1（有資料就回）才能在慢速滴灌時及時檢查總時限，舊版 urllib3 退回 iter_content。"""
    read1 = getattr(r.raw, "read1", None)
    if read1 is None:
        yield from r.iter_content(65536)
        return
    while True:
        chunk = read1(65536, decode_content=True)
        if not chunk:
            return
        yield chunk


def _redact_text(text: str) -> str:
    return _QUERY_RE.sub("?…", text)


class _Robots:
    """RFC 9309 的 robots.txt 比對：支援 * 與 $ 萬用字元、最長規則優先（同長度 Allow 優先）、略過 BOM。"""

    def __init__(self, lines: list[str], agent: str, *, disallow_all: bool = False):
        self.disallow_all = disallow_all
        self.delay = 0.0
        self._rules: list[tuple[bool, re.Pattern[str], int]] = []
        token = re.split(r"[/\s]", agent.strip(), maxsplit=1)[0].lower()
        groups: dict[str, list[tuple[str, str]]] = {}
        agents: list[str] = []
        in_rules = False
        for raw in lines:
            line = raw.lstrip("\ufeff").split("#", 1)[0].strip()
            field, sep, value = line.partition(":")
            if not sep:
                continue
            field, value = field.strip().lower(), value.strip()
            if field == "user-agent":
                if in_rules:
                    agents, in_rules = [], False
                agents.append(value.lower())
                groups.setdefault(value.lower(), [])
            elif field in ("allow", "disallow", "crawl-delay") and agents:
                in_rules = True
                for a in agents:
                    groups[a].append((field, value))
        chosen = groups.get(token) if token in groups else groups.get("*", [])
        for field, value in chosen:
            if field == "crawl-delay":
                try:
                    self.delay = max(0.0, float(value))
                except ValueError:
                    pass
            elif value:  # 空的 Disallow 代表全部允許
                pattern = re.escape(unquote(value)).replace(r"\*", ".*")
                if pattern.endswith(r"\$"):
                    pattern = pattern[:-2] + "$"
                self._rules.append((field == "allow", re.compile(pattern), len(value)))

    def allowed(self, url: str) -> bool:
        if self.disallow_all:
            return False
        p = urlparse(url)
        target = unquote((p.path or "/") + (f"?{p.query}" if p.query else ""))
        best: tuple[int, bool] = (-1, True)
        for allow, pattern, length in self._rules:
            if pattern.match(target) and (length, allow) > best:
                best = (length, allow)
        return best[1]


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
        raise FetchError(f"{redact_url(url)} 只支援 http/https")
    if allow_private:
        return
    try:
        infos = socket.getaddrinfo(
            p.hostname,
            p.port or (443 if p.scheme == "https" else 80),
            proto=socket.IPPROTO_TCP,
        )
    except socket.gaierror as e:
        raise FetchError(f"{redact_url(url)} DNS 解析失敗：{e}") from e
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not _is_public_ip(ip):
            raise FetchError(f"{redact_url(url)} 解析到非公開位址 {ip}，已封鎖")


def _is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """公開位址判斷；IPv6 內嵌 IPv4（mapped／相容／NAT64／6to4）時，內嵌的 IPv4 也必須是公開位址。"""
    if not ip.is_global:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        n = int(ip)
        embedded = []
        if ip.ipv4_mapped:
            embedded.append(ip.ipv4_mapped)
        if n >> 32 in (0, 0xFFFF0000, 0x64FF9B << 64):  # ::a.b.c.d、::ffff:0:a.b.c.d、64:ff9b::/96
            embedded.append(ipaddress.IPv4Address(n & 0xFFFFFFFF))
        if n >> 112 == 0x2002:  # 6to4
            embedded.append(ipaddress.IPv4Address((n >> 80) & 0xFFFFFFFF))
        return all(e.is_global for e in embedded)
    return True


class _PinnedConnMixin:
    """連線建立後、送出請求前，檢查實際連上的對端 IP 是否公開（擋 DNS rebinding：guard 與連線各解析一次的空窗）。"""

    def _new_conn(self):  # type: ignore[no-untyped-def]
        sock = super()._new_conn()  # type: ignore[misc]
        try:
            peer = ipaddress.ip_address(sock.getpeername()[0].split("%")[0])
            if not _is_public_ip(peer):
                raise FetchError(f"連線的實際位址 {peer} 非公開位址，已封鎖（疑似 DNS rebinding）")
        except BaseException:
            sock.close()
            raise
        return sock


class _GuardedHTTPConnection(_PinnedConnMixin, HTTPConnection):
    pass


class _GuardedHTTPSConnection(_PinnedConnMixin, HTTPSConnection):
    pass


class _GuardedHTTPPool(HTTPConnectionPool):
    ConnectionCls = _GuardedHTTPConnection


class _GuardedHTTPSPool(HTTPSConnectionPool):
    ConnectionCls = _GuardedHTTPSConnection


class _GuardedAdapter(HTTPAdapter):
    """直連（未經 proxy）時驗證對端 IP。使用 proxy 時對端是 proxy，此檢查不適用。"""

    def init_poolmanager(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": _GuardedHTTPPool, "https": _GuardedHTTPSPool}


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
        total_timeout: float = 60.0,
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
        self.total_timeout = total_timeout  # 單次回應（含慢速滴灌）的總時限，timeout 只管單次讀取
        self.cache = cache
        self.sleep = sleep
        self.clock = clock
        if session is None:
            session = requests.Session()
            if not allow_private:
                adapter = _GuardedAdapter()
                session.mount("http://", adapter)
                session.mount("https://", adapter)
                if session.trust_env and (getproxies().get("http") or getproxies().get("https")):
                    log.warning("偵測到 HTTP_PROXY／HTTPS_PROXY 環境變數：經 proxy 連線時無法驗證對端 IP，內網防護僅剩 DNS 檢查。")
        self.session = session
        self._last: Optional[float] = None
        self._robots: dict[str, _Robots] = {}

    def _guard(self, url: str) -> None:
        guard_url(url, allow_private=self.allow_private)

    def _http(self, url: str, check_robots: bool = True, headers: Optional[dict[str, str]] = None) -> tuple[int, bytes]:
        """GET with manual redirect handling (SSRF & robots checked on every hop)."""
        base_headers = {"User-Agent": self.ua}
        req_headers = {**base_headers, **(headers or {})}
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
                    prev = url
                    url = urljoin(url, r.headers["location"])
                    if self._origin(url) != self._origin(prev):
                        req_headers = base_headers  # 跨 origin 不轉送 Authorization／Cookie 等自訂標頭
                    if check_robots and self.respect_robots and not self.allowed(url):
                        raise Disallowed(redact_url(url))
                    continue
                declared = r.headers.get("content-length", "")
                if declared.isdigit() and int(declared) > self.max_bytes:
                    raise FetchError(f"{redact_url(url)} 宣告大小 {declared} 位元組，超過上限 {self.max_bytes}")
                body: list[bytes] = []
                total = 0
                deadline = time.monotonic() + self.total_timeout
                for chunk in _iter_body(r):
                    total += len(chunk)
                    if total > self.max_bytes:
                        raise FetchError(f"{redact_url(url)} 回應超過上限 {self.max_bytes} 位元組")
                    if time.monotonic() > deadline:
                        raise FetchError(f"{redact_url(url)} 下載超過總時限 {self.total_timeout:g} 秒")
                    body.append(chunk)
                return r.status_code, b"".join(body)
            finally:
                r.close()
        raise FetchError(f"{redact_url(url)} 轉址超過 {MAX_REDIRECTS} 次")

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
        return min(rp.delay if rp else 0.0, MAX_CRAWL_DELAY)

    @staticmethod
    def _origin(url: str) -> str:
        p = urlparse(url)
        return f"{p.scheme}://{p.netloc}"

    def allowed(self, url: str) -> bool:
        """Check robots.txt for the target URL, caching per origin."""
        origin = self._origin(url)
        if origin not in self._robots:
            rp = _Robots([], self.ua)
            try:
                self._wait(url)
                status, body = self._http(origin + "/robots.txt", check_robots=False)
                if status == 200:
                    rp = _Robots(body.decode("utf-8", "replace").splitlines(), self.ua)
                elif not 400 <= status < 500:
                    rp = _Robots([], self.ua, disallow_all=True)  # 5xx -> fail closed；4xx 視為沒有 robots.txt（RFC 9309）
            except (requests.RequestException, FetchError):
                rp = _Robots([], self.ua, disallow_all=True)
            finally:
                self._last = self.clock()
            self._robots[origin] = rp
        # 原始與「正規化後（requests 實際會送出的路徑）」兩者都要允許，擋 /public/../admin、//admin 繞過
        return all(self._robots[origin].allowed(u) for u in {url, self._canonical(url)})

    @staticmethod
    def _canonical(url: str) -> str:
        p = urlparse(url)
        path = posixpath.normpath("/" + p.path.lstrip("/")) if p.path else "/"
        if p.path.endswith("/") and not path.endswith("/"):
            path += "/"
        return p._replace(path=path).geturl()

    def get(self, url: str, *, use_cache: bool = True, headers: Optional[dict[str, str]] = None) -> bytes:
        """Fetch URL and return raw bytes.

        Raises Disallowed if blocked by robots.txt, or FetchError on failure.
        """
        if self.respect_robots and not self.allowed(url):
            raise Disallowed(redact_url(url))

        cache_key = f"private|{url}" if self.allow_private else url  # 關閉內網防護時抓的內容，不能被一般模式命中
        use_cache = use_cache and not headers  # 帶自訂標頭（如 Authorization）的回應不讀寫快取，避免授權／匿名內容互相命中
        if use_cache and self.cache is not None:
            cached = self.cache.get(cache_key)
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
                    raise FetchError(f"{redact_url(url)} HTTP {status}（不重試）")
                else:
                    if use_cache and self.cache is not None:
                        self.cache.set(cache_key, body)
                    return body
            except requests.RequestException as e:
                err = _redact_text(repr(e))
            finally:
                self._last = self.clock()
            if attempt < self.max_retries:
                delay = self.backoff_base * (2 ** attempt) + random.uniform(0, self.jitter)
                log.warning("%s 請求失敗（%s），%.2f 秒後重試（%d/%d）", redact_url(url), err, delay, attempt + 1, self.max_retries)
                self.sleep(delay)
        raise FetchError(f"{redact_url(url)} 重試 {self.max_retries} 次後仍失敗：{err}")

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
