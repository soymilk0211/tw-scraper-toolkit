"""Tests for pagination iterators against the local mock HTTP server."""
from __future__ import annotations

from urllib.parse import urlencode

from scraper_toolkit.http_client import PoliteClient
from scraper_toolkit.pagination import paginate_cursor, paginate_next_link, paginate_page_number


def _client(fake_clock) -> PoliteClient:
    return PoliteClient(
        user_agent="PaginationTest/1.0",
        min_delay=0.0,
        jitter=0.0,
        allow_private=True,
        sleep=fake_clock.sleep,
        clock=fake_clock.clock,
    )


def test_paginate_page_number(mock_server, fake_clock):
    base, _ = mock_server
    client = _client(fake_clock)

    def fetch(page: int):
        data = client.get_json(f"{base}/paged?page={page}")
        return data["items"], data["has_more"]

    items = list(paginate_page_number(fetch))
    assert [i["id"] for i in items] == [1, 2, 3, 4, 5]

    limited = list(paginate_page_number(fetch, max_pages=2))
    assert [i["id"] for i in limited] == [1, 2, 3, 4]


def test_paginate_next_link(mock_server, fake_clock):
    base, _ = mock_server
    client = _client(fake_clock)

    def fetch_and_parse(url: str):
        data = client.get_json(url)
        return data["items"], data["next"]

    items = list(paginate_next_link(f"{base}/list/1", fetch_and_parse))
    assert [i["id"] for i in items] == ["a1", "a2", "a3"]


def test_paginate_next_link_stops_on_cycle():
    calls = 0

    def cyclic_fetch(url: str):
        nonlocal calls
        calls += 1
        return [{"url": url}], "https://example.invalid/loop"

    items = list(paginate_next_link("https://example.invalid/loop", cyclic_fetch))
    assert len(items) == 1
    assert calls == 1


def test_paginate_cursor(mock_server, fake_clock):
    base, _ = mock_server
    client = _client(fake_clock)

    def fetch(cursor):
        query = f"?{urlencode({'cursor': cursor})}" if cursor else ""
        data = client.get_json(f"{base}/cursor{query}")
        return data["items"], data["next_cursor"]

    items = list(paginate_cursor(fetch))
    assert [i["id"] for i in items] == ["c1", "c2", "c3"]
