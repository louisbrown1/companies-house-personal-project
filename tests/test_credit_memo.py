import asyncio
import gzip
import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_metric_coverage import extract, source

from agent_ui.credit_memo import (
    EvidenceReview,
    FacilityRequest,
    collect_review_facts,
    draft_memo,
    liquidity_observation,
    reviewed_facts,
)
from agent_ui.financial_health import add_financial_evidence
from agent_ui.hybrid_accounts import candidate_rows
from agent_ui.validation import EvidenceBundle

COMPANY = {"company_name": "B & M RETAIL LIMITED", "company_number": "01357507"}
FACILITY = FacilityRequest(
    facility_type="Working-capital revolver",
    amount_gbp="25000000",
    tenor_months=12,
    purpose="Fund seasonal stock purchases.",
    repayment="Cash collections from stock sales.",
    hypothetical=True,
)


def bm_evidence():
    filing = extract("bm", source("bm"))
    filing.update(
        filed="2026-08-07",
        description="full accounts",
        url="https://find-and-update.company-information.service.gov.uk/company/01357507/filing-history/MzUzNzE5MDE4OGFkaXF6a2N4/document?format=pdf&download=0",
    )
    bundle = EvidenceBundle(evidence=[], uncertainty=[])
    add_financial_evidence(bundle, {}, {"filings": [filing], "gaps": []})
    return collect_review_facts(bundle, COMPANY["company_number"])


def bm_reviews(rows):
    # Values independently checked against the printed B&M statement fixtures.
    verified = {
        "revenue": ("4624", 56),
        "operating_profit": ("327", 56),
        "current_assets": ("1040", 57),
        "current_liabilities": ("-681", 57),
    }
    result = {}
    for r in rows:
        if r["metric"] in verified:
            assert (r["value"], r["page"]) == verified[r["metric"]]
            assert (r["scale"], r["scope"], r["period"]) == (1000000, "company", "2026-03-28")
            result[r["id"]] = EvidenceReview(status="confirmed")
    assert len(result) == len(verified)
    result[next(r["id"] for r in rows if r["metric"] == "current_ratio")] = EvidenceReview(
        status="confirmed"
    )
    return result


def test_bm_working_capital_draft(monkeypatch):
    monkeypatch.setenv("MODEL_PROVIDER", "gemini")  # deterministic draft, no network
    rows = bm_evidence()
    reviews = bm_reviews(rows)
    draft = asyncio.run(draft_memo(COMPANY, FACILITY, rows, reviews, ""))["text"]
    for expected in (
        "hypothetical",
        "£25,000,000.00",
        "1.53×",
        "monthly cash forecast",
        "Debt-service coverage is unassessed",
        "Pending analyst review",
        "#page=57",
    ):
        assert expected in draft
    assert all(r["id"] not in draft for r in rows if r["id"] not in reviews)
    mixed = [dict(r, scope="group") if r["metric"] == "current_liabilities" else r for r in rows]
    assert liquidity_observation(reviewed_facts(mixed, reviews)) is None


def test_memo_calculation_recomputes_and_withholds_missing_input(monkeypatch):
    monkeypatch.setenv("MODEL_PROVIDER", "gemini")
    rows = bm_evidence()
    margin = next(r for r in rows if r["metric"] == "operating_margin")
    profit, revenue = margin["inputs"]
    reviews = {k: EvidenceReview(status="confirmed") for k in (margin["id"], revenue)}
    reviews[profit] = EvidenceReview(
        status="corrected", corrected_value="231.2", reason="Checked filing"
    )

    def draft():
        return asyncio.run(draft_memo(COMPANY, FACILITY, rows, reviews, ""))["text"]

    assert "5.00%" in draft() and "7.07%" not in draft()
    reviews[revenue] = EvidenceReview(status="excluded", reason="Check period")
    assert "withheld" in draft() and "5.00%" not in draft()


def test_filing_excerpts_keep_attribution_citation_and_scope(monkeypatch):
    monkeypatch.setenv("MODEL_PROVIDER", "gemini")
    url = bm_evidence()[0]["url"].partition("#")[0]

    def item(eid, topic, page, link):
        fact = {
            "topic": topic,
            "excerpt": "Seasonal merchandise was discounted."
            if page == 6
            else "Deposit matured in July.",
            "page": page,
            "filing_period": "2026-03-28",
            "attribution": "Company disclosure",
        }
        return {
            "evidence_id": eid,
            "claim": "accounts_note_disclosure",
            "source": {"url": link, "kind": "companies_house_api"},
            "structured_fact": {"accounts_note_disclosure": fact},
            "verbatim_excerpt": fact["excerpt"],
            "confidence": 0.8,
        }

    bundle = EvidenceBundle(
        evidence=[
            item("ev_001", "management_explanation", 6, url + "#page=6"),
            item("ev_002", "cash_comparability", 87, url + "#page=87"),
            item("ev_003", "management_explanation", 6, url + "#page=7"),
            item(
                "ev_004",
                "management_explanation",
                6,
                url.replace("01357507", "00000001") + "#page=6",
            ),
        ],
        uncertainty=[],
    )
    rows = collect_review_facts(bundle, COMPANY["company_number"])
    assert [r["kind"] for r in rows] == ["management", "note"]
    reviews = {
        "ev_001": EvidenceReview(status="confirmed", reason="Model slower collections."),
        "ev_002": EvidenceReview(status="excluded", reason="Outside review"),
    }
    draft = asyncio.run(draft_memo(COMPANY, FACILITY, rows, reviews, ""))["text"]
    assert "Management explanation · scope unconfirmed" in draft and "#page=6" in draft
    assert (
        "Analyst assessment: Model slower collections." in draft and "Deposit matured" not in draft
    )
    reviews["ev_001"] = EvidenceReview(status="corrected", corrected_value=5, reason="Invalid")
    with pytest.raises(ValueError, match="printed financial figures"):
        reviewed_facts(rows, reviews)


def test_reviews_retain_original_and_reject_unknowns():
    rows = bm_evidence()
    row = rows[0]
    reviews = {
        row["id"]: EvidenceReview(
            status="corrected", corrected_value="123", reason="Checked printed column"
        )
    }
    assert reviewed_facts(rows, reviews)[0]["value"] == "123"
    assert row["value"] != "123"
    with pytest.raises(ValueError):
        reviewed_facts([], reviews)
    with pytest.raises(ValidationError):
        EvidenceReview(status="corrected", corrected_value="123")
    with pytest.raises(ValidationError):
        FacilityRequest.model_validate({**FACILITY.model_dump(), "amount_gbp": "NaN"})


def test_barclays_same_amount_requires_source_page_scope():
    with gzip.open(Path(__file__).parent / "fixtures/barclays_scope.json.gz") as stream:
        doc = json.load(stream)
    facts = [
        c
        for r in candidate_rows(doc, "bank")
        if "cash_central_banks" in r["allowed_metrics"]
        for c in r["cells"]
    ]
    for year, value in [("2025", "21208"), ("2024", "29819")]:
        assert {
            (f["page"], f["scope"])
            for f in facts
            if f["period"].startswith(year) and f["value"] == value
        } == {(202, "group"), (203, "company")}
