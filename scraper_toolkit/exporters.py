"""Data exporters: CSV, Excel (openpyxl), and Google Sheets (gspread)
with optional primary-key deduplication and incremental append.

Google Sheets export logic is adapted from cloud-scheduled-crawler.
"""
from __future__ import annotations

import csv
import io
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

from scraper_toolkit.dedup import deduplicate_rows, filter_new_rows, make_key

ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FORMULA_START = "=+-@\t\r"
_PLAIN_NUMBER_RE = re.compile(r"^[+-]?\d+(\.\d+)?$")


@dataclass
class ExportResult:
    target: str
    total_rows: int
    added_rows: int
    skipped_rows: int


def _collect_fields(rows: Sequence[dict[str, Any]], existing_fields: Optional[Sequence[str]] = None) -> list[str]:
    seen: dict[str, None] = {}
    if existing_fields:
        for f in existing_fields:
            if f:
                seen[f] = None
    for r in rows:
        for k in r.keys():
            seen[k] = None
    return list(seen.keys())


def _display_width(value: Any) -> int:
    """Estimate terminal/Excel column width, counting CJK wide chars as 2."""
    if value is None:
        return 0
    if isinstance(value, datetime):
        text = value.strftime("%Y-%m-%d %H:%M:%S")
    elif isinstance(value, date):
        text = value.strftime("%Y-%m-%d")
    else:
        text = str(value)
    width = 0
    for ch in text:
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def _coerce_date(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value
    if isinstance(value, str) and ISO_DATE_RE.match(value.strip()):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            return value
    return value


def _serialize_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _csv_safe(text: str) -> str:
    """CSV 公式注入防護：以 = + - @ Tab CR 開頭的文字前綴 '，Excel 開啟時視為純文字（純數字如 -5 不動）。"""
    if text[:1] in _FORMULA_START and text and not _PLAIN_NUMBER_RE.match(text):
        return "'" + text
    return text


def _csv_unsafe(text: Any) -> Any:
    """增量讀回舊 CSV 時還原 _csv_safe 加上的前綴，避免去重比對失準、前綴疊加。"""
    if isinstance(text, str) and text[:1] == "'" and text[1:2] and text[1:2] in _FORMULA_START:
        return text[1:]
    return text


def to_csv_bytes(rows: Sequence[dict[str, Any]], fieldnames: Optional[Sequence[str]] = None) -> bytes:
    """Serialize rows to UTF-8 with BOM CSV bytes (opens cleanly in Excel)."""
    fields = list(fieldnames) if fieldnames else _collect_fields(rows)
    buf = io.StringIO()
    if fields:
        writer = csv.writer(buf)
        writer.writerow([_csv_safe(f) for f in fields])
        for r in rows:
            writer.writerow([_csv_safe(_serialize_cell(r.get(f, ""))) for f in fields])
    return buf.getvalue().encode("utf-8-sig")


def export_csv(
    rows: Iterable[dict[str, Any]],
    path: str | Path,
    *,
    key_fields: Optional[Sequence[str]] = None,
    incremental: bool = False,
) -> ExportResult:
    """Write rows to a CSV file (UTF-8 BOM), optionally deduplicating/incrementally appending."""
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    incoming = list(rows)

    existing: list[dict[str, Any]] = []
    existing_fields: list[str] = []
    if incremental and out_path.exists():
        csv.field_size_limit(1 << 30)  # 讀回自己寫的檔：預設 131072 字元上限會讓含長欄位的舊檔永遠讀不回來
        with out_path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            existing_fields = [_csv_unsafe(f) for f in (reader.fieldnames or [])]
            existing = [{_csv_unsafe(k): _csv_unsafe(v) for k, v in row.items()} for row in reader]

    if key_fields:
        if incremental:
            added = filter_new_rows(existing, incoming, key_fields)
            final_rows = existing + added
            skipped = len(incoming) - len(added)
        else:
            final_rows = deduplicate_rows(incoming, key_fields)
            added = final_rows
            skipped = len(incoming) - len(final_rows)
    else:
        if incremental:
            final_rows = existing + incoming
            added = incoming
            skipped = 0
        else:
            final_rows = incoming
            added = incoming
            skipped = 0

    fields = _collect_fields(final_rows, existing_fields=existing_fields)
    out_path.write_bytes(to_csv_bytes(final_rows, fieldnames=fields))
    return ExportResult(
        target=str(out_path),
        total_rows=len(final_rows),
        added_rows=len(added),
        skipped_rows=skipped,
    )


def export_excel(
    rows: Iterable[dict[str, Any]],
    path: str | Path,
    *,
    sheet_name: str = "Data",
    key_fields: Optional[Sequence[str]] = None,
    incremental: bool = False,
    date_columns: Optional[Sequence[str]] = None,
    date_format: str = "yyyy-mm-dd",
    min_col_width: int = 10,
    max_col_width: int = 50,
) -> ExportResult:
    """Write rows to an Excel (.xlsx) file using openpyxl.

    Features:
      - Auto-adjusted column widths (CJK-aware)
      - Frozen header row (`A2`)
      - Bold header styling
      - Date formatting for `date`/`datetime` values and ISO date strings in `date_columns`
      - Optional primary-key deduplication & incremental append
    """
    from openpyxl import Workbook, load_workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    incoming = list(rows)
    date_col_set = set(date_columns or ())

    existing: list[dict[str, Any]] = []
    existing_fields: list[str] = []

    if incremental and out_path.exists():
        wb_old = load_workbook(out_path)
        if sheet_name in wb_old.sheetnames:
            ws_old = wb_old[sheet_name]
            iter_rows = list(ws_old.iter_rows(values_only=True))
            if iter_rows:
                existing_fields = [str(c) for c in iter_rows[0] if c is not None]
                for vals in iter_rows[1:]:
                    if all(v is None for v in vals):
                        continue
                    row_dict = {
                        existing_fields[i]: (vals[i] if i < len(vals) else None)
                        for i in range(len(existing_fields))
                    }
                    existing.append(row_dict)
        wb_old.close()

    if key_fields:
        if incremental:
            added = filter_new_rows(existing, incoming, key_fields)
            final_rows = existing + added
            skipped = len(incoming) - len(added)
        else:
            final_rows = deduplicate_rows(incoming, key_fields)
            added = final_rows
            skipped = len(incoming) - len(final_rows)
    else:
        if incremental:
            final_rows = existing + incoming
            added = incoming
            skipped = 0
        else:
            final_rows = incoming
            added = incoming
            skipped = 0

    fields = _collect_fields(final_rows, existing_fields=existing_fields)

    wb = Workbook()
    ws = wb.active
    ws.title = sheet_name

    header_font = Font(bold=True)
    header_fill = PatternFill(start_color="E8EEF5", end_color="E8EEF5", fill_type="solid")

    if fields:
        ws.append([ILLEGAL_CHARACTERS_RE.sub("", f) for f in fields])
        for col_idx in range(1, len(fields) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.data_type = "s"
            cell.font = header_font
            cell.fill = header_fill

        col_widths = [max(min_col_width, _display_width(h) + 3) for h in fields]

        for row_idx, r in enumerate(final_rows, start=2):
            for col_idx, field in enumerate(fields, start=1):
                val = r.get(field)
                if isinstance(val, str):
                    val = ILLEGAL_CHARACTERS_RE.sub("", val)  # XML 不允許的控制字元會讓 openpyxl 整批失敗
                if field in date_col_set:
                    val = _coerce_date(val)
                cell = ws.cell(row=row_idx, column=col_idx, value=val)
                if isinstance(val, str):
                    cell.data_type = "s"  # 以 = 開頭的字串存成文字，不讓 openpyxl 當公式
                if isinstance(val, (date, datetime)):
                    cell.number_format = date_format
                w = _display_width(val) + 3
                if w > col_widths[col_idx - 1]:
                    col_widths[col_idx - 1] = w

        for col_idx, width in enumerate(col_widths, start=1):
            ws.column_dimensions[get_column_letter(col_idx)].width = min(width, max_col_width)

        ws.freeze_panes = "A2"
        ws.auto_filter.ref = f"A1:{get_column_letter(len(fields))}{max(1, len(final_rows) + 1)}"

    wb.save(out_path)
    return ExportResult(
        target=str(out_path),
        total_rows=len(final_rows),
        added_rows=len(added),
        skipped_rows=skipped,
    )


def export_google_sheets(
    rows: Iterable[dict[str, Any]],
    spreadsheet_id: str,
    *,
    worksheet_name: str = "Data",
    key_fields: Optional[Sequence[str]] = None,
    incremental: bool = True,
    client: Any = None,
) -> ExportResult:
    """Write or incrementally append rows to Google Sheets using gspread.

    Uses `value_input_option="RAW"` so scraped values starting with `=` cannot
    execute as spreadsheet formulas.

    Pass a mocked `client` in tests to avoid any network or credential usage.
    """
    incoming = list(rows)
    if client is None:
        import google.auth
        import gspread

        try:
            creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/spreadsheets"])
        except google.auth.exceptions.DefaultCredentialsError as exc:
            raise ValueError(
                "找不到 Google 憑證：請設定環境變數 GOOGLE_APPLICATION_CREDENTIALS 指向服務帳戶 JSON，"
                "並把試算表共用給該服務帳戶的 email。"
            ) from exc
        client = gspread.authorize(creds)

    book = client.open_by_key(spreadsheet_id)
    try:
        ws = book.worksheet(worksheet_name)
    except Exception as exc:
        # Handle gspread.WorksheetNotFound without hard-importing gspread when mocked
        if exc.__class__.__name__ != "WorksheetNotFound":
            raise
        ws = book.add_worksheet(
            title=worksheet_name,
            rows=1000,
            cols=max(10, len(_collect_fields(incoming))),
        )

    existing_values: list[list[Any]] = ws.get_all_values()
    if existing_values:
        header = [str(h) for h in existing_values[0]]
        existing_rows = [
            {header[i]: (r[i] if i < len(r) else "") for i in range(len(header))}
            for r in existing_values[1:]
            if any(str(c).strip() for c in r)
        ]
    else:
        header = []
        existing_rows = []

    if key_fields:
        if incremental:
            to_append = filter_new_rows(existing_rows, incoming, key_fields)
            skipped = len(incoming) - len(to_append)
        else:
            to_append = deduplicate_rows(incoming, key_fields)
            skipped = len(incoming) - len(to_append)
    else:
        to_append = incoming
        skipped = 0

    if not header and to_append:
        header = _collect_fields(to_append)
        ws.append_row(header, value_input_option="RAW")

    if to_append and header:
        payload = [[_serialize_cell(r.get(h, "")) for h in header] for r in to_append]
        ws.append_rows(payload, value_input_option="RAW")

    total = len(existing_rows) + len(to_append) if incremental else len(to_append)
    return ExportResult(
        target=f"sheet:{spreadsheet_id}/{worksheet_name}",
        total_rows=total,
        added_rows=len(to_append),
        skipped_rows=skipped,
    )
