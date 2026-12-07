"""Tests for optional Playwright DynamicFetcher."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from scraper_toolkit.browser import DynamicFetcher, PlaywrightUnavailableError, is_playwright_available
from scraper_toolkit.http_client import Disallowed, PoliteClient


def test_missing_playwright_raises_helpful_error(monkeypatch):
    fetcher = DynamicFetcher(respect_robots=False, allow_private=True)

    def _fail():
        raise PlaywrightUnavailableError("Playwright is not installed.")

    monkeypatch.setattr(fetcher, "_load_sync_playwright", _fail)
    with pytest.raises(PlaywrightUnavailableError, match="not installed"):
        fetcher.fetch_html("https://example.invalid")


def test_dynamic_fetcher_with_mocked_playwright(monkeypatch):
    fake_page = MagicMock()
    fake_page.content.return_value = "<html><body><div id='app'>Rendered</div></body></html>"
    fake_context = MagicMock()
    fake_context.new_page.return_value = fake_page
    fake_browser = MagicMock()
    fake_browser.new_context.return_value = fake_context
    fake_pw_instance = MagicMock()
    fake_pw_instance.chromium.launch.return_value = fake_browser
    fake_sync_pw = MagicMock()
    fake_sync_pw.return_value.start.return_value = fake_pw_instance

    fetcher = DynamicFetcher(user_agent="MockPW/1.0", respect_robots=False, allow_private=True)
    monkeypatch.setattr(fetcher, "_load_sync_playwright", lambda: fake_sync_pw)

    with fetcher as f:
        html = f.fetch_html("https://example.invalid/spa", wait_for_selector="#app")

    assert "Rendered" in html
    fake_browser.new_context.assert_called_once_with(user_agent="MockPW/1.0", service_workers="block")
    fake_page.wait_for_selector.assert_called_once_with("#app", timeout=30_000)
    fake_browser.close.assert_called_once()
    fake_pw_instance.stop.assert_called_once()


def test_dynamic_fetcher_respects_robots(mock_server, fake_clock):
    base, _ = mock_server
    robots_client = PoliteClient(
        user_agent="PWBot/1.0",
        min_delay=0.0,
        jitter=0.0,
        allow_private=True,
        sleep=fake_clock.sleep,
        clock=fake_clock.clock,
    )
    fetcher = DynamicFetcher(respect_robots=True, robots_client=robots_client, allow_private=True)
    with pytest.raises(Disallowed):
        fetcher.fetch_html(f"{base}/private/secret")


@pytest.mark.skipif(not is_playwright_available(), reason="Playwright is optional and not installed")
def test_playwright_optional_smoke(mock_server):
    base, _ = mock_server
    with DynamicFetcher(respect_robots=False, allow_private=True) as fetcher:
        html = fetcher.fetch_html(f"{base}/page")
    assert "Hello" in html
