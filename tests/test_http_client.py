"""Tests for PoliteClient: UA, robots.txt, retries, rate limit + jitter, SSRF, and cache."""
from __future__ import annotations

import socket

import pytest

from scraper_toolkit.http_client import Disallowed, FetchError, FileCache, MemoryCache, PoliteClient


def _make_client(fake_clock, **kwargs) -> PoliteClient:
    kwargs.setdefault("user_agent", "ToolkitTestBot/1.0")
    kwargs.setdefault("allow_private", True)
    kwargs.setdefault("min_delay", 0.0)
    kwargs.setdefault("jitter", 0.0)
    return PoliteClient(sleep=fake_clock.sleep, clock=fake_clock.clock, **kwargs)


def test_custom_user_agent_sent(mock_server, fake_clock):
    base, tracker = mock_server
    client = _make_client(fake_clock, user_agent="CustomUA/2.0")
    body = client.get(f"{base}/page")
    assert b"Hello" in body
    assert set(tracker["uas"]) == {"CustomUA/2.0"}


def test_robots_disallow_blocks_request(mock_server, fake_clock):
    base, tracker = mock_server
    client = _make_client(fake_clock)
    with pytest.raises(Disallowed):
        client.get(f"{base}/private/secret")
    assert "/private/secret" not in tracker["hits"]
    assert "/robots.txt" in tracker["hits"]


def test_redirect_to_disallowed_path_blocked(mock_server, fake_clock):
    base, tracker = mock_server
    client = _make_client(fake_clock)
    with pytest.raises(Disallowed):
        client.get(f"{base}/redirect-to-private")
    assert "/private/secret" not in tracker["hits"]


def test_redirect_to_allowed_path_succeeds(mock_server, fake_clock):
    base, _ = mock_server
    client = _make_client(fake_clock)
    assert b"Hello" in client.get(f"{base}/redirect-ok")


def test_retry_on_503_then_success(mock_server, fake_clock):
    base, tracker = mock_server
    client = _make_client(fake_clock, backoff_base=1.0, max_retries=2)
    assert client.get(f"{base}/flaky") == b"ok-after-retry"
    assert tracker["hits"].count("/flaky") == 2
    assert fake_clock.sleeps == [1.0]


def test_exponential_backoff_and_exhaustion(mock_server, fake_clock):
    base, tracker = mock_server
    client = _make_client(fake_clock, backoff_base=1.0, max_retries=3)
    with pytest.raises(FetchError):
        client.get(f"{base}/always500")
    assert tracker["hits"].count("/always500") == 4
    assert fake_clock.sleeps == [1.0, 2.0, 4.0]


def test_404_is_not_retried(mock_server, fake_clock):
    base, tracker = mock_server
    client = _make_client(fake_clock, max_retries=3)
    with pytest.raises(FetchError):
        client.get(f"{base}/missing")
    assert tracker["hits"].count("/missing") == 1


def test_timeout_retried_then_raises(fake_clock):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(5)
    port = sock.getsockname()[1]
    try:
        client = _make_client(
            fake_clock,
            timeout=0.15,
            max_retries=1,
            backoff_base=0.5,
            respect_robots=False,
        )
        with pytest.raises(FetchError):
            client.get(f"http://127.0.0.1:{port}/hang")
        assert fake_clock.sleeps == [0.5]
    finally:
        sock.close()


def test_rate_limit_and_jitter(mock_server, fake_clock):
    base, _ = mock_server
    client = _make_client(fake_clock, min_delay=2.0, jitter=0.5, respect_robots=False)
    for _ in range(4):
        client.get(f"{base}/page")
    assert len(fake_clock.sleeps) == 3
    assert all(2.0 <= s <= 2.5 for s in fake_clock.sleeps)
    assert len(set(fake_clock.sleeps)) > 1


def test_ssrf_guard_blocks_private_ip_by_default(mock_server, fake_clock):
    base, _ = mock_server
    client = _make_client(fake_clock, allow_private=False, respect_robots=False)
    with pytest.raises(FetchError, match="non-public"):
        client.get(f"{base}/page")


def test_max_bytes_guard(mock_server, fake_clock):
    base, _ = mock_server
    client = _make_client(fake_clock, max_bytes=1024, respect_robots=False)
    with pytest.raises(FetchError, match="exceeded"):
        client.get(f"{base}/big")


def test_memory_cache_hit_and_ttl_expiry(mock_server, fake_clock):
    base, tracker = mock_server
    cache = MemoryCache(ttl_seconds=10.0, clock=fake_clock.clock)
    client = _make_client(fake_clock, cache=cache, respect_robots=False)

    first = client.get(f"{base}/page")
    second = client.get(f"{base}/page")
    assert first == second
    assert tracker["hits"].count("/page") == 1

    # Advance clock past TTL
    fake_clock.now += 15.0
    client.get(f"{base}/page")
    assert tracker["hits"].count("/page") == 2


def test_file_cache_hit_and_bypass(mock_server, fake_clock, tmp_path):
    base, tracker = mock_server
    cache = FileCache(tmp_path / "http_cache", ttl_seconds=60.0, clock=fake_clock.clock)
    client = _make_client(fake_clock, cache=cache, respect_robots=False)

    client.get(f"{base}/page")
    client.get(f"{base}/page")
    assert tracker["hits"].count("/page") == 1

    client.get(f"{base}/page", use_cache=False)
    assert tracker["hits"].count("/page") == 2
