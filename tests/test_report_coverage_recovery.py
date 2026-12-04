"""Retained source geometry for identity, lease and liquidity regressions."""

import gzip
import json
from copy import deepcopy
from pathlib import Path

import pytest

from agent_ui.account_fields import fields_for
from agent_ui.accounts_notes import extract_notes
from agent_ui.banking_notes import extract_banking_notes
from agent_ui.document_context import bind_document
from agent_ui.page_selection import companion_pages


@pytest.fixture
def source_documents():
    with gzip.open(
        Path(__file__).parent / "fixtures/report_coverage_recovery.json.gz", "rt", encoding="utf-8"
    ) as f:
        return json.load(f)


@pytest.mark.parametrize("label,period", [("bm2025", "2025-03-29"), ("bm2024", "2024-03-30")])
def test_report_titles_and_note_comparatives_do_not_change_filing_identity(
    source_documents, label, period
):
    doc = source_documents[label]
    doc["registry_binding"] = {
        "source": "companies_house_filing_history",
        "company_number": "01357507",
        "period": period,
    }
    identity = bind_document(doc, "B & M RETAIL LIMITED", "01357507", period)["identity"]
    assert identity["verified"], identity
    assert all(d["page"] != 67 for d in identity["evidence"]["statement_dates"])
    # A wrong legal entity or true primary-statement date still vetoes the filing.
    wrong = bind_document(doc, "Other Retail Limited", "01357507", period)["identity"]
    assert not wrong["verified"] and "different_cover_entity" in wrong["contradictions"]
    changed = deepcopy(doc)
    page = next(
        p for p in changed["pages"] if p["page"] in changed["statement_pages"] and p["page"] > 3
    )
    for box in page["boxes"]:
        box["text"] = box["text"].replace(period[:4], str(int(period[:4]) - 2))
    assert not bind_document(changed, "B & M RETAIL LIMITED", "01357507", period)["identity"][
        "verified"
    ]


def test_observed_liquidity_companion_recovers_both_lease_schedules(source_documents):
    doc = source_documents["bmleases"]
    doc["identity"] = {
        "verified": True,
        "company_name": "B & M RETAIL LIMITED",
        "period": "2026-03-28",
    }
    pages, decisions = companion_pages(doc["navigation"], fields_for("retail"))
    assert 94 in pages
    assert any(d["field_id"] == "leases" and 94 in d["pages"] for d in decisions)
    doc["notes_start"] = min(p["page"] for p in doc["pages"])
    notes = extract_notes(doc, "2026-03-28", "2025-03-29", "B & M RETAIL LIMITED", "retail")
    assert {m["period"] for m in notes["maturities"]} == {"2026-03-28", "2025-03-29"}


def test_liquidity_heading_cannot_displace_substantive_stress_explanation(source_documents):
    doc = source_documents["barclays"]
    doc["identity"] = {
        "verified": True,
        "company_name": "BARCLAYS BANK UK PLC",
        "period": "2025-12-31",
    }
    notes = extract_banking_notes(doc, "2025-12-31", "BARCLAYS BANK UK PLC")
    liquidity = [d for d in notes["disclosures"] if d["topic"] == "liquidity_management"]
    assert not any(d["excerpt"].strip() == "d. Liquidity risk stress testing" for d in liquidity)
    assert any(
        "Internal Liquidity Stress Test" in d["excerpt"] and "outflows" in d["excerpt"]
        for d in liquidity
    )
