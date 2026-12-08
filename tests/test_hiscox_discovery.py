"""Actual dated statements and issuer-only audit scope, with no live model calls."""

import gzip
import hashlib
import json
from pathlib import Path

import pytest

from agent_ui import filing_reader
from agent_ui.document_context import bind_document
from agent_ui.table_interpretation import build_tables, validate_plan


def source():
    with gzip.open(
        Path(__file__).parent / "fixtures/hiscox_dated_statements.json.gz", "rt", encoding="utf-8"
    ) as stream:
        return json.load(stream)


@pytest.mark.parametrize(
    "page,metric,label,value",
    [
        (22, "profit_before_tax", "Profit before tax", "31447"),
        (23, "cash", "Cash and cash equivalents", "24039"),
        (23, "total_equity", "Total equity", "162558"),
        (25, "operating_cash_flow", "Net cash flows (used in)/from operating activities", "58376"),
    ],
)
def test_real_dated_tables_retain_company_scope_and_source_values(page, metric, label, value):
    doc = bind_document(source(), "HISCOX INSURANCE COMPANY LIMITED", "00070234", "2025-12-31")
    assert doc["identity"]["verified"]
    tables = build_tables(doc, ["2025-12-31", "2024-12-31"])
    table = next(t for t in tables if t["page"] == page)
    row = next(r for r in table["rows"] if r["label"] == label)
    col = next(c for c in table["columns"] if c["periods"] == ["2025-12-31"])
    plan = {
        "columns": [
            {
                "column_id": col["id"],
                "period": "2025-12-31",
                "scope_id": "audit-p15",
                "unit_id": col["units"][0]["id"],
                "basis_ids": col["total_ids"],
            }
        ],
        "rows": [{"row_id": row["id"], "metric": metric}],
    }
    facts, audit = validate_plan(plan, table)
    assert not audit["rejected"]
    fact = facts["company", "2025-12-31", metric]
    assert fact["value"] == value and fact["scale"] == 1000 and fact["page"] == page
    plan["columns"][0]["period"] = "2024-12-31"
    assert not validate_plan(plan, table)[0]


def test_cover_name_alone_cannot_replace_the_missing_auditor_scope():
    doc = source()
    doc["pages"] = [p for p in doc["pages"] if p["page"] != 15]
    assert all(
        not c["scopes"]
        for t in build_tables(doc, ["2025-12-31", "2024-12-31"])
        for c in t["columns"]
    )


def test_saved_ocr_reparses_contents_ranges_without_reading_pdf(monkeypatch, tmp_path):
    path = tmp_path / "source.pdf"
    path.write_bytes(b"not a parseable PDF")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    doc = source()
    doc["sha256"] = digest
    doc["discovery"]["contents"] = []
    (tmp_path / f"{digest}-ocr-v5.json").write_text(json.dumps(doc), encoding="utf-8")
    monkeypatch.setattr(filing_reader, "CACHE", tmp_path)
    result = filing_reader.read_statement_pages(path)
    assert any(
        e["printed_page"] == 14 and "auditor" in e["title"] for e in result["discovery"]["contents"]
    )
    assert any(
        e["printed_page"] == 25 and e["kind"] == "notes" for e in result["discovery"]["contents"]
    )


@pytest.mark.parametrize(
    "metric,label",
    [
        ("interest_income", "Interest and equity dividend income"),
        ("interest_expense", "Interest expense"),
    ],
)
def test_cash_flow_adjustments_do_not_become_earnings_measures(metric, label):
    table = next(t for t in build_tables(source(), ["2025-12-31", "2024-12-31"]) if t["page"] == 25)
    row = next(r for r in table["rows"] if r["label"] == label)
    col = table["columns"][0]
    payload = {
        "columns": [
            {
                "column_id": col["id"],
                "period": "2025-12-31",
                "scope_id": "audit-p15",
                "unit_id": col["units"][0]["id"],
                "basis_ids": [],
            }
        ],
        "rows": [{"row_id": row["id"], "metric": metric}],
    }
    facts, audit = validate_plan(payload, table)
    assert not facts and "cash-flow adjustment" in audit["rejected"][0]["reason"]


def test_printed_asset_and_liability_totals_require_component_reconciliation():
    table = next(t for t in build_tables(source(), ["2025-12-31", "2024-12-31"]) if t["page"] == 23)
    from agent_ui.table_interpretation import validated_column_options

    payload = {
        "columns": list(validated_column_options(table).values()),
        "rows": [{"row_id": r["id"], "metric": r["metric"]} for r in table["subtotals"]],
    }
    facts, audit = validate_plan(payload, table)
    assert not audit["rejected"]
    assert facts["company", "2024-12-31", "total_assets"]["value"] == "790985"
    # The current tax-assets dash was not recognised; never fill that blank with zero.
    assert ("company", "2025-12-31", "total_assets") not in facts
    assert facts["company", "2025-12-31", "total_liabilities"]["value"] == "594692"
    changed = source()
    for page in changed["pages"]:
        if page["page"] == 23:
            for box in page["boxes"]:
                if box["text"] == "371,960":
                    box["text"] = "371,961"
    table = next(t for t in build_tables(changed, ["2025-12-31", "2024-12-31"]) if t["page"] == 23)
    assert not any(r["metric"] == "total_assets" for r in table["subtotals"])


@pytest.mark.parametrize(
    "variant", ["source", "blank", "rule", "digit", "minus_number", "vertical", "noise"]
)
def test_missing_cell_requires_an_isolated_printed_dash(variant):
    from PIL import Image, ImageDraw

    from agent_ui.ocr_fallback import recover_table_dashes
    from agent_ui.table_interpretation import validated_column_options

    document = source()
    page = next(p for p in document["pages"] if p["page"] == 23)
    with Image.open(Path(__file__).parent / "fixtures/hiscox_balance_sheet.png") as source_image:
        image = source_image.copy()
    if variant != "source":
        draw = ImageDraw.Draw(image)
        draw.rectangle((1678, 880, 1844, 934), fill="white")
        if variant == "rule":
            draw.rectangle((1678, 903, 1844, 907), fill="black")
        elif variant == "digit":
            draw.ellipse((1785, 885, 1820, 930), outline="black", width=5)
        elif variant == "minus_number":
            draw.rectangle((1760, 903, 1790, 907), fill="black")
            draw.ellipse((1800, 885, 1830, 930), outline="black", width=5)
        elif variant == "vertical":
            draw.rectangle((1790, 885, 1794, 930), fill="black")
        elif variant == "noise":
            draw.rectangle((1790, 903, 1793, 906), fill="black")
    recover_table_dashes(page, image)
    recovered = [
        b
        for b in page["boxes"]
        if b.get("fallback", {}).get("method") == "isolated-dash-image-geometry"
    ]
    assert bool(recovered) == (variant == "source")
    if recovered:
        assert len(recovered) == 1 and recovered[0]["text"] == "—"
        assert recovered[0]["fallback"]["thresholds"] == [100, 180]
        before = len(page["boxes"])
        recover_table_dashes(page, image)
        assert len(page["boxes"]) == before  # Existing cells are never replaced or duplicated.
    table = next(t for t in build_tables(document, ["2025-12-31", "2024-12-31"]) if t["page"] == 23)
    facts, _ = validate_plan(
        {
            "columns": list(validated_column_options(table).values()),
            "rows": [{"row_id": r["id"], "metric": r["metric"]} for r in table["subtotals"]],
        },
        table,
    )
    key = ("company", "2025-12-31", "total_assets")
    if variant == "source":
        assert facts[key]["value"] == "757250"
    else:
        assert key not in facts
