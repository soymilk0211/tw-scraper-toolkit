"""Tests for Example 1 (PCC tenders) and Example 2 (MOPS financials) using local fixtures."""
from __future__ import annotations

from pathlib import Path

from scraper_toolkit.examples.mops_financials import (
    parse_ixbrl_facts,
    parse_mops_openapi_json,
    parse_mops_opendata_csv,
)
from scraper_toolkit.examples.pcc_tenders import (
    parse_pcc_html,
    parse_pcc_opendata_json,
    roc_to_iso_date,
)

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def test_roc_to_iso_date():
    assert roc_to_iso_date("115/04/01") == "2026-04-01"
    assert roc_to_iso_date("1150401") == "2026-04-01"
    assert roc_to_iso_date("2026-04-01") == "2026-04-01"
    assert roc_to_iso_date("") == ""


def test_parse_pcc_html_fixture():
    html = (FIXTURES / "pcc_tenders_sample.html").read_bytes()
    rows = parse_pcc_html(html)
    assert len(rows) == 2
    assert rows[0]["job_number"] == "SH-115-001"
    assert rows[0]["org_name"] == "星海市政府資訊局（虛構）"
    assert rows[0]["title"] == "市民服務入口網站雲端維運案"
    assert rows[0]["publish_date"] == "2026-04-01"
    assert rows[0]["deadline_date"] == "2026-04-20"
    assert rows[0]["budget_twd"] == 3_200_000
    assert rows[0]["url"].startswith("https://web.pcc.gov.tw/tps/QueryTender/")


def test_parse_pcc_opendata_json_fixture():
    raw = (FIXTURES / "pcc_opendata_sample.json").read_bytes()
    rows = parse_pcc_opendata_json(raw)
    assert len(rows) == 2
    assert rows[0]["job_number"] == "SH-115-001"
    assert rows[0]["publish_date"] == "2026-04-01"
    assert rows[1]["budget_twd"] == 5_800_000


def test_parse_mops_opendata_csv_fixture():
    raw = (FIXTURES / "mops_income_statement_sample.csv").read_bytes()
    rows = parse_mops_opendata_csv(raw)
    assert len(rows) == 3
    assert rows[0]["company_code"] == "9901"
    assert rows[0]["fiscal_year"] == 2025
    assert rows[0]["quarter"] == "4"
    assert rows[0]["revenue"] == 12_540_000.0
    assert rows[0]["eps"] == 4.85
    assert rows[2]["net_income"] == -95_000.0


def test_parse_mops_openapi_json():
    sample = (
        '[{"出表日期":"1150331","年度":"114","季別":"4","公司代號":"9901",'
        '"公司名稱":"北風光電（虛構）","營業收入":"12540000","本期淨利（淨損）":"1640000",'
        '"基本每股盈餘（元）":"4.85"}]'
    )
    rows = parse_mops_openapi_json(sample)
    assert len(rows) == 1
    assert rows[0]["report_date"] == "2026-03-31"
    assert rows[0]["fiscal_year"] == 2025
    assert rows[0]["eps"] == 4.85


def test_parse_mops_ixbrl_fixture():
    raw = (FIXTURES / "mops_ixbrl_sample.xhtml").read_bytes()
    facts = parse_ixbrl_facts(raw)
    assert len(facts) == 3
    by_concept = {f["concept"]: f for f in facts}
    assert by_concept["tifrs-bsci-ci:OperatingRevenue"]["value"] == 12_540_000_000.0
    assert by_concept["tifrs-bsci-ci:OperatingRevenue"]["company_code"] == "9901"
    assert by_concept["tifrs-bsci-ci:OperatingExpenses"]["value"] == -2_140_000_000.0
    assert by_concept["tifrs-bsci-bs:Assets"]["period_end"] == "2025-12-31"
    assert by_concept["tifrs-bsci-bs:Assets"]["value"] == 28_900_000_000.0
