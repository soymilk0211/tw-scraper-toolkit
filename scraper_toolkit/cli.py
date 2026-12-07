"""Command-line interface (argparse) for scraper-toolkit."""
from __future__ import annotations

import argparse
import csv
import os
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Optional, Sequence

from scraper_toolkit.demo import run_demo
from scraper_toolkit.examples.mops_financials import (
    MOPS_STATEMENT_KEY,
    MOPS_XBRL_KEY,
    parse_ixbrl_facts,
    parse_mops_openapi_json,
    parse_mops_opendata_csv,
)
from scraper_toolkit.examples.pcc_tenders import (
    PCC_DATE_COLUMNS,
    PCC_PRIMARY_KEY,
    fetch_pcc_opendata,
    parse_pcc_html,
    parse_pcc_opendata_json,
)
from scraper_toolkit.exporters import ExportResult, export_csv, export_excel, export_google_sheets
from scraper_toolkit.http_client import Disallowed, FetchError, FileCache, PoliteClient


def _export_rows(
    rows: list[dict[str, Any]],
    *,
    fmt: str,
    output: str,
    key_fields: Optional[Sequence[str]],
    incremental: bool,
    date_columns: Optional[Sequence[str]] = None,
    sheet_name: str = "Data",
) -> ExportResult:
    if fmt == "csv":
        return export_csv(rows, output, key_fields=key_fields, incremental=incremental)
    if fmt == "excel":
        return export_excel(
            rows,
            output,
            sheet_name=sheet_name,
            key_fields=key_fields,
            incremental=incremental,
            date_columns=date_columns,
        )
    if fmt == "sheets":
        return export_google_sheets(
            rows,
            spreadsheet_id=output,
            worksheet_name=sheet_name,
            key_fields=key_fields,
            incremental=incremental,
        )
    raise ValueError(f"Unsupported format: {fmt}")


