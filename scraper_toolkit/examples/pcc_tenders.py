"""Example 1: Taiwan Government e-Procurement (web.pcc.gov.tw) tender announcements.

Preferred approach:
  1. Official Open Data datasets on data.gov.tw or community open-data JSON APIs
     avoiding direct HTML scraping of web.pcc.gov.tw.
  2. Fallback HTML table parser (`parse_pcc_html`) for saved HTML snapshots or
     strictly rate-limited, low-volume fetches (hard-capped at `max_requests=3`).
"""
from __future__ import annotations

import json
import re
from typing import Any, Sequence
from urllib.parse import urljoin

from bs4 import BeautifulSoup, NavigableString, Tag

from scraper_toolkit.http_client import PoliteClient

PCC_PRIMARY_KEY = ("tender_id",)
PCC_DATE_COLUMNS = ("publish_date", "deadline_date")
MAX_HTML_BYTES = 2_000_000  # 惡意／異常頁面的解析成本上限；超過請先切分或改用開放資料 JSON

_ROC_SLASH_RE = re.compile(r"^(\d{2,3})[/-](\d{1,2})[/-](\d{1,2})$")
_ROC_COMPACT_RE = re.compile(r"^(\d{3})(\d{2})(\d{2})$")
_ISO_DATE_RE = re.compile(r"^(\d{4})[/-](\d{1,2})[/-](\d{1,2})$")


def roc_to_iso_date(raw: Any) -> str:
    """Convert ROC date (e.g. '115/03/15' or '1150315') or ISO date to 'YYYY-MM-DD'."""
    if raw is None:
        return ""
    text = str(raw).strip()
    if not text:
        return ""
    m = _ISO_DATE_RE.match(text)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}"
    m = _ROC_SLASH_RE.match(text)
    if m:
        y, mo, d = int(m.group(1)) + 1911, int(m.group(2)), int(m.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}"
    m = _ROC_COMPACT_RE.match(text)
    if m:
        y, mo, d = int(m.group(1)) + 1911, int(m.group(2)), int(m.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}"
    return text


def _parse_amount(raw: Any) -> int | None:
    """金額轉整數：容許千分位、空白、「元」「NT$」；保留負號；小數四捨五入；無法解析回傳 None。"""
    if raw is None:
        return None
    text = re.sub(r"[,\s元]|NT\$|\$", "", str(raw))
    try:
        return int(round(float(text)))
    except (ValueError, OverflowError):
        return None


def parse_pcc_opendata_json(content: bytes | str) -> list[dict[str, Any]]:
    """Parse PCC Open Data / JSON API payload into normalized tender rows.

    Accepts either a JSON list of records or a dict containing a `records` list.
    """
    text = content.decode("utf-8", errors="replace") if isinstance(content, bytes) else content
    payload = json.loads(text)
    records = payload.get("records", []) if isinstance(payload, dict) else payload
    if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
        raise ValueError("JSON 格式不符：預期為物件陣列，或含 records 物件陣列的物件")

    rows: list[dict[str, Any]] = []
    for rec in records:
        brief = rec.get("brief", {}) if isinstance(rec.get("brief"), dict) else {}
        org_name = rec.get("unit_name") or rec.get("org_name") or ""
        job_number = str(rec.get("job_number") or rec.get("tender_no") or "").strip()
        publish_date = roc_to_iso_date(rec.get("date") or rec.get("publish_date") or "")
        deadline_date = roc_to_iso_date(rec.get("deadline_date") or brief.get("deadline_date") or "")
        tender_id = str(rec.get("tender_id") or f"{rec.get('unit_id', '')}-{job_number}-{publish_date}").strip("-")
        rows.append(
            {
                "tender_id": tender_id,
                "org_name": str(org_name).strip(),
                "job_number": job_number,
                "title": str(brief.get("title") or rec.get("title") or "").strip(),
                "tender_type": str(brief.get("type") or rec.get("tender_type") or "").strip(),
                "budget_twd": _parse_amount(rec.get("budget_twd") or brief.get("budget")),
                "publish_date": publish_date,
                "deadline_date": deadline_date,
                "url": str(rec.get("url") or "").strip(),
            }
        )
    return rows


