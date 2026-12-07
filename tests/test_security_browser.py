"""DynamicFetcher 的安全回歸測試：以假的 Playwright 物件驗證邏輯，未使用真實瀏覽器。"""
from __future__ import annotations

import pytest

from scraper_toolkit.browser import DynamicFetcher
from scraper_toolkit.http_client import Disallowed, FetchError


class Req:
    def __init__(self, url, nav=False):
        self.url = url
        self._nav = nav

    def is_navigation_request(self):
        return self._nav


class Route:
    def __init__(self, url, nav=False):
        self.request = Req(url, nav)
        self.result = None

    def abort(self, why):
        self.result = "abort"

    def continue_(self):
        self.result = "continue"


class Ctx:
    handler = None

    def route(self, pattern, fn):
        self.handler = fn

    def new_page(self):
        ctx = self

        class Page:
            def goto(self, *a, **k):
                pass

            def wait_for_selector(self, *a, **k):
                pass

            def content(self):
                return "<html/>"

        return Page()

    def close(self):
        pass


class Browser:
    def __init__(self):
        self.ctx = Ctx()
        self.kwargs = {}

    def new_context(self, **kw):
        self.kwargs = kw
        return self.ctx


class FakeRobots:
    def __init__(self, blocked=()):
        self.blocked = blocked
        self.asked = []

    def allowed(self, url):
        self.asked.append(url)
        return not any(b in url for b in self.blocked)


def make(**kw):
    kw.setdefault("allow_private", True)
    f = DynamicFetcher(**kw)
    f._browser = Browser()
    return f


@pytest.mark.parametrize("url", ["file:///etc/passwd", "javascript:1", "chrome://settings", "view-source:http://x/"])
def test_dangerous_navigation_targets_are_rejected(url):
    with pytest.raises(FetchError):
        make(allow_private=False).fetch_html(url)


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://169.254.169.254/latest/meta-data/", "http://[::1]/"])
def test_private_navigation_targets_are_rejected(url):
    with pytest.raises(FetchError):
        make(allow_private=False).fetch_html(url)


@pytest.mark.parametrize("sub", ["http://127.0.0.1/x", "file:///etc/passwd", "ftp://a/", "http://[::1]/",
                                 "data:text/html,x", "blob:http://a/b", "ws://127.0.0.1/", "wss://169.254.169.254/"])
def test_private_or_non_http_subresources_are_aborted(sub):
    f = make(allow_private=False, respect_robots=False)
    f.fetch_html("http://93.184.216.34/")
    r = Route(sub)
    f._browser.ctx.handler(r)
    assert r.result == "abort"


def test_robots_is_enforced_by_default_even_without_client():
    f = make(respect_robots=True)
    assert f.respect_robots is True
    f.robots_client = FakeRobots(blocked=["/private"])
    with pytest.raises(Disallowed):
        f.fetch_html("http://93.184.216.34/private")


def test_default_robots_client_is_created_when_missing():
    f = make(respect_robots=True)
    assert f.robots_client is None
    assert f._robots() is f.robots_client


def test_navigation_requests_are_checked_against_robots_but_subresources_are_not():
    robots = FakeRobots(blocked=["/admin"])
    f = make(robots_client=robots)
    f.fetch_html("http://93.184.216.34/")
    nav = Route("http://93.184.216.34/admin", nav=True)
    sub = Route("http://93.184.216.34/admin/logo.png", nav=False)
    f._browser.ctx.handler(nav)
    f._browser.ctx.handler(sub)
    assert (nav.result, sub.result) == ("abort", "continue")


def test_service_workers_are_blocked():
    f = make(respect_robots=False)
    f.fetch_html("http://93.184.216.34/")
    assert f._browser.kwargs.get("service_workers") == "block"
