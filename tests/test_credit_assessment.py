from datetime import date
from decimal import Decimal

import pytest
from fixture_credit import FACILITY, bm_evidence, bm_reviews, case
from pydantic import ValidationError

from agent_ui.campari import AREAS, CampariReview
from agent_ui.credit_assessment import assess_credit, repayment_recommendation
from agent_ui.credit_memo_evidence import reviewed_facts
from agent_ui.credit_memo_inputs import EvidenceReview


def test_bm_historical_liquidity_is_not_approval_or_dscr():
    rows = bm_evidence()
    reviews = bm_reviews(rows)
    result = assess_credit(
        FACILITY, reviewed_facts(rows, reviews), rows, reviews, today=date(2026, 11, 20)
    )
    assert result.recommendation == "Defer pending information"
    ratio = next(c for c in result.calculations if c.metric == "Current ratio")
    assert round(ratio.value, 2) == Decimal("1.53")
    assert ratio.evidence_ids
    assert not any("DSCR" in c.metric for c in result.calculations)
    assert any("operating cash flow is missing" in f.reason for f in result.findings)
    assert any("inventory" in item for item in result.required_information)


def test_older_accepted_cash_cannot_replace_unreviewed_latest_filing():
    base = next(r for r in bm_evidence() if r["metric"] == "operating_profit")
    old = {**base, "id": "old", "metric": "operating_cash_flow", "period": "2025-03-29"}
    latest = {**old, "id": "latest", "period": "2026-03-28"}
    reviews = {"old": EvidenceReview(status="confirmed")}
    facility = FACILITY.model_copy(update={"repayment_case": case()})
    result = assess_credit(facility, [old], [old, latest], reviews)
    assert result.recommendation == "Defer pending information"
    assert not any("Historical operating" in calc.metric for calc in result.calculations)
    assert any("unreviewed" in finding.reason for finding in result.findings)


@pytest.mark.parametrize("conditions", ["", "Complete security documents"])
def test_full_assessment_labels_forecast_sources_and_supports_conditions(conditions):
    base = next(r for r in bm_evidence() if r["metric"] == "operating_profit")
    cash = {**base, "metric": "operating_cash_flow"}
    reviews = {cash["id"]: EvidenceReview(status="confirmed")}
    facility = FACILITY.model_copy(
        update={
            "repayment_case": case(conditions=conditions),
            "campari_reviews": {
                area: CampariReview(
                    status="supported",
                    rationale="Synthetic verified test case; risks addressed.",
                    source_reference="Synthetic test evidence pack, section " + area,
                    reviewed=True,
                )
                for area in AREAS
            },
        }
    )
    result = assess_credit(facility, [cash], [cash], reviews, today=date(2026, 11, 20))
    assert result.recommendation == (
        "Support subject to conditions" if conditions else "Support approval"
    )
    dscr = next(calc for calc in result.calculations if calc.metric == "Base forecast DSCR")
    assert dscr.value == Decimal("1.5")
    assert "Analyst-supplied" in dscr.limitation and not dscr.evidence_ids


def test_scope_currency_period_conflicts_and_exclusions_do_not_supply_borrower_cash():
    rows = bm_evidence()
    base = next(r for r in rows if r["metric"] == "operating_profit")
    for overrides in ({"scope": "group"}, {"currency": "USD"}, {"period": "2025-03-29"}):
        cash = {**base, **overrides, "id": "cash-test", "metric": "operating_cash_flow"}
        facts = [base, cash]
        result = assess_credit(FACILITY, facts, [], {}, today=date(2026, 11, 20))
        assert not result.calculations
    cash = {**base, "id": "cash-test", "metric": "operating_cash_flow", "value": "50"}
    result = assess_credit(FACILITY, [base, cash, {**cash, "id": "duplicate"}], [], {})
    assert not result.calculations
    reviews = {cash["id"]: EvidenceReview(status="excluded", reason="Wrong amount")}
    assert not reviewed_facts([cash], reviews)


def test_cash_comparison_uses_scale_and_corrections_without_calling_it_debt_service():
    base = next(r for r in bm_evidence() if r["metric"] == "operating_profit")
    cash = {**base, "metric": "operating_cash_flow"}
    reviews = {
        cash["id"]: EvidenceReview(
            status="corrected", corrected_value="50", reason="Source checked"
        )
    }
    result = assess_credit(FACILITY, reviewed_facts([cash], reviews), [cash], reviews)
    assert result.calculations[0].value == 2
    assert "not DSCR" in result.calculations[0].limitation
    assert result.recommendation == "Defer pending information"


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, "Support approval"),
        (
            {"conditions": "Execute agreed security before drawdown"},
            "Support subject to conditions",
        ),
        ({"cash_available_gbp": "99"}, "Recommend decline"),
        ({"downside_cash_available_gbp": "110"}, "Defer pending information"),
        ({"cash_available_gbp": "110"}, "Defer pending information"),
        ({"reviewed": False}, "Defer pending information"),
        ({"horizon_months": 6}, "Defer pending information"),
    ],
)
def test_documented_forecast_and_policy_drive_recommendation(changes, expected):
    assert repayment_recommendation(case(**changes), FACILITY, False) == expected
    assert repayment_recommendation(case(**changes), FACILITY, True) == "Defer pending information"


@pytest.mark.parametrize(
    "changes",
    [
        {"total_debt_service_gbp": 0},
        {"cash_available_gbp": "NaN"},
        {"minimum_dscr": 0},
        {"forecast_source": ""},
    ],
)
def test_invalid_forecast_inputs_rejected(changes):
    with pytest.raises(ValidationError):
        case(**changes)


def test_runbooks_differ_and_unconfirmed_notes_do_not_prove_repayment():
    rows = bm_evidence()
    reviews = bm_reviews(rows)
    note = {
        "id": "note",
        "kind": "note",
        "scope": "scope unconfirmed",
        "period": "2026-03-28",
        "excerpt": "Group cash can be restricted.",
    }
    reviews["note"] = EvidenceReview(status="confirmed")
    result = assess_credit(
        FACILITY,
        reviewed_facts(rows, reviews={k: v for k, v in reviews.items() if k != "note"}),
        rows + [note],
        reviews,
    )
    assert any(f.category == "gap" and f.evidence_ids == ["note"] for f in result.findings)
    term = assess_credit(FACILITY.model_copy(update={"facility_type": "Term loan"}), [], [], {})
    assert any("amortisation" in text for text in term.required_information)
