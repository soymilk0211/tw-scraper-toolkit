"""解析成本、異常數值、匯出相容性、robots 規則比對、分頁上限的安全回歸測試（只用本機假伺服器與假資料）。"""
from __future__ import annotations

import csv
import io
import json
import logging
import time

import pytest
from openpyxl import load_workbook

from scraper_toolkit.cli import main
from scraper_toolkit.examples.mops_financials import parse_ixbrl_facts, parse_mops_openapi_json
from scraper_toolkit.examples.pcc_tenders import parse_pcc_html
from scraper_toolkit.exporters import export_csv, export_excel
from scraper_toolkit.http_client import Disallowed, FetchError, FileCache, PoliteClient, _Robots, redact_url
from scraper_toolkit.pagination import paginate_cursor, paginate_next_link

from test_security_http import client, reply, serve, url, servers  # noqa: F401  (servers 為 fixture)


def _ixbrl(scale: str, text: str = "5") -> str:
    return (
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:ix="http://www.xbrl.org/2013/inlineXBRL">'
        f'<ix:nonFraction name="Revenue" contextRef="c1" unitRef="TWD" scale="{scale}">{text}</ix:nonFraction></html>'
    )


# --- iXBRL scale / 異常數值 --------------------------------------------------

@pytest.mark.parametrize("scale", ["5000000", "400", "-400", "99999999999"])
def test_ixbrl_extreme_scale_is_rejected_quickly(scale):
    t0 = time.monotonic()
    facts = parse_ixbrl_facts(_ixbrl(scale))
    assert time.monotonic() - t0 < 2
    assert facts[0]["value"] is None


def test_ixbrl_normal_scale_still_works():
    assert parse_ixbrl_facts(_ixbrl("3", "2"))[0]["value"] == 2000


@pytest.mark.parametrize("year", ["inf", "1e999", "-inf", "nan"])
def test_json_non_finite_year_does_not_crash(year):
    rows = parse_mops_openapi_json(json.dumps([{"年度": year, "公司代號": "1"}]))
    assert rows[0]["fiscal_year"] == year


@pytest.mark.parametrize("payload", ["[" * 200_000, '{"a":' * 200_000])
def test_deeply_nested_json_gives_friendly_error(tmp_path, payload, capsys):
    f = tmp_path / "x.json"
    f.write_text(payload)
    assert main(["mops", "--input", str(f), "--output", str(tmp_path / "o.csv")]) == 2
    assert "Traceback" not in capsys.readouterr().err


def test_broken_xlsx_incremental_gives_friendly_error(tmp_path, capsys):
    out = tmp_path / "o.xlsx"
    out.write_bytes(b"not a zip")
    f = tmp_path / "x.json"
    f.write_text('[{"公司代號":"1"}]')
    assert main(["mops", "--input", str(f), "--format", "excel", "--output", str(out), "--incremental"]) == 2
    assert "Traceback" not in capsys.readouterr().err


# --- HTML：未閉合儲存格不得造成二次方成本 ---------------------------------------

def _unclosed_last_td(n: int) -> str:
    row = "<tr><td>1</td><td>機關</td><td><a href='/t'>標案</a></td><td>公開</td><td>115/03/15</td><td>115/03/20</td><td>1,000"
    return "<table id='tpam'><tbody>" + row * n + "</tbody></table>"


def test_unclosed_last_td_parsing_is_linear():
    parse_pcc_html(_unclosed_last_td(100))  # 暖機
    t0 = time.monotonic()
    rows = parse_pcc_html(_unclosed_last_td(4000))
    elapsed = time.monotonic() - t0
    assert len(rows) == 4000
    assert elapsed < 5
    assert rows[0]["budget_twd"] == 1000  # 巢狀的後續列不會混進本格


# --- 匯出：控制字元與超長欄位 ----------------------------------------------------

def test_excel_export_strips_illegal_control_characters(tmp_path):
    out = tmp_path / "o.xlsx"
    export_excel([{"id": "1", "title": "a\x01b\x0bc"}], out)
    ws = load_workbook(out).active
    assert ws.cell(2, 2).value == "abc"


def test_incremental_csv_survives_very_long_field(tmp_path):
    out = tmp_path / "o.csv"
    export_csv([{"id": "1", "title": "x" * 300_000}], out)
    res = export_csv([{"id": "2", "title": "y"}], out, key_fields=["id"], incremental=True)
    assert res.total_rows == 2


# --- 機密遮蔽 --------------------------------------------------------------------

@pytest.mark.parametrize("tail", ["'SECRETTAIL", ")SECRETTAIL", '"SECRETTAIL'])
def test_redaction_covers_query_after_delimiters(servers, caplog, tail):
    caplog.set_level(logging.WARNING)
    srv, _ = servers({"/p": lambda h: reply(h, b"", 500)})
    with pytest.raises(FetchError) as ei:
        client(max_retries=1, backoff_base=0).get(url(srv, f"/p?key=AAA{tail}"))
    assert "SECRETTAIL" not in str(ei.value) + caplog.text
    assert "SECRETTAIL" not in redact_url(f"http://h/p?k=1{tail}")


