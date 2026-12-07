"""HTTP 用戶端的安全回歸測試：只連本機假伺服器（127.0.0.1、隨機埠），不連外部網路。"""
from __future__ import annotations

import logging
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from scraper_toolkit.http_client import (
    MAX_CRAWL_DELAY,
    Disallowed,
    FetchError,
    MemoryCache,
    PoliteClient,
    guard_url,
    redact_url,
)


def serve(routes):
    """routes: {path: callable(handler)}；回傳 (server, hits)。hits 記錄 (path, headers)。"""
    hits: list[tuple[str, dict[str, str]]] = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):  # noqa: D401
            return

        def do_GET(self):
            hits.append((self.path, dict(self.headers)))
            fn = routes.get(self.path.split("?")[0])
            if fn is None:
                fn = lambda h: reply(h, b"missing", 404)  # noqa: E731
            fn(self)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, hits


def reply(h, body=b"ok", status=200, headers=None):
    h.send_response(status)
    for k, v in (headers or {}).items():
        h.send_header(k, v)
    h.send_header("Content-Length", str(len(body)))
    h.end_headers()
    h.wfile.write(body)


def client(**kw):
    opts = dict(min_delay=0, jitter=0, max_retries=0, respect_robots=False,
                allow_private=True, sleep=lambda s: None, timeout=5)
    opts.update(kw)
    return PoliteClient(**opts)


def url(srv, path):
    return f"http://127.0.0.1:{srv.server_address[1]}{path}"


@pytest.fixture
def servers():
    made = []

    def make(routes):
        srv, hits = serve(routes)
        made.append(srv)
        return srv, hits

    yield make
    for s in made:
        s.shutdown()
        s.server_close()


# --- 轉址與標頭 ---------------------------------------------------------

def test_custom_headers_not_forwarded_to_other_origin_on_redirect(servers):
    other, other_hits = servers({"/x": lambda h: reply(h, b"x")})
    origin, origin_hits = servers({"/api": lambda h: reply(h, b"", 302, {"Location": url(other, "/x")})})
    client().get(url(origin, "/api"), headers={"Authorization": "Bearer FAKE-TOKEN"})
    assert "Authorization" in origin_hits[0][1]
    assert "Authorization" not in other_hits[0][1]


def test_custom_headers_kept_on_same_origin_redirect(servers):
    srv, hits = servers({
        "/a": lambda h: reply(h, b"", 302, {"Location": "/b"}),
        "/b": lambda h: reply(h, b"ok"),
    })
    client().get(url(srv, "/a"), headers={"Authorization": "Bearer FAKE-TOKEN"})
    assert hits[1][1].get("Authorization") == "Bearer FAKE-TOKEN"


def test_authenticated_response_is_not_cached(servers):
    def handler(h):
        reply(h, b"PRIVATE" if h.headers.get("Authorization") else b"PUBLIC")

    srv, _ = servers({"/d": handler})
    c = client(cache=MemoryCache())
    assert c.get(url(srv, "/d"), headers={"Authorization": "Bearer FAKE"}) == b"PRIVATE"
    assert c.get(url(srv, "/d")) == b"PUBLIC"


# --- SSRF -----------------------------------------------------------------

def test_dns_rebinding_is_blocked_at_connect_time(servers, monkeypatch):
    """guard 時解析到公開 IP、實際連線時解析到 127.0.0.1：必須在送出請求前擋下。"""
    srv, hits = servers({"/secret": lambda h: reply(h, b"INTERNAL-DATA")})
    port = srv.server_address[1]
    real = socket.getaddrinfo
    calls = {"n": 0}

    def flip(host, *a, **k):
        if host == "rebind.test":
            calls["n"] += 1
            ip = "93.184.216.34" if calls["n"] == 1 else "127.0.0.1"
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]
        return real(host, *a, **k)

    monkeypatch.setattr(socket, "getaddrinfo", flip)
    with pytest.raises(FetchError, match="非公開位址"):
        client(allow_private=False).get(f"http://rebind.test:{port}/secret")
    assert hits == []


@pytest.mark.parametrize("host", [
    "127.0.0.1", "localhost", "[::1]", "0.0.0.0", "127.1", "2130706433", "0177.0.0.1", "0x7f000001",
    "169.254.169.254", "[::ffff:127.0.0.1]", "[::ffff:169.254.169.254]", "10.0.0.1", "192.168.1.1",
    "172.16.0.1", "100.64.0.1", "[fe80::1]", "[fd00:ec2::254]",
    "[::127.0.0.1]", "[::ffff:0:127.0.0.1]", "[64:ff9b::7f00:1]", "[2002:7f00:1::]",
])
def test_guard_blocks_private_and_embedded_addresses(host):
    with pytest.raises(FetchError):
        guard_url(f"http://{host}/x")


@pytest.mark.parametrize("target", [
    "file:///etc/passwd", "ftp://example.com/", "gopher://example.com/", "data:text/plain,x",
    "javascript:alert(1)", "//example.com/",
])
def test_guard_rejects_non_http_schemes_even_when_private_allowed(target):
    with pytest.raises(FetchError):
        guard_url(target, allow_private=True)


