import asyncio
import gzip
import json
from pathlib import Path

import pytest
from fixture_credit import COMPANY, FACILITY, bm_evidence, bm_reviews
from pydantic import ValidationError

from agent_ui.credit_memo import draft_memo
from agent_ui.credit_memo_evidence import collect_review_facts, reviewed_facts
from agent_ui.credit_memo_inputs import EvidenceReview, FacilityRequest
from agent_ui.credit_memo_rendering import liquidity_observation
from agent_ui.hybrid_accounts import candidate_rows
from agent_ui.validation import EvidenceBundle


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


def test_memo_highlights_are_compact_latest_borrower_facts_without_losing_units():
    from agent_ui.credit_memo_highlights import memo_highlight_candidates

    base = {
        "id": "ev_001",
        "metric": "cash",
        "period": "2026-03-28",
        "scope": "company",
        "value": "269",
        "scale": 1000000,
        "page": 1,
        "currency": "GBP",
        "url": "https://example.com/filing#page=1",
        "excerpt": "Long source " * 5000,
        "source_pdf_sha256": "a" * 64,
        "duration_excerpt": "Long header " * 5000,
    }
    rows = [
        base,
        dict(base, id="ev_002", period="2025-03-29"),
        dict(base, id="ev_003", scope="group", period="2027-03-28"),
    ]
    candidates = memo_highlight_candidates(rows)
    assert [r.evidence_id for r in candidates] == ["ev_001"]
    fact = candidates[0].structured_fact["cash"]
    assert fact == {
        "value": "269",
        "scale": 1000000,
        "page": 1,
        "currency": "GBP",
        "scope": "company",
        "period": "2026-03-28",
    }
    assert len(json.dumps([r.structured_fact for r in candidates])) < 300
    assert candidates[0].verbatim_excerpt == base["excerpt"]
    assert (
        len(
            memo_highlight_candidates(
                [dict(base, id=f"ev_{i}", metric=f"metric_{i}") for i in range(50)]
            )
        )
        == 20
    )
