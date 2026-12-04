"""Real M&S parent balance-sheet panels; amounts must remain source-bound."""

import gzip
import json
from decimal import Decimal
from pathlib import Path

import pytest

from agent_ui.table_interpretation import (
    build_tables,
    metric_compatible,
    validate_plan,
    validated_column_options,
)


@pytest.fixture
def document():
    with gzip.open(
        Path(__file__).parent / "fixtures/ms_parent_balance_panels.json.gz", "rt", encoding="utf-8"
    ) as stream:
        return json.load(stream)


def subtotal_facts(document):
    facts = {}
    for table in build_tables(document, ["2026-03-28"]):
        plan = {
            "columns": list(validated_column_options(table).values()),
            "rows": [
                {"row_id": r["id"], "metric": r["metric"]} for r in table.get("subtotals", [])
            ],
        }
        found, audit = validate_plan(json.dumps(plan), table)
        assert not audit["rejected"] and not audit["conflicts"]
        facts.update(found)
    return facts


def test_parent_current_subtotals_reconcile_without_inventing_missing_dashes(document):
    tables = build_tables(document, ["2026-03-28"])
    assert len(tables) == 2 and {t["page"] for t in tables} == {116}
    assert all("Current liabilities Total equity" != r["label"] for t in tables for r in t["rows"])
    facts = subtotal_facts(document)
    assets = facts["group", "2026-03-28", "current_assets"]
    liabilities = facts["group", "2026-03-28", "current_liabilities"]
    assert Decimal(assets["value"]) == Decimal("2591.5")
    assert Decimal(liabilities["value"]) == Decimal("2997.1")
    assert round(Decimal(assets["value"]) / Decimal(liabilities["value"]), 2) == Decimal("0.86")
    for fact in [assets, liabilities]:
        index = int(fact["cell_id"].split("b")[-1])
        source = document["pages"][0]["boxes"][index]
        assert fact["source_box"] == source["box"] and fact["source_text"] == source["text"]
        assert fact["pdf_sha256"] == document["sha256"]
    assert len(liabilities["interpretation_evidence"]["reconciliation_ids"]) == 2
    assert not metric_compatible("current_liabilities", "Current liabilities Total equity")
    assert not metric_compatible("current_assets", "Total current assets and liabilities")


@pytest.mark.parametrize("mutation", ["total", "subtotal", "date", "missing"])
def test_parent_current_liabilities_withheld_without_matching_source_reconciliation(
    document, mutation
):
    boxes = document["pages"][0]["boxes"]
    if mutation in {"total", "subtotal", "missing"}:
        target = "6,891.9" if mutation == "total" else "2,997.1"
        cell = next(b for b in boxes if b["text"].strip() == target)
        cell["text"] = (
            "6,892.9" if mutation == "total" else "2,998.1" if mutation == "subtotal" else "unclear"
        )
    else:
        cells = [
            b for b in boxes if b["text"].strip() == "2026" and min(p[0] for p in b["box"]) > 600
        ]
        assert cells
        for cell in cells:
            cell["text"] = "2027"
    assert ("group", "2026-03-28", "current_liabilities") not in subtotal_facts(document)


@pytest.mark.asyncio
async def test_parent_targets_do_not_trigger_unrelated_company_revenue_search(monkeypatch):
    from agent_ui import document_navigation
    from agent_ui.metric_coverage import retry_coverage

    def no_search(*args, **kwargs):
        pytest.fail("Unrequested income gaps must not start a heading scan")

    monkeypatch.setattr(document_navigation, "build_index", no_search)
    fields = {
        name: {
            "value": value,
            "scale": 1000000,
            "currency": "GBP",
            "scope": "group",
            "period": "2026-03-28",
            "page": 116,
            "excerpt": name,
        }
        for name, value in [
            ("current_assets", "2591.5"),
            ("current_liabilities", "2997.1"),
            ("total_assets", "10114.8"),
        ]
    }
    filing = {
        "period": "2026-03-28",
        "description": "group",
        "figures": {},
        "group_figures": fields,
    }
    assert await retry_coverage(
        None,
        filing,
        {"pages": [], "statement_pages": []},
        "04256886",
        "Example Group plc",
        "retail",
        None,
        None,
        targets={("group", m) for m in fields},
    )
    assert filing["coverage_retry"]["statement_pages"] == []
    assert any(
        r["metric"] == "revenue" and r["status"] == "unlocated" for r in filing["metric_coverage"]
    )