def test_redirect_to_internal_address_is_blocked(servers):
    internal, internal_hits = servers({"/admin": lambda h: reply(h, b"secret")})
    srv, _ = servers({"/go": lambda h: reply(h, b"", 302, {"Location": url(internal, "/admin")})})
    # 以 allow_private=False 的 guard 驗證：本機位址不得被跟隨
    with pytest.raises(FetchError):
        client(allow_private=False).get(url(srv, "/go"))
    assert internal_hits == []


# --- 回應大小與時限 -----------------------------------------------------

def test_oversized_response_is_rejected(servers):
    srv, _ = servers({"/big": lambda h: reply(h, b"A" * 2_000_000)})
    with pytest.raises(FetchError, match="上限"):
        client(max_bytes=1_000_000).get(url(srv, "/big"))


def test_gzip_bomb_is_capped_after_decompression(servers):
    import gzip
    bomb = gzip.compress(b"\0" * 20_000_000)
    srv, _ = servers({"/z": lambda h: reply(h, bomb, headers={"Content-Encoding": "gzip"})})
    with pytest.raises(FetchError, match="上限"):
        client(max_bytes=1_000_000).get(url(srv, "/z"))


def test_slow_drip_response_hits_total_deadline(servers):
    """每次讀取都在 timeout 內，但總時間拖長：必須被 total_timeout 截斷。"""
    def drip(h):
        h.send_response(200)
        h.send_header("Content-Length", "20")
        h.end_headers()
        try:
            for _ in range(20):
                h.wfile.write(b"x")
                h.wfile.flush()
                time.sleep(0.3)
        except OSError:
            pass

    srv, _ = servers({"/d": drip})
    start = time.monotonic()
    with pytest.raises(FetchError, match="總時限"):
        client(timeout=2.0, total_timeout=1.0).get(url(srv, "/d"))
    assert time.monotonic() - start < 3.5


# --- robots.txt -----------------------------------------------------------

ROBOTS = b"User-agent: *\nDisallow: /admin\n"


@pytest.mark.parametrize("path", ["/admin/x", "/public/../admin/x", "//admin/x", "/./admin/x"])
def test_robots_disallow_cannot_be_bypassed_by_path_tricks(servers, path):
    srv, hits = servers({"/robots.txt": lambda h: reply(h, ROBOTS)})
    with pytest.raises(Disallowed):
        client(respect_robots=True).get(url(srv, path))
    assert all(not p.endswith("/admin/x") for p, _ in hits)


def test_robots_failure_is_fail_closed(servers):
    srv, _ = servers({"/robots.txt": lambda h: reply(h, b"", 503), "/p": lambda h: reply(h, b"ok")})
    with pytest.raises(Disallowed):
        client(respect_robots=True).get(url(srv, "/p"))


def test_crawl_delay_is_capped(servers):
    srv, _ = servers({
        "/robots.txt": lambda h: reply(h, b"User-agent: *\nCrawl-delay: 99999999\n"),
        "/p": lambda h: reply(h, b"ok"),
    })
    slept: list[float] = []
    c = client(respect_robots=True, sleep=slept.append)
    c.get(url(srv, "/p"))
    c.get(url(srv, "/p"))
    assert slept and max(slept) <= MAX_CRAWL_DELAY + 1


# --- 機密不外洩 -----------------------------------------------------------

def test_query_secrets_are_not_in_errors_or_logs(servers, caplog):
    caplog.set_level(logging.WARNING)
    srv, _ = servers({"/x": lambda h: reply(h, b"", 500)})
    with pytest.raises(FetchError) as ei:
        client(max_retries=1, backoff_base=0).get(url(srv, "/x?api_key=SUPERSECRET123"))
    assert "SUPERSECRET123" not in str(ei.value)
    assert "SUPERSECRET123" not in caplog.text


def test_redact_url_hides_userinfo_and_query():
    out = redact_url("https://user:pw@example.com:8443/a/b?token=abc#frag")
    assert out == "https://example.com:8443/a/b?…"
    assert "pw" not in out and "abc" not in out


def test_disallowed_message_hides_query(servers):
    srv, _ = servers({"/robots.txt": lambda h: reply(h, ROBOTS)})
    with pytest.raises(Disallowed) as ei:
        client(respect_robots=True).get(url(srv, "/admin/x?token=SUPERSECRET123"))
    assert "SUPERSECRET123" not in str(ei.value)


# --- 快取檔名 -------------------------------------------------------------

def test_file_cache_names_are_hashes_not_paths(tmp_path):
    from scraper_toolkit.http_client import FileCache

    cache = FileCache(tmp_path / "c")
    for evil in ("http://x/../../etc/passwd", "http://x/\\..\\y", "http://x/\x00z"):
        cache.set(evil, b"d")
    files = list((tmp_path / "c").iterdir())
    assert files and all(f.parent == tmp_path / "c" for f in files)
    assert not (tmp_path / "etc").exists()