# --- robots.txt（RFC 9309）--------------------------------------------------------

def _allowed(robots: str, path: str, agent: str = "ScraperToolkit/0.1") -> bool:
    return _Robots(robots.splitlines(), agent).allowed("http://x" + path)


@pytest.mark.parametrize("path,ok", [
    ("/private/a.pdf", False), ("/private/a.html", True), ("/private/deep/a.PDF", True),
])
def test_robots_wildcard_and_end_anchor(path, ok):
    assert _allowed("User-agent: *\nDisallow: /private/*.pdf$\n", path) is ok


def test_robots_midpath_wildcard():
    assert not _allowed("User-agent: *\nDisallow: /*/deep/\n", "/private/deep/x")


def test_robots_longest_match_wins_regardless_of_order():
    txt = "User-agent: *\nAllow: /\nDisallow: /admin\nAllow: /admin/public\n"
    assert not _allowed(txt, "/admin/secret")
    assert _allowed(txt, "/admin/public/x")
    assert _allowed(txt, "/other")


def test_robots_tie_prefers_allow():
    assert _allowed("User-agent: *\nDisallow: /a\nAllow: /a\n", "/a")


def test_robots_bom_does_not_disable_first_line():
    assert not _allowed("﻿User-agent: *\nDisallow: /admin\n", "/admin/x")


def test_robots_specific_agent_group_overrides_star():
    txt = "User-agent: *\nDisallow: /\n\nUser-agent: ScraperToolkit\nDisallow: /admin\n"
    assert _allowed(txt, "/ok") and not _allowed(txt, "/admin")


def test_robots_empty_disallow_allows_all_and_query_is_matched():
    assert _allowed("User-agent: *\nDisallow:\n", "/x")
    assert not _allowed("User-agent: *\nDisallow: /search?q=\n", "/search?q=1")


def test_robots_percent_encoded_path_is_matched(servers):
    srv, hits = servers({"/robots.txt": lambda h: reply(h, b"User-agent: *\nDisallow: /admin\n")})
    with pytest.raises(Disallowed):
        client(respect_robots=True).get(url(srv, "/%61dmin/x"))
    assert all(not p.startswith("/%61dmin") for p, _ in hits)


def test_robots_wildcard_blocks_real_request(servers):
    srv, hits = servers({
        "/robots.txt": lambda h: reply(h, b"\xef\xbb\xbfUser-agent: *\nDisallow: /private/*.pdf\n"),
        "/private/x.pdf": lambda h: reply(h, b"secret"),
    })
    with pytest.raises(Disallowed):
        client(respect_robots=True).get(url(srv, "/private/x.pdf"))
    assert all(p != "/private/x.pdf" for p, _ in hits)


# --- 快取：內網模式與一般模式不共用 ------------------------------------------------

def test_cache_filled_in_private_mode_is_not_served_to_strict_client(servers, tmp_path):
    srv, _ = servers({"/secret": lambda h: reply(h, b"INTERNAL")})
    target = url(srv, "/secret")
    assert client(cache=FileCache(tmp_path / "c")).get(target) == b"INTERNAL"
    strict = PoliteClient(min_delay=0, jitter=0, max_retries=0, respect_robots=False,
                          sleep=lambda s: None, cache=FileCache(tmp_path / "c"))
    with pytest.raises(FetchError):
        strict.get(target)


# --- 分頁 -------------------------------------------------------------------------

def test_next_link_default_page_cap():
    n = 0

    def fetch(u):
        nonlocal n
        n += 1
        return [n], f"/p/{n}"

    assert len(list(paginate_next_link("http://x/p/0", fetch))) == 1000


def test_cursor_default_page_cap():
    c = 0

    def fetch(cur):
        nonlocal c
        c += 1
        return [c], f"c{c}"

    assert len(list(paginate_cursor(fetch))) == 1000


def test_next_link_cross_origin_is_refused_by_default():
    seen = []

    def fetch(u):
        seen.append(u)
        return [1], "http://evil.example/steal"

    with pytest.raises(ValueError):
        list(paginate_next_link("http://good.example/a", fetch))
    assert seen == ["http://good.example/a"]
    out = list(paginate_next_link("http://good.example/a", lambda u: ([1], None if "evil" in u else "http://evil.example/z"), same_origin=False))
    assert out == [1, 1]


# --- proxy 環境警告 -----------------------------------------------------------------

def test_proxy_env_triggers_warning(monkeypatch, caplog):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    caplog.set_level(logging.WARNING)
    PoliteClient()
    assert "proxy" in caplog.text.lower()
