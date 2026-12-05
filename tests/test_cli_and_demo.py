"""Tests for argparse CLI and offline demo."""
from __future__ import annotations

from pathlib import Path

from scraper_toolkit.cli import main
from scraper_toolkit.demo import run_demo

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def test_cli_pcc_html_to_excel(tmp_path):
    out = tmp_path / "pcc.xlsx"
    rc = main(["pcc", "--input", str(FIXTURES / "pcc_tenders_sample.html"), "--format", "excel", "--output", str(out)])
    assert rc == 0
    assert out.exists()


def test_cli_mops_ixbrl_to_csv(tmp_path):
    out = tmp_path / "xbrl.csv"
    rc = main(["mops", "--input", str(FIXTURES / "mops_ixbrl_sample.xhtml"), "--format", "csv", "--output", str(out)])
    assert rc == 0
    assert out.exists()
    content = out.read_text(encoding="utf-8-sig")
    assert "tifrs-bsci-ci:OperatingRevenue" in content


def test_cli_mops_csv_to_excel(tmp_path):
    out = tmp_path / "mops.xlsx"
    rc = main([
        "mops",
        "--input",
        str(FIXTURES / "mops_income_statement_sample.csv"),
        "--format",
        "excel",
        "--output",
        str(out),
        "--incremental",
    ])
    assert rc == 0
    assert out.exists()


def test_offline_demo_runs_and_prints_summary(tmp_path):
    output = run_demo(out_dir=str(tmp_path))
    assert "blocked /private/secret as expected" in output
    assert "succeeded on attempt 2" in output
    assert "cache_hit=True" in output
    assert "Demo complete" in output
    assert (tmp_path / "pcc_tenders.csv").exists()
    assert (tmp_path / "pcc_tenders.xlsx").exists()
    assert (tmp_path / "mops_income.csv").exists()
    assert (tmp_path / "mops_xbrl.xlsx").exists()
