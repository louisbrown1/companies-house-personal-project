from decimal import Decimal

import pytest
from fixture_credit import FACILITY, assessment, row

from agent_ui.credit_memo_inputs import EvidenceReview


def balance(assets="751870", liabilities="775052"):
    a = row("a", "2025-04-30", assets)
    b = row("b", "2025-04-30", liabilities)
    for r, m in [(a, "current_assets"), (b, "current_liabilities")]:
        r.update(metric=m, scale=1, excerpt=m.replace("_", " ") + " | " + r["value"])
    return [a, b]


def test_capacity_distinguishes_historical_deficit_from_missing_repayment():
    facility = FACILITY.model_copy(update={"amount_gbp": Decimal("10000000")})
    a = assessment(balance(), facility=facility)
    calculations = {c.metric: c for c in a.calculations}
    assert calculations["Net working capital"].value == Decimal("-23182")
    assert round(calculations["Requested facility / current assets"].value, 2) == Decimal("13.30")
    assert a.campari.means.capacity_findings[0].classification == "supported_concern"
    assert a.campari.amount.capacity_findings[0].classification == "capacity_not_established"
    assert a.campari.repayment.capacity_findings[0].classification == "capacity_not_established"
    assert "not a maximum lending limit" in a.campari.amount.capacity_findings[0].limitation
    assert a.recommendation == "Defer pending information"


@pytest.mark.parametrize(
    "change", ["group", "unreviewed", "different_filing", "old_period", "duplicate", "zero"]
)
def test_capacity_calculations_keep_validation_boundaries(change):
    rows = balance()
    reviews = {r["id"]: EvidenceReview(status="confirmed") for r in rows}
    if change == "group":
        rows[0]["scope"] = "group"
    elif change == "unreviewed":
        reviews.pop("a")
    elif change == "different_filing":
        rows[1]["url"] = "https://example.com/other"
    elif change == "old_period":
        rows[1]["period"] = "2024-04-30"
    elif change == "duplicate":
        rows.append({**rows[0], "id": "duplicate"})
        reviews["duplicate"] = EvidenceReview(status="confirmed")
    else:
        rows[0]["value"] = "0"
    a = assessment(rows, reviews=reviews)
    metrics = {c.metric for c in a.calculations}
    if change != "zero":
        assert "Net working capital" not in metrics
    if change not in {"different_filing", "old_period"}:
        assert "Requested facility / current assets" not in metrics
    assert a.recommendation == "Defer pending information"


def test_positive_working_capital_is_limited_strength_not_automatic_approval():
    a = assessment(balance("1000000", "500000"))
    assert a.campari.means.capacity_findings[0].classification == "supported_strength"
    assert a.recommendation == "Defer pending information"
    renamed = balance("1000000", "500000")
    for r in renamed:
        r["company_name"] = "Unrelated company name"
    assert assessment(renamed).campari.means.capacity_findings == a.campari.means.capacity_findings