def _build_client(args: argparse.Namespace) -> PoliteClient:
    if getattr(args, "allow_private", False):
        print("警告：已關閉內網位址防護（--allow-private），請勿用於不受信任的網址。", file=sys.stderr)
    cache = FileCache(args.cache_dir) if getattr(args, "cache_dir", None) else None
    ua = getattr(args, "user_agent", None) or os.environ.get(
        "USER_AGENT", "ScraperToolkit/0.1 (+https://github.com/soymilk0211/scraper-toolkit)"
    )
    return PoliteClient(
        user_agent=ua,
        min_delay=getattr(args, "delay", 1.5),
        jitter=getattr(args, "jitter", 0.5),
        cache=cache,
        allow_private=getattr(args, "allow_private", False),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scraper-toolkit",
        description="Polite web scraping, pagination, deduplication, and export toolkit.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # demo
    p_demo = sub.add_parser("demo", help="Run self-contained offline demo with fictional data.")
    p_demo.add_argument("--out-dir", default=None, help="Directory to save demo CSV/Excel outputs (default: temp dir).")

    # pcc
    p_pcc = sub.add_parser("pcc", help="Parse or fetch PCC tender announcements.")
    src_pcc = p_pcc.add_mutually_exclusive_group(required=True)
    src_pcc.add_argument("--input", help="Local PCC HTML or Open Data JSON file path.")
    src_pcc.add_argument("--url", help="Remote PCC Open Data JSON endpoint URL.")
    p_pcc.add_argument("--input-type", choices=("auto", "json", "html"), default="auto")
    p_pcc.add_argument("--format", choices=("csv", "excel", "sheets"), default="csv")
    p_pcc.add_argument("--output", required=True, help="Output file path (or Google Spreadsheet ID for --format sheets).")
    p_pcc.add_argument("--incremental", action="store_true", help="Append only new rows matched by tender_id.")
    p_pcc.add_argument("--cache-dir", default=None, help="Optional HTTP response cache directory.")
    p_pcc.add_argument("--delay", type=float, default=1.5, help="Minimum delay between HTTP requests (seconds).")
    p_pcc.add_argument("--allow-private", action="store_true", help="允許連線 localhost／內網位址（僅限測試，會關閉 SSRF 防護）。")

    # mops
    p_mops = sub.add_parser("mops", help="Parse MOPS/TWSE Open Data CSV/JSON or iXBRL financial reports.")
    src_mops = p_mops.add_mutually_exclusive_group(required=True)
    src_mops.add_argument("--input", help="Local CSV, JSON, or iXBRL (.xhtml/.xml) file path.")
    src_mops.add_argument("--url", help="Remote TWSE OpenAPI JSON URL.")
    p_mops.add_argument("--input-type", choices=("auto", "csv", "json", "ixbrl"), default="auto")
    p_mops.add_argument("--company-code", default="", help="Optional company code override for iXBRL files.")
    p_mops.add_argument("--format", choices=("csv", "excel", "sheets"), default="csv")
    p_mops.add_argument("--output", required=True, help="Output file path (or Google Spreadsheet ID for --format sheets).")
    p_mops.add_argument("--incremental", action="store_true", help="Append only new rows matched by primary key.")
    p_mops.add_argument("--cache-dir", default=None, help="Optional HTTP response cache directory.")
    p_mops.add_argument("--delay", type=float, default=1.5, help="Minimum delay between HTTP requests (seconds).")
    p_mops.add_argument("--allow-private", action="store_true", help="允許連線 localhost／內網位址（僅限測試，會關閉 SSRF 防護）。")

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """進入點：預期內的錯誤（檔案、格式、網路、缺設定）以友善訊息回報，不顯示 traceback。"""
    args = build_parser().parse_args(argv)
    try:
        return _run(args)
    except (FetchError, Disallowed) as e:
        return _fail(f"抓取失敗：{e}", "請確認網址可連線、未被 robots.txt 禁止；測試本機站台才需 --allow-private。")
    except FileNotFoundError as e:
        return _fail(f"找不到檔案：{e.filename}", "請檢查 --input 路徑（範例檔在 fixtures/）。")
    except (ValueError, OverflowError, RecursionError, UnicodeDecodeError, ET.ParseError, csv.Error, zipfile.BadZipFile) as e:
        return _fail(f"輸入內容無法解析：{e}", "請確認檔案格式與 --input-type 相符。")
    except ImportError as e:
        return _fail(f"缺少套件：{e}", "請執行 pip install -r requirements.txt。")
    except OSError as e:
        return _fail(f"檔案寫入或讀取失敗：{e}", "請確認輸出路徑可寫入，且檔案未被 Excel 開啟占用。")


def _fail(message: str, hint: str) -> int:
    print(f"錯誤：{message}\n提示：{hint}", file=sys.stderr)
    return 2


def _run(args: argparse.Namespace) -> int:

    if args.command == "demo":
        run_demo(out_dir=args.out_dir)
        return 0

    if args.command == "pcc":
        if args.input:
            raw = Path(args.input).read_bytes()
            in_type = args.input_type
            if in_type == "auto":
                in_type = "html" if Path(args.input).suffix.lower() in (".html", ".htm") else "json"
            rows = parse_pcc_html(raw) if in_type == "html" else parse_pcc_opendata_json(raw)
        else:
            with _build_client(args) as client:
                rows = fetch_pcc_opendata(client, args.url)

        res = _export_rows(
            rows,
            fmt=args.format,
            output=args.output,
            key_fields=PCC_PRIMARY_KEY,
            incremental=args.incremental,
            date_columns=PCC_DATE_COLUMNS,
            sheet_name="PCC_Tenders",
        )
        print(f"已匯出政府標案 → {res.target}（共 {res.total_rows} 筆，新增 {res.added_rows}，略過重複 {res.skipped_rows}）")
        return 0

    if args.command == "mops":
        if args.input:
            path = Path(args.input)
            raw = path.read_bytes()
            in_type = args.input_type
            if in_type == "auto":
                ext = path.suffix.lower()
                if ext == ".csv":
                    in_type = "csv"
                elif ext == ".json":
                    in_type = "json"
                else:
                    in_type = "ixbrl"
            if in_type == "csv":
                rows = parse_mops_opendata_csv(raw)
                key_fields = MOPS_STATEMENT_KEY
                date_cols = ("report_date",)
            elif in_type == "json":
                rows = parse_mops_openapi_json(raw)
                key_fields = MOPS_STATEMENT_KEY
                date_cols = ("report_date",)
            else:
                rows = parse_ixbrl_facts(raw, company_code=args.company_code)
                key_fields = MOPS_XBRL_KEY
                date_cols = ("period_start", "period_end")
        else:
            with _build_client(args) as client:
                rows = parse_mops_openapi_json(client.get(args.url))
            key_fields = MOPS_STATEMENT_KEY
            date_cols = ("report_date",)

        res = _export_rows(
            rows,
            fmt=args.format,
            output=args.output,
            key_fields=key_fields,
            incremental=args.incremental,
            date_columns=date_cols,
            sheet_name="MOPS_Financials",
        )
        print(f"已匯出財報資料 → {res.target}（共 {res.total_rows} 筆，新增 {res.added_rows}，略過重複 {res.skipped_rows}）")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