_CELL_BOUNDARY = {"td", "th", "tr", "table"}


def _own_nodes(cell: Tag):  # type: ignore[no-untyped-def]
    """走訪儲存格自己的內容，不鑽進巢狀 td/tr/table：未閉合的 <td> 會把後面整張表包進來，整棵取文字成本呈二次方。"""
    stack = list(reversed(cell.contents))
    while stack:
        node = stack.pop()
        if isinstance(node, Tag):
            if node.name in _CELL_BOUNDARY:
                continue
            yield node
            stack.extend(reversed(node.contents))
        elif isinstance(node, NavigableString):
            yield node


def _cell_text(cell: Tag, sep: str = " ") -> str:
    return sep.join(t for n in _own_nodes(cell) if isinstance(n, NavigableString) and (t := str(n).strip()))


def _cell_link(cell: Tag) -> Tag | None:
    return next((n for n in _own_nodes(cell) if isinstance(n, Tag) and n.name == "a" and n.get("href")), None)


def parse_pcc_html(content: bytes | str, *, base_url: str = "https://web.pcc.gov.tw") -> list[dict[str, Any]]:
    """Parse a saved PCC tender announcement HTML table into normalized rows.

    Expected table columns (typical tender list layout):
      [0] 項次, [1] 機關名稱, [2] 標案案號 + 標案名稱 (with <a> link),
      [3] 招標方式, [4] 公告日期, [5] 截止投標, [6] 預算金額
    """
    if len(content) > MAX_HTML_BYTES:
        raise ValueError(f"HTML 過大（{len(content)} 位元組，上限 {MAX_HTML_BYTES}）：請先切分或改用開放資料 JSON")
    html = content.decode("utf-8", errors="replace") if isinstance(content, bytes) else content
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table", id="tpam") or soup.find("table", class_="tb_01") or soup.find("table")
    if table is None:
        return []

    rows: list[dict[str, Any]] = []
    tbody = table.find("tbody") or table
    for tr in tbody.find_all("tr"):
        tds = tr.find_all("td", recursive=False)  # 不往下找：未閉合的 <td> 會巢狀，遞迴搜尋成本呈二次方
        if len(tds) < 6:
            continue
        org_name = _cell_text(tds[1])
        link = _cell_link(tds[2])
        raw_case = _cell_text(tds[2], "\n")
        parts = [p.strip() for p in raw_case.splitlines() if p.strip()]
        if link:
            title = _cell_text(link)
            job_number = parts[0] if parts and parts[0] != title else (tds[2].get("data-job-number") or "")
            url = urljoin(base_url, link["href"])
        else:
            job_number = parts[0] if parts else ""
            title = parts[1] if len(parts) > 1 else raw_case
            url = ""

        tender_type = _cell_text(tds[3])
        publish_date = roc_to_iso_date(_cell_text(tds[4]))
        deadline_date = roc_to_iso_date(_cell_text(tds[5]))
        budget_twd = _parse_amount(_cell_text(tds[6])) if len(tds) > 6 else None
        tender_id = f"{job_number}-{publish_date}" if job_number else f"{org_name}-{title}-{publish_date}"

        rows.append(
            {
                "tender_id": tender_id,
                "org_name": org_name,
                "job_number": job_number,
                "title": title,
                "tender_type": tender_type,
                "budget_twd": budget_twd,
                "publish_date": publish_date,
                "deadline_date": deadline_date,
                "url": url,
            }
        )
    return rows


def fetch_pcc_opendata(client: PoliteClient, url: str) -> list[dict[str, Any]]:
    """Fetch and parse PCC Open Data JSON from a given endpoint."""
    return parse_pcc_opendata_json(client.get(url))


def fetch_pcc_html_pages(
    client: PoliteClient,
    urls: Sequence[str],
    *,
    max_requests: int = 3,
) -> list[dict[str, Any]]:
    """Fetch at most `max_requests` HTML pages (safety cap) and parse tender rows."""
    rows: list[dict[str, Any]] = []
    for url in list(urls)[:max_requests]:
        html = client.get(url)
        rows.extend(parse_pcc_html(html, base_url=url))
    return rows
