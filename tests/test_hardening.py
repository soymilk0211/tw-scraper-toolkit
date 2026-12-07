"""審查後補強：瀏覽器 SSRF、快取原子寫入、Content-Length、解析容錯、CLI 友善錯誤。"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from scraper_toolkit.browser import DynamicFetcher
from scraper_toolkit.cli import main
from scraper_toolkit.examples.mops_financials import parse_ixbrl_facts
from scraper_toolkit.examples.pcc_tenders import _parse_amount
from scraper_toolkit.http_client import FetchError, FileCache, PoliteClient
from scraper_toolkit.pagination import paginate_cursor


@pytest.mark.parametrize("url", ["http://127.0.0.1/x", "http://10.0.0.5/", "http://169.254.169.254/latest", "file:///etc/passwd"])
def test_browser_blocks_private_and_non_http(url):
    with pytest.raises(FetchError):
        DynamicFetcher(respect_robots=False).fetch_html(url)


def test_browser_route_guard_aborts_private_redirect_target():
    f = DynamicFetcher(respect_robots=False)
    bad, ok = MagicMock(), MagicMock()
    bad.request.url = "http://127.0.0.1/admin"
    ok.request.url = "https://8.8.8.8/"
    f._route_guard(bad)
    f._route_guard(ok)
    bad.abort.assert_called_once()
    bad.continue_.assert_not_called()
    ok.continue_.assert_called_once()


def test_filecache_roundtrip_leaves_no_tmp(tmp_path):
    c = FileCache(tmp_path)
    c.set("u", b"data")
    assert c.get("u") == b"data"
    assert not list(tmp_path.glob("*.tmp"))


def test_content_length_rejected_before_body(mock_server):
    base, _ = mock_server
    client = PoliteClient(respect_robots=False, allow_private=True, max_bytes=1, min_delay=0, jitter=0)
    with pytest.raises(FetchError, match="超過上限"):
        client.get(f"{base}/robots.txt")


def test_cursor_cycle_includes_initial():
    calls = []

    def fetch(c):
        calls.append(c)
        return [c], "a"

    list(paginate_cursor(fetch, initial_cursor="a"))
    assert calls == ["a"]


@pytest.mark.parametrize("raw,want", [("-1,234", -1234), ("12.5", 12), ("NT$ 3,200,000", 3200000), ("待定", None), ("", None), (None, None)])
def test_parse_amount(raw, want):
    assert _parse_amount(raw) == want


def test_ixbrl_bad_scale_does_not_abort():
    xml = (
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:ix="http://www.xbrl.org/2013/inlineXBRL">'
        '<ix:nonFraction name="a:B" contextRef="c" unitRef="TWD" scale="abc">5</ix:nonFraction>'
        '<ix:nonFraction name="a:C" contextRef="c" unitRef="TWD" scale="2">5</ix:nonFraction></html>'
    )
    facts = parse_ixbrl_facts(xml.encode())
    assert [f["value"] for f in facts] == [None, 500]


def test_cli_missing_file_is_friendly(capsys):
    assert main(["pcc", "--input", "nope.html", "--output", "x.csv"]) == 2
    err = capsys.readouterr().err
    assert "找不到檔案" in err and "Traceback" not in err


def test_cli_bad_json_is_friendly(tmp_path, capsys):
    bad = tmp_path / "a.json"
    bad.write_text("{oops")
    assert main(["pcc", "--input", str(bad), "--output", str(tmp_path / "o.csv")]) == 2
    assert "無法解析" in capsys.readouterr().err


def test_cli_private_url_blocked_friendly(capsys):
    assert main(["pcc", "--url", "http://127.0.0.1:9/x.json", "--output", "o.csv"]) == 2
    assert "抓取失敗" in capsys.readouterr().err
