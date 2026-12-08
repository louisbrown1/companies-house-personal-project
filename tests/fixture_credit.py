"""Shared test builders; each call returns fresh mutable evidence."""

from datetime import date

from fixture_accounts import extract, source

from agent_ui.credit_assessment import RepaymentCase, assess_credit
from agent_ui.credit_memo_evidence import collect_review_facts, reviewed_facts
from agent_ui.credit_memo_inputs import EvidenceReview, FacilityRequest
from agent_ui.financial_health import add_financial_evidence
from agent_ui.financial_history import build_financial_history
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


def assessment(rows=None, facility=FACILITY, reviews=None):
    rows = bm_evidence() if rows is None else rows
    reviews = (
        reviews
        if reviews is not None
        else {row["id"]: EvidenceReview(status="confirmed") for row in rows}
    )
    return assess_credit(
        facility, reviewed_facts(rows, reviews), rows, reviews, today=date(2026, 11, 20)
    )


def synthetic_cash():
    # Scenario input, not an assertion that the statement-only fixture contains cash flow.
    base = next(r for r in bm_evidence() if r["metric"] == "operating_profit")
    return {**base, "metric": "operating_cash_flow", "value": "50"}


def case(**changes):
    return RepaymentCase(
        **{
            "forecast_source": "Synthetic reviewed borrower forecast, 20 November 2026",
            "policy_source": "Synthetic test policy, coverage 1.2 times",
            "horizon_months": 12,
            "cash_available_gbp": "150",
            "downside_cash_available_gbp": "125",
            "total_debt_service_gbp": "100",
            "minimum_dscr": "1.2",
            "reviewed": True,
            "runbook_checks": "Synthetic test: full debt schedule, seasonal clean-down and restrictions checked.",
            **changes,
        }
    )


def biography_record(name="Alex Smith", role="Chief Executive Officer"):
    return dict(
        name=name,
        role=role,
        url="https://example.com/board",
        retrieved_at="2026-11-21",
        excerpt="Alex previously led a retail group and joined the board in 2024. The biography describes finance and retail operations experience.",
    )


def management_pack():
    return {
        "company_number": "01357507",
        "officers": {
            "total_results": 3,
            "items": [
                {
                    "name": "EXAMPLE, Alex",
                    "officer_role": "director",
                    "appointed_on": "2020-01-01",
                    "date_of_birth": {"year": 1960},
                    "address": {"address_line_1": "Private detail"},
                },
                {"name": "Former", "officer_role": "director", "resigned_on": "2021-01-01"},
                {"name": "Secretary", "officer_role": "secretary"},
            ],
        },
    }


def row(eid, period, value, **extra):
    return dict(
        id=eid,
        metric="revenue",
        period=period,
        value=str(value),
        scale=1000000,
        currency="GBP",
        scope="company",
        filing_period=period,
        accounting_basis="reported",
        url="https://example.com/filing",
        excerpt="Revenue | " + str(value),
        period_days=364,
        **extra,
    )


def build(rows):
    return build_financial_history(
        rows, {r["id"]: EvidenceReview(status="confirmed") for r in rows}
    )


def comparative(eid, period, value, filing_period):
    r = row(eid, period, value)
    r.update(filing_period=filing_period, column_role="comparative", series_only=True)
    return r


def registry_pack():
    return {
        "company_number": "01357507",
        "profile": {
            "company_number": "01357507",
            "company_name": "Example Ltd",
            "sic_codes": ["47190"],
            "registered_office_address": {"locality": "Liverpool"},
        },
        "charges": {"total_count": 0},
    }


REGISTRY_ARGS = {
    "sic_codes": ["47190"],
    "location": "Liverpool",
    "company_status": ["active"],
    "size": 1,
}
