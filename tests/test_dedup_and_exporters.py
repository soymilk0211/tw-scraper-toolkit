"""Tests for deduplication, incremental updates, CSV, Excel (openpyxl), and Google Sheets (mocked)."""
from __future__ import annotations

import csv
from datetime import date, datetime

from openpyxl import load_workbook

from scraper_toolkit.dedup import deduplicate_rows, filter_new_rows, merge_incremental
from scraper_toolkit.exporters import export_csv, export_excel, export_google_sheets


def test_dedup_and_incremental_helpers():
    batch = [
        {"id": "1", "val": "a"},
        {"id": "2", "val": "c"},
        {"id": "1", "val": "b"},
    ]
    assert deduplicate_rows(batch, ["id"], keep="first") == [{"id": "1", "val": "a"}, {"id": "2", "val": "c"}]
    assert deduplicate_rows(batch, ["id"], keep="last") == [{"id": "2", "val": "c"}, {"id": "1", "val": "b"}]

    existing = [{"id": "1", "val": "a"}]
    incoming = [{"id": "1", "val": "dup"}, {"id": "2", "val": "new"}, {"id": "2", "val": "dup2"}]
    assert filter_new_rows(existing, incoming, ["id"]) == [{"id": "2", "val": "new"}]

    merged, added = merge_incremental(existing, incoming, ["id"])
    assert len(merged) == 2
    assert added == [{"id": "2", "val": "new"}]


def test_export_csv_utf8_bom_and_incremental(tmp_path):
    csv_path = tmp_path / "tenders.csv"
    r1 = export_csv(
        [{"id": "T1", "title": "雲端系統維運"}, {"id": "T1", "title": "重複"}, {"id": "T2", "title": "資安健檢"}],
        csv_path,
        key_fields=["id"],
        incremental=True,
    )
    assert r1.added_rows == 2
    assert r1.skipped_rows == 1
    assert csv_path.read_bytes().startswith(b"\xef\xbb\xbf")  # UTF-8 BOM

    r2 = export_csv(
        [{"id": "T2", "title": "資安健檢"}, {"id": "T3", "title": "新標案"}],
        csv_path,
        key_fields=["id"],
        incremental=True,
    )
    assert r2.added_rows == 1
    assert r2.skipped_rows == 1
    assert r2.total_rows == 3

    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert [r["id"] for r in rows] == ["T1", "T2", "T3"]


def test_export_excel_formatting_and_incremental(tmp_path):
    xlsx_path = tmp_path / "report.xlsx"
    batch1 = [
        {"id": "A1", "name": "星海市政府資訊局超長標題測試案", "publish_date": "2026-04-01", "amount": 3200000},
        {"id": "A2", "name": "青林圖書館案", "publish_date": date(2026, 4, 2), "amount": 1450000},
    ]
    r1 = export_excel(
        batch1,
        xlsx_path,
        sheet_name="Tenders",
        key_fields=["id"],
        incremental=True,
        date_columns=["publish_date"],
    )
    assert r1.total_rows == 2

    batch2 = [
        {"id": "A2", "name": "青林圖書館案", "publish_date": "2026-04-02", "amount": 1450000},
        {"id": "A3", "name": "海灣港務處案", "publish_date": "2026-04-03", "amount": 5800000},
    ]
    r2 = export_excel(
        batch2,
        xlsx_path,
        sheet_name="Tenders",
        key_fields=["id"],
        incremental=True,
        date_columns=["publish_date"],
    )
    assert r2.added_rows == 1
    assert r2.skipped_rows == 1
    assert r2.total_rows == 3

    wb = load_workbook(xlsx_path)
    ws = wb["Tenders"]
    # Frozen header row
    assert ws.freeze_panes == "A2"
    # Bold header
    assert ws["A1"].font.bold is True
    # Auto column width adjusted for wide CJK text in column B
    assert ws.column_dimensions["B"].width > 20
    # Date cells stored as date/datetime with yyyy-mm-dd number format
    assert isinstance(ws["C2"].value, (date, datetime))
    assert ws["C2"].number_format == "yyyy-mm-dd"
    assert isinstance(ws["C4"].value, (date, datetime))
    assert ws["C4"].number_format == "yyyy-mm-dd"
    # 1 header + 3 data rows
    assert ws.max_row == 4
    wb.close()


class WorksheetNotFound(Exception):
    pass


class FakeWorksheet:
    def __init__(self, title: str):
        self.title = title
        self.rows: list[list[str]] = []
        self.input_options: list[str] = []

    def get_all_values(self) -> list[list[str]]:
        return [list(r) for r in self.rows]

    def append_row(self, values: list[str], value_input_option: str = "RAW") -> None:
        self.rows.append(list(values))
        self.input_options.append(value_input_option)

    def append_rows(self, values: list[list[str]], value_input_option: str = "RAW") -> None:
        for row in values:
            self.rows.append(list(row))
        self.input_options.append(value_input_option)


class FakeSpreadsheet:
    def __init__(self):
        self.sheets: dict[str, FakeWorksheet] = {}

    def worksheet(self, name: str) -> FakeWorksheet:
        if name not in self.sheets:
            raise WorksheetNotFound(name)
        return self.sheets[name]

    def add_worksheet(self, title: str, rows: int = 1000, cols: int = 10) -> FakeWorksheet:
        ws = FakeWorksheet(title)
        self.sheets[title] = ws
        return ws


class FakeGspreadClient:
    def __init__(self):
        self.books: dict[str, FakeSpreadsheet] = {}

    def open_by_key(self, key: str) -> FakeSpreadsheet:
        return self.books.setdefault(key, FakeSpreadsheet())


def test_export_google_sheets_mocked_incremental_and_raw():
    fake_client = FakeGspreadClient()
    res1 = export_google_sheets(
        [
            {"id": "S1", "title": "=HYPERLINK(\"bad\")"},
            {"id": "S2", "title": "正常標題"},
        ],
        spreadsheet_id="FAKE_SHEET_ID",
        worksheet_name="Tenders",
        key_fields=["id"],
        incremental=True,
        client=fake_client,
    )
    assert res1.added_rows == 2
    assert res1.total_rows == 2

    res2 = export_google_sheets(
        [
            {"id": "S2", "title": "正常標題"},
            {"id": "S3", "title": "新增資料"},
        ],
        spreadsheet_id="FAKE_SHEET_ID",
        worksheet_name="Tenders",
        key_fields=["id"],
        incremental=True,
        client=fake_client,
    )
    assert res2.added_rows == 1
    assert res2.skipped_rows == 1
    assert res2.total_rows == 3

    ws = fake_client.books["FAKE_SHEET_ID"].sheets["Tenders"]
    assert ws.rows[0] == ["id", "title"]
    assert [r[0] for r in ws.rows[1:]] == ["S1", "S2", "S3"]
    assert all(opt == "RAW" for opt in ws.input_options)
