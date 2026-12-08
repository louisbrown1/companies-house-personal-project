import pytest
from fixture_credit import FACILITY, assessment, bm_evidence, case

from agent_ui.campari import CampariReview, render_campari
from agent_ui.credit_memo_inputs import EvidenceReview


@pytest.mark.parametrize("hypothetical", [True, False])
def test_requested_terms_are_separate_from_reviewed_source_findings(hypothetical):
    result = assessment(facility=FACILITY.model_copy(update={"hypothetical": hypothetical}))
    for area in ("purpose", "amount", "repayment", "insurance"):
        section = getattr(result.campari, area)
        coverage = section.financial_coverage
        assert coverage.supplied_inputs[0].provenance == (
            "hypothetical_request" if hypothetical else "applicant_request"
        )
        assert coverage.unchecked and coverage.judgement_status == "pending"
        assert all(f.evidence_ids for f in coverage.evidenced_findings)
        assert coverage.partial_conclusion == section.conclusion
    assert "not a validated funding requirement" in result.campari.amount.conclusion
    assert "have not been verified" in result.campari.insurance.conclusion
    assert result.recommendation == "Defer pending information"
    assert "Supplied inputs are not independently verified" in "\n".join(
        render_campari(result.campari)
    )


def test_excluded_sources_and_group_guarantees_do_not_become_facility_protection():
    row = dict(
        id="guarantee",
        kind="note",
        metric="group_guarantees",
        scope="group",
        period="2026-03-28",
        excerpt="The group guarantees another company's obligations.",
        url="https://example.com/accounts",
    )
    result = assessment([row])
    coverage = result.campari.insurance.financial_coverage
    assert coverage.evidenced_findings[0].scope == "mixed or unconfirmed"
    assert "do not establish protection" in coverage.partial_conclusion
    assert result.campari.insurance.status == "insufficient_evidence"
    excluded = assessment(
        [row], reviews={"guarantee": EvidenceReview(status="excluded", reason="Not accepted")}
    )
    assert not excluded.campari.insurance.financial_coverage.evidenced_findings


def test_reviewed_forecast_dscr_remains_analyst_input_and_decline_gate_survives():
    base = next(r for r in bm_evidence() if r["metric"] == "operating_profit")
    cash = {**base, "metric": "operating_cash_flow"}
    manual = CampariReview(
        status="supported",
        rationale="Proposed approval",
        source_reference="Analyst file",
        reviewed=True,
    )
    facility = FACILITY.model_copy(
        update={
            "repayment_case": case(cash_available_gbp="50"),
            "campari_reviews": {"repayment": manual},
        }
    )
    result = assessment([cash], facility=facility)
    coverage = result.campari.repayment.financial_coverage
    forecasts = [i for i in coverage.supplied_inputs if i.provenance == "analyst_reviewed_forecast"]
    assert len(forecasts) == 2 and all("policy:" in i.source_reference for i in forecasts)
    assert not any("forecast DSCR" in f.summary for f in coverage.evidenced_findings)
    assert result.recommendation == "Recommend decline"
    assert result.campari.repayment.status == "concern"
    assert coverage.judgement_status == "recorded"
    assert "does not cover" in coverage.partial_conclusion


def test_unreviewed_forecast_cannot_supply_dscr_or_remove_gaps():
    facility = FACILITY.model_copy(update={"repayment_case": case(reviewed=False)})
    result = assessment(facility=facility)
    coverage = result.campari.repayment.financial_coverage
    assert not any(i.provenance == "analyst_reviewed_forecast" for i in coverage.supplied_inputs)
    assert coverage.unchecked and result.recommendation == "Defer pending information"
