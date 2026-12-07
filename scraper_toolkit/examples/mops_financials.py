"""Example 2: Taiwan MOPS (mops.twse.com.tw) & TWSE OpenAPI financial statements.

Preferred sources:
  1. TWSE OpenAPI JSON (`https://openapi.twse.com.tw/v1/opendata/t187ap06_L_ci`, etc.)
     or official Open Data CSV downloads.
  2. Official Inline XBRL (iXBRL) financial report files published on MOPS
     (parsed with Python's standard library `xml.etree.ElementTree`).
"""
from __future__ import annotations

import csv
import io
import json
import math
import xml.etree.ElementTree as ET
from typing import Any

from scraper_toolkit.examples.pcc_tenders import roc_to_iso_date

MOPS_STATEMENT_KEY = ("company_code", "fiscal_year", "quarter")
MOPS_XBRL_KEY = ("company_code", "concept", "context_ref")
MAX_SCALE = 30  # iXBRL scale 合理範圍遠小於此；過大會讓 10**scale 吃光 CPU／記憶體


def _to_float(raw: Any) -> float | None:
    if raw is None:
        return None
    text = str(raw).strip().replace(",", "")
    if not text or text in ("--", "-", "N/A", "不適用"):
        return None
    try:
        val = float(text)
    except ValueError:
        return None
    return val if math.isfinite(val) else None  # inf／nan 視為壞值


def _to_int(raw: Any) -> int | None:
    val = _to_float(raw)
    return int(val) if val is not None else None


def _normalize_income_record(rec: dict[str, Any]) -> dict[str, Any]:
    raw_year = rec.get("年度") or rec.get("fiscal_year") or ""
    year_int = _to_int(raw_year)
    if year_int is not None and year_int < 1911:
        year_int += 1911  # Convert ROC year (e.g. 114) to Gregorian (2025)

    return {
        "report_date": roc_to_iso_date(rec.get("出表日期") or rec.get("report_date") or ""),
        "fiscal_year": year_int if year_int is not None else str(raw_year).strip(),
        "quarter": str(rec.get("季別") or rec.get("quarter") or "").strip(),
        "company_code": str(rec.get("公司代號") or rec.get("company_code") or "").strip(),
        "company_name": str(rec.get("公司名稱") or rec.get("company_name") or "").strip(),
        "revenue": _to_float(rec.get("營業收入") or rec.get("revenue")),
        "gross_profit": _to_float(rec.get("營業毛利（毛損）淨額") or rec.get("營業毛利") or rec.get("gross_profit")),
        "operating_income": _to_float(rec.get("營業利益（損失）") or rec.get("營業利益") or rec.get("operating_income")),
        "pre_tax_income": _to_float(rec.get("稅前淨利（淨損）") or rec.get("稅前淨利") or rec.get("pre_tax_income")),
        "net_income": _to_float(rec.get("本期淨利（淨損）") or rec.get("本期淨利") or rec.get("net_income")),
        "eps": _to_float(rec.get("基本每股盈餘（元）") or rec.get("基本每股盈餘(元)") or rec.get("eps")),
    }


def parse_mops_opendata_csv(content: bytes | str) -> list[dict[str, Any]]:
    """Parse TWSE/MOPS Open Data comprehensive income statement CSV."""
    text = content.decode("utf-8-sig", errors="replace") if isinstance(content, bytes) else content.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(text))
    return [_normalize_income_record(row) for row in reader if any(v and str(v).strip() for v in row.values())]


def parse_mops_openapi_json(content: bytes | str) -> list[dict[str, Any]]:
    """Parse TWSE OpenAPI JSON array (e.g. /v1/opendata/t187ap06_L_ci)."""
    text = content.decode("utf-8", errors="replace") if isinstance(content, bytes) else content
    payload = json.loads(text)
    if not isinstance(payload, list) or not all(isinstance(r, dict) for r in payload):
        raise ValueError("JSON 格式不符：預期為財報紀錄（物件）組成的陣列")
    return [_normalize_income_record(rec) for rec in payload]


def _local_name(tag: str) -> str:
    return tag.split("}", 1)[1] if "}" in tag else tag


def parse_ixbrl_facts(content: bytes | str, *, company_code: str = "") -> list[dict[str, Any]]:
    """Parse numeric facts (`ix:nonFraction`) from an Inline XBRL (iXBRL) document.

    Extracts period dates from `<xbrli:context>` and applies `scale` (10^scale)
    and `sign` (`-`) attributes so values are ready for analysis/export.
    """
    xml_bytes = content.encode("utf-8") if isinstance(content, str) else content
    root = ET.fromstring(xml_bytes)

    contexts: dict[str, dict[str, str]] = {}
    for elem in root.iter():
        if _local_name(elem.tag) != "context":
            continue
        ctx_id = elem.attrib.get("id", "")
        if not ctx_id:
            continue
        info = {"entity": "", "start_date": "", "end_date": "", "instant": ""}
        for child in elem.iter():
            name = _local_name(child.tag)
            text = (child.text or "").strip()
            if name == "identifier" and text:
                info["entity"] = text
            elif name == "startDate" and text:
                info["start_date"] = text
            elif name == "endDate" and text:
                info["end_date"] = text
            elif name == "instant" and text:
                info["instant"] = text
        contexts[ctx_id] = info

    facts: list[dict[str, Any]] = []
    for elem in root.iter():
        if _local_name(elem.tag) != "nonFraction":
            continue
        concept = elem.attrib.get("name", "").strip()
        context_ref = elem.attrib.get("contextRef", "").strip()
        unit_ref = elem.attrib.get("unitRef", "").strip()
        try:
            scale = int(elem.attrib.get("scale", "0").strip() or 0)
            if abs(scale) > MAX_SCALE:
                scale = None
        except ValueError:
            scale = None  # 壞或離譜的 scale：該筆數值留空，不讓整份解析失敗
        sign = elem.attrib.get("sign", "").strip()

        raw_text = "".join(elem.itertext()).strip()
        numeric = _to_float(raw_text)
        if numeric is not None and scale is None:
            numeric = None
        elif numeric is not None:
            numeric = numeric * (10.0 ** scale)
            if not math.isfinite(numeric):
                numeric = None
            elif sign == "-":
                numeric = -abs(numeric)

        ctx = contexts.get(context_ref, {})
        resolved_company = company_code or ctx.get("entity", "")
        period_end = ctx.get("end_date") or ctx.get("instant") or ""

        facts.append(
            {
                "company_code": resolved_company,
                "concept": concept,
                "context_ref": context_ref,
                "period_start": ctx.get("start_date", ""),
                "period_end": period_end,
                "unit": unit_ref,
                "scale": scale,
                "value": numeric,
            }
        )
    return facts
