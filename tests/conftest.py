"""Shared pytest fixtures: local mock HTTP server for testing pagination, retries,
robots.txt, redirects, and caching without any external network calls.
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import pytest


class FakeClock:
    """Deterministic fake clock & sleep so retry/rate-limit tests run instantly."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def fake_clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def mock_server():
    """Spin up a local http.server on an ephemeral port."""
    tracker = {"hits": [], "uas": [], "flaky_count": 0}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            tracker["hits"].append(self.path)
            tracker["uas"].append(self.headers.get("User-Agent", ""))
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)

            if parsed.path == "/robots.txt":
                body = (
                    "User-agent: *\n"
                    "Disallow: /private/\n"
                    "Crawl-delay: 0\n"
                ).encode("utf-8")
                self._send(200, body, "text/plain")
                return

            if parsed.path == "/page":
                self._send(200, b"<html><title>Demo</title><h1>Hello</h1></html>", "text/html")
                return

            if parsed.path == "/private/secret":
                self._send(200, b"secret", "text/plain")
                return

            if parsed.path == "/redirect-to-private":
                self.send_response(302)
                self.send_header("Location", "/private/secret")
                self.end_headers()
                return

            if parsed.path == "/redirect-ok":
                self.send_response(302)
                self.send_header("Location", "/page")
                self.end_headers()
                return

            if parsed.path == "/flaky":
                tracker["flaky_count"] += 1
                if tracker["flaky_count"] == 1:
                    self._send(503, b"Temporary error", "text/plain")
                else:
                    self._send(200, b"ok-after-retry", "text/plain")
                return

            if parsed.path == "/always500":
                self._send(500, b"boom", "text/plain")
                return

            if parsed.path == "/rate429":
                self._send(429, b"too many requests", "text/plain")
                return

            if parsed.path == "/missing":
                self._send(404, b"not found", "text/plain")
                return

            if parsed.path == "/big":
                self._send(200, b"x" * 2048, "application/octet-stream")
                return

            # Page-number pagination: /paged?page=1..3
            if parsed.path == "/paged":
                page = int(qs.get("page", ["1"])[0])
                pages = {
                    1: {"items": [{"id": 1}, {"id": 2}], "has_more": True},
                    2: {"items": [{"id": 3}, {"id": 4}], "has_more": True},
                    3: {"items": [{"id": 5}], "has_more": False},
                }
                data = pages.get(page, {"items": [], "has_more": False})
                self._send(200, json.dumps(data).encode("utf-8"), "application/json")
                return

            # Next-link pagination: /list/1 -> /list/2 -> /list/3
            if parsed.path.startswith("/list/"):
                num = parsed.path.rsplit("/", 1)[-1]
                mapping = {
                    "1": {"items": [{"id": "a1"}], "next": "/list/2"},
                    "2": {"items": [{"id": "a2"}], "next": "/list/3"},
                    "3": {"items": [{"id": "a3"}], "next": None},
                }
                data = mapping.get(num, {"items": [], "next": None})
                self._send(200, json.dumps(data).encode("utf-8"), "application/json")
                return

            # Cursor pagination: /cursor?cursor=...
            if parsed.path == "/cursor":
                cur = qs.get("cursor", [None])[0]
                mapping = {
                    None: {"items": [{"id": "c1"}], "next_cursor": "tok2"},
                    "tok2": {"items": [{"id": "c2"}], "next_cursor": "tok3"},
                    "tok3": {"items": [{"id": "c3"}], "next_cursor": None},
                }
                data = mapping.get(cur, {"items": [], "next_cursor": None})
                self._send(200, json.dumps(data).encode("utf-8"), "application/json")
                return

            self._send(404, b"unknown", "text/plain")

        def _send(self, code: int, body: bytes, content_type: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", tracker
    finally:
        server.shutdown()
        server.server_close()
