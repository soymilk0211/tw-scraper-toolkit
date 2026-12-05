"""Self-contained offline demo using 100% fictional data and a local HTTP server.

Run with:
    python -m scraper_toolkit.demo
"""
from __future__ import annotations

import argparse
import json
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Optional

from scraper_toolkit.examples.mops_financials import (
    MOPS_STATEMENT_KEY,
    MOPS_XBRL_KEY,
    parse_ixbrl_facts,
    parse_mops_opendata_csv,
)
from scraper_toolkit.examples.pcc_tenders import (
    PCC_DATE_COLUMNS,
    PCC_PRIMARY_KEY,
    parse_pcc_opendata_json,
)
from scraper_toolkit.exporters import export_csv, export_excel
from scraper_toolkit.http_client import Disallowed, MemoryCache, PoliteClient
from scraper_toolkit.pagination import paginate_next_link

FICTIONAL_PCC_PAGES = {
    "/api/tenders?page=1": {
        "records": [
            {
                "tender_id": "DEMO-115-001",
                "org_name": "星海市政府資訊局（虛構）",
                "job_number": "SH-115-001",
                "title": "市民服務入口網站雲端維運案",
                "tender_type": "公開招標",
                "budget_twd": 3200000,
                "publish_date": "115/04/01",
                "deadline_date": "115/04/20",
                "url": "https://example.invalid/tenders/SH-115-001",
            },
            {
                "tender_id": "DEMO-115-002",
                "org_name": "青林縣立圖書館（虛構）",
                "job_number": "QL-115-014",
                "title": "電子書借閱系統擴充與資安健檢",
                "tender_type": "限制性招標",
                "budget_twd": 1450000,
                "publish_date": "115/04/02",
                "deadline_date": "115/04/22",
                "url": "https://example.invalid/tenders/QL-115-014",
            },
        ],
        "next": "/api/tenders?page=2",
    },
    "/api/tenders?page=2": {
        "records": [
            {
                "tender_id": "DEMO-115-003",
                "org_name": "海灣港務處（虛構）",
                "job_number": "HB-115-088",
                "title": "港區環境感測器資料整合平台",
                "tender_type": "公開招標",
                "budget_twd": 5800000,
                "publish_date": "115/04/03",
                "deadline_date": "115/04/25",
                "url": "https://example.invalid/tenders/HB-115-088",
            },
        ],
        "next": None,
    },
}

FICTIONAL_PCC_INCREMENTAL = [
    {
        "tender_id": "DEMO-115-002",  # Duplicate of existing
        "org_name": "青林縣立圖書館（虛構）",
        "job_number": "QL-115-014",
        "title": "電子書借閱系統擴充與資安健檢",
        "tender_type": "限制性招標",
        "budget_twd": 1450000,
        "publish_date": "2026-04-02",
        "deadline_date": "2026-04-22",
        "url": "https://example.invalid/tenders/QL-115-014",
    },
    {
        "tender_id": "DEMO-115-004",  # New row
        "org_name": "晨光衛生局（虛構）",
        "job_number": "CG-115-009",
        "title": "疫苗冷鏈溫度監控系統升級",
        "tender_type": "公開招標",
        "budget_twd": 2100000,
        "publish_date": "2026-04-05",
        "deadline_date": "2026-04-28",
        "url": "https://example.invalid/tenders/CG-115-009",
    },
]

FICTIONAL_MOPS_CSV = """\
出表日期,年度,季別,公司代號,公司名稱,營業收入,營業毛利,營業利益,稅前淨利,本期淨利,基本每股盈餘(元)
115/03/31,114,4,9901,北風光電（虛構）,12540000,4120000,1980000,2050000,1640000,4.85
115/03/31,114,4,9902,南島精密（虛構）,8760000,2610000,1150000,1190000,952000,2.90
"""

FICTIONAL_IXBRL = """\
<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"
      xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"
      xmlns:xbrli="http://www.xbrl.org/2003/instance">
  <head><title>Fictional iXBRL Report</title></head>
  <body>
    <ix:header>
      <ix:resources>
        <xbrli:context id="C_2025Q4">
          <xbrli:entity><xbrli:identifier scheme="http://www.twse.com.tw">9901</xbrli:identifier></xbrli:entity>
          <xbrli:period>
            <xbrli:startDate>2025-01-01</xbrli:startDate>
            <xbrli:endDate>2025-12-31</xbrli:endDate>
          </xbrli:period>
        </xbrli:context>
      </ix:resources>
    </ix:header>
    <table>
      <tr><td>營業收入</td><td><ix:nonFraction name="tifrs-bsci-ci:OperatingRevenue" contextRef="C_2025Q4" unitRef="TWD" scale="3">12,540,000</ix:nonFraction></td></tr>
      <tr><td>本期淨利</td><td><ix:nonFraction name="tifrs-bsci-ci:ProfitLoss" contextRef="C_2025Q4" unitRef="TWD" scale="3">1,640,000</ix:nonFraction></td></tr>
    </table>
  </body>
</html>
"""


def _start_demo_server() -> tuple[HTTPServer, str, dict[str, int]]:
    state = {"flaky_hits": 0, "api_hits": 0}

    class DemoHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            if self.path == "/robots.txt":
                body = b"User-agent: *\nDisallow: /private/\n"
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path == "/flaky":
                state["flaky_hits"] += 1
                if state["flaky_hits"] == 1:
                    self.send_response(503)
                    self.end_headers()
                    self.wfile.write(b"Service Unavailable")
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"recovered-after-retry")
                return

            if self.path in FICTIONAL_PCC_PAGES:
                state["api_hits"] += 1
                payload = json.dumps(FICTIONAL_PCC_PAGES[self.path], ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(payload)
                return

            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"Not Found")

    server = HTTPServer(("127.0.0.1", 0), DemoHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}", state


