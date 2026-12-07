"""Optional Playwright dynamic page fetcher.

Playwright is NOT required for core functionality. It is imported lazily only
when DynamicFetcher is used.
"""
from __future__ import annotations

import importlib.util
from typing import Any, Optional

from scraper_toolkit.http_client import Disallowed, FetchError, PoliteClient, guard_url, redact_url


class PlaywrightUnavailableError(RuntimeError):
    """Raised when Playwright is requested but not installed."""


def is_playwright_available() -> bool:
    """Return True if the `playwright` package is importable."""
    return importlib.util.find_spec("playwright") is not None


class DynamicFetcher:
    """Render JavaScript-heavy pages with Playwright (optional dependency)."""

    def __init__(
        self,
        user_agent: str = "ScraperToolkit/0.1 (+https://github.com/soymilk0211/scraper-toolkit)",
        headless: bool = True,
        respect_robots: bool = True,
        robots_client: Optional[PoliteClient] = None,
        timeout_ms: int = 30_000,
        allow_private: bool = False,
    ):
        self.user_agent = user_agent
        self.headless = headless
        self.respect_robots = respect_robots
        self.robots_client = robots_client
        self.timeout_ms = timeout_ms
        self.allow_private = allow_private
        self._playwright: Any = None
        self._browser: Any = None

    def _load_sync_playwright(self) -> Any:
        try:
            from playwright.sync_api import sync_playwright
            return sync_playwright
        except ImportError as exc:
            raise PlaywrightUnavailableError(
                "尚未安裝 Playwright。請執行：pip install playwright && playwright install chromium"
            ) from exc

    def start(self) -> "DynamicFetcher":
        if self._browser is not None:
            return self
        sync_playwright = self._load_sync_playwright()
        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.launch(headless=self.headless)
        return self

    def close(self) -> None:
        if self._browser is not None:
            self._browser.close()
            self._browser = None
        if self._playwright is not None:
            self._playwright.stop()
            self._playwright = None

    def fetch_html(
        self,
        url: str,
        *,
        wait_for_selector: Optional[str] = None,
        wait_until: str = "networkidle",
        timeout_ms: Optional[int] = None,
    ) -> str:
        """Load URL in headless Chromium and return rendered HTML."""
        guard_url(url, allow_private=self.allow_private)
        if self.respect_robots and not self._robots().allowed(url):
            raise Disallowed(redact_url(url))

        if self._browser is None:
            self.start()

        timeout = timeout_ms if timeout_ms is not None else self.timeout_ms
        context = self._browser.new_context(user_agent=self.user_agent, service_workers="block")
        context.route("**/*", self._route_guard)  # 轉址與子資源也逐一檢查
        try:
            page = context.new_page()
            page.goto(url, wait_until=wait_until, timeout=timeout)
            if wait_for_selector:
                page.wait_for_selector(wait_for_selector, timeout=timeout)
            return str(page.content())
        finally:
            context.close()

    def _robots(self) -> PoliteClient:
        """遵守 robots 但沒給 client 時，自動建立一個（同 UA、同 allow_private），不再靜默略過。"""
        if self.robots_client is None:
            self.robots_client = PoliteClient(user_agent=self.user_agent, allow_private=self.allow_private)
        return self.robots_client

    def _route_guard(self, route: Any) -> None:
        try:
            guard_url(route.request.url, allow_private=self.allow_private)
            # 頁面導覽（含轉址）也要遵守 robots；子資源（圖片、腳本）不檢查
            if self.respect_robots and route.request.is_navigation_request() and not self._robots().allowed(route.request.url):
                raise Disallowed(route.request.url)
        except (FetchError, Disallowed):
            route.abort("blockedbyclient")
        else:
            route.continue_()

    def __enter__(self) -> "DynamicFetcher":
        return self.start()

    def __exit__(self, *args: Any) -> None:
        self.close()
