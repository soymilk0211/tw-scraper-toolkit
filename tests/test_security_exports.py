"""匯出與解析的安全回歸測試：公式注入、惡意輸入格式、HTML 解析成本。"""
from __future__ import annotations

import csv
import io
import time
import zipfile

import pytest
from openpyxl import Workbook, load_workbook

from scraper_toolkit.cli import main
from scraper_toolkit.examples.mops_financials import parse_ixbrl_facts, parse_mops_openapi_json
from scraper_toolkit.examples.pcc_tenders import MAX_HTML_BYTES, parse_pcc_html, parse_pcc_opendata_json
from scraper_toolkit.exporters import export_csv, export_excel, export_google_sheets, to_csv_bytes

PAYLOADS = ['=HYPERLINK("http://127.0.0.1:1/?x="&A1,"click")', "=cmd|' /C calc'!A0", "+1+1", "-2+3",
            "@SUM(1+1)", "\t=1+1", "\r=1+1"]


def _csv_cells(path, column):
    text = path.read_text("utf-8-sig")
    return [r[column] for r in csv.DictReader(io.StringIO(text), skipinitialspace=False)]


# --- 公式注入 ---------------------------------------------------------------

def test_csv_cells_cannot_start_a_formula(tmp_path):
    out = tmp_path / "o.csv"
    export_csv([{"id": str(i), "title": p} for i, p in enumerate(PAYLOADS)], out)
    cells = _csv_cells(out, "title")
    assert len(cells) == len(PAYLOADS)
    assert not [c for c in cells if c[:1] in "=+-@\t\r"]


def test_csv_header_cannot_start_a_formula():
    text = to_csv_bytes([{"=1+1": "x"}]).decode("utf-8-sig")
    assert not text.startswith("=")


def test_csv_keeps_plain_numbers_and_dates_unchanged(tmp_path):
    out = tmp_path / "o.csv"
    export_csv([{"id": "1", "amount": -5, "ratio": "-0.25", "when": "2026-01-02"}], out)
    row = next(csv.DictReader(io.StringIO(out.read_text("utf-8-sig"))))
    assert (row["amount"], row["ratio"], row["when"]) == ("-5", "-0.25", "2026-01-02")


def test_csv_incremental_roundtrip_is_stable_and_dedupes(tmp_path):
    out = tmp_path / "o.csv"
    rows = [{"id": "=1+1", "title": "@SUM(2)"}]
    export_csv(rows, out, key_fields=["id"], incremental=True)
    res = export_csv(rows, out, key_fields=["id"], incremental=True)  # 同一筆再跑一次
    assert (res.total_rows, res.added_rows, res.skipped_rows) == (1, 0, 1)
    cells = _csv_cells(out, "title")
    assert cells == ["'@SUM(2)"]  # 前綴不會疊加


def test_excel_string_cells_are_never_formulas(tmp_path):
    out = tmp_path / "o.xlsx"
    export_excel([{"id": "1", "title": '=HYPERLINK("http://127.0.0.1:1/","x")', "n": "-2+3"}], out)
    ws = load_workbook(out).active
    assert ws["B2"].data_type != "f" and ws["C2"].data_type != "f"
    assert ws["B2"].value.startswith("=")  # 內容保留、只是存成文字


def test_excel_header_cannot_be_a_formula(tmp_path):
    out = tmp_path / "o.xlsx"
    export_excel([{"=1+1": "x"}], out)
    assert load_workbook(out).active["A1"].data_type != "f"


def test_excel_incremental_does_not_reactivate_old_formula_text(tmp_path):
    out = tmp_path / "o.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Data"
    ws.append(["id", "title"])
    ws.append(["1", "=1+1"])
    wb.save(out)
    export_excel([{"id": "2", "title": "ok"}], out, key_fields=["id"], incremental=True)
    assert load_workbook(out).active["B2"].data_type != "f"


def test_google_sheets_append_uses_raw_input_mode():
    calls = []

    class WS:
        def get_all_values(self):
            return []

        def append_row(self, *a, **k):
            calls.append(k)

        def append_rows(self, *a, **k):
            calls.append(k)

    class Book:
        def worksheet(self, name):
            return WS()

    class Client:
        def open_by_key(self, key):
            return Book()

    export_google_sheets([{"a": "=1+1"}], "id", client=Client())
    assert calls and all(k.get("value_input_option") == "RAW" for k in calls)


# --- 惡意／異常輸入 ----------------------------------------------------------

@pytest.mark.parametrize("payload", ['{"records": 5}', "[1,2,3]", '{"records":[null]}', '"str"', '{"records":"x"}'])
def test_pcc_json_with_wrong_shapes_fails_friendly(tmp_path, capsys, payload):
    src = tmp_path / "x.json"
    src.write_text(payload)
    assert main(["pcc", "--input", str(src), "--output", str(tmp_path / "o.csv")]) == 2
    assert "錯誤" in capsys.readouterr().err


def test_pcc_json_with_odd_field_types_does_not_crash():
    rows = parse_pcc_opendata_json('[{"brief": 7, "budget_twd": {"a": 1}, "title": ["x"]}]')
    assert len(rows) == 1 and rows[0]["budget_twd"] is None


@pytest.mark.parametrize("payload", ["[1]", '[null]', '{"a": 1}'])
def test_mops_json_with_wrong_shapes_raises_value_error(payload):
    with pytest.raises(ValueError):
        parse_mops_openapi_json(payload)


def test_pcc_html_parse_cost_stays_linear_for_unclosed_cells():
    html = "<table>" + "<tr><td>1<td>2<td>3<td>4<td>5<td>6<td>7" * 3000 + "</table>"  # 約 120KB
    start = time.monotonic()
    parse_pcc_html(html)
    assert time.monotonic() - start < 2


def test_pcc_html_over_size_limit_is_rejected():
    with pytest.raises(ValueError, match="過大"):
        parse_pcc_html("x" * (MAX_HTML_BYTES + 1))


def test_ixbrl_external_entity_is_not_loaded():
    import xml.etree.ElementTree as ET

    xxe = (b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/hostname">]>'
           b'<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"><ix:nonFraction name="a" '
           b'contextRef="c" unitRef="u">&x;</ix:nonFraction></html>')
    with pytest.raises(ET.ParseError):
        parse_ixbrl_facts(xxe)


def test_ixbrl_entity_expansion_is_rejected():
    import xml.etree.ElementTree as ET

    ents = ['<!ENTITY a0 "aaaaaaaaaa">'] + [f'<!ENTITY a{i} "' + f"&a{i-1};" * 10 + '">' for i in range(1, 8)]
    doc = ('<?xml version="1.0"?><!DOCTYPE r [' + "".join(ents) + ']><r xmlns:ix="http://www.xbrl.org/2013/inlineXBRL">'
           '<ix:nonFraction name="a" contextRef="c" unitRef="u">&a7;</ix:nonFraction></r>').encode()
    with pytest.raises(ET.ParseError):
        parse_ixbrl_facts(doc)


def test_incremental_excel_zip_bomb_does_not_crash_cli(tmp_path):
    out = tmp_path / "o.xlsx"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("big", b"\0" * 30_000_000)
    rc = main(["pcc", "--input", "fixtures/pcc_opendata_sample.json", "--format", "excel",
               "--incremental", "--output", str(out)])
    assert rc == 2