def run_demo(out_dir: Optional[str] = None) -> str:
    """Execute the offline demo and print + return a formatted summary."""
    lines: list[str] = []
    lines.append("=== scraper-toolkit Offline Demo (100% Fictional Data) ===")

    server, base_url, state = _start_demo_server()
    try:
        cache = MemoryCache(ttl_seconds=300)
        client = PoliteClient(
            user_agent="ScraperToolkitDemo/0.1",
            min_delay=0.0,
            jitter=0.0,
            backoff_base=0.01,
            allow_private=True,
            cache=cache,
        )

        # 1. Robots.txt enforcement
        try:
            client.get(f"{base_url}/private/secret")
            lines.append("[1] robots.txt check: UNEXPECTED ALLOW")
        except Disallowed:
            lines.append("[1] robots.txt check: blocked /private/secret as expected (Disallowed)")

        # 2. Retry with exponential backoff
        flaky_body = client.get_text(f"{base_url}/flaky")
        lines.append(f"[2] retry on HTTP 503: succeeded on attempt {state['flaky_hits']} -> {flaky_body!r}")

        # 3. Paginated fetch + cache
        def fetch_page(url: str) -> tuple[list[dict], Optional[str]]:
            raw = client.get(url)
            payload = json.loads(raw.decode("utf-8"))
            return parse_pcc_opendata_json(raw), payload.get("next")

        tenders = list(paginate_next_link(f"{base_url}/api/tenders?page=1", fetch_page))
        hits_after_first = state["api_hits"]
        # Re-fetch page 1 to demonstrate cache hit
        client.get(f"{base_url}/api/tenders?page=1")
        cache_hit = state["api_hits"] == hits_after_first
        lines.append(f"[3] next-link pagination: collected {len(tenders)} fictional tenders across 2 pages (cache_hit={cache_hit})")
        for t in tenders:
            lines.append(f"    - {t['tender_id']} | {t['org_name']} | {t['title']} | 公告日={t['publish_date']} | 預算={t['budget_twd']:,}")

        # 4. Incremental CSV + Excel export
        tmp_ctx = tempfile.TemporaryDirectory() if out_dir is None else None
        target_dir = Path(out_dir) if out_dir is not None else Path(tmp_ctx.name)  # type: ignore[union-attr]
        try:
            csv_path = target_dir / "pcc_tenders.csv"
            xlsx_path = target_dir / "pcc_tenders.xlsx"

            r1 = export_csv(tenders, csv_path, key_fields=PCC_PRIMARY_KEY, incremental=True)
            r2 = export_csv(FICTIONAL_PCC_INCREMENTAL, csv_path, key_fields=PCC_PRIMARY_KEY, incremental=True)
            lines.append(
                f"[4] CSV incremental export: run1 added={r1.added_rows}, "
                f"run2 added={r2.added_rows}, skipped_duplicates={r2.skipped_rows}, total={r2.total_rows}"
            )

            x1 = export_excel(
                tenders,
                xlsx_path,
                sheet_name="Tenders",
                key_fields=PCC_PRIMARY_KEY,
                incremental=True,
                date_columns=PCC_DATE_COLUMNS,
            )
            x2 = export_excel(
                FICTIONAL_PCC_INCREMENTAL,
                xlsx_path,
                sheet_name="Tenders",
                key_fields=PCC_PRIMARY_KEY,
                incremental=True,
                date_columns=PCC_DATE_COLUMNS,
            )
            lines.append(
                f"[5] Excel (.xlsx) export: total={x2.total_rows} rows "
                f"(run1={x1.added_rows}, run2=+{x2.added_rows}, skipped={x2.skipped_rows}; "
                "frozen header A2, auto column width, yyyy-mm-dd dates)"
            )

            # 5. MOPS Open Data CSV + iXBRL parsing
            mops_rows = parse_mops_opendata_csv(FICTIONAL_MOPS_CSV)
            mops_csv = target_dir / "mops_income.csv"
            m_res = export_csv(mops_rows, mops_csv, key_fields=MOPS_STATEMENT_KEY, incremental=True)
            lines.append(f"[6] MOPS Open Data CSV parser: parsed {m_res.total_rows} fictional companies")
            for m in mops_rows:
                lines.append(
                    f"    - {m['company_code']} {m['company_name']} ({m['fiscal_year']} Q{m['quarter']}): "
                    f"營收={m['revenue']:,.0f}, 淨利={m['net_income']:,.0f}, EPS={m['eps']}"
                )

            xbrl_rows = parse_ixbrl_facts(FICTIONAL_IXBRL)
            xbrl_xlsx = target_dir / "mops_xbrl.xlsx"
            xb_res = export_excel(
                xbrl_rows,
                xbrl_xlsx,
                sheet_name="iXBRL_Facts",
                key_fields=MOPS_XBRL_KEY,
                date_columns=("period_start", "period_end"),
            )
            lines.append(f"[7] MOPS iXBRL XML parser: extracted {xb_res.total_rows} scaled facts")
            for f in xbrl_rows:
                lines.append(
                    f"    - {f['company_code']} | {f['concept']} | period_end={f['period_end']} | value={f['value']:,.0f} {f['unit']}"
                )
        finally:
            if tmp_ctx is not None:
                tmp_ctx.cleanup()
    finally:
        server.shutdown()
        server.server_close()

    lines.append("=== Demo complete (0 external network requests made) ===")
    output = "\n".join(lines)
    print(output)
    return output


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Run scraper-toolkit offline demo.")
    p.add_argument("--out-dir", default=None, help="Optional directory to keep generated CSV/Excel files.")
    ns = p.parse_args()
    run_demo(out_dir=ns.out_dir)
