from decimal import Decimal

import pytest
from fixture_credit import FACILITY, assessment, case, synthetic_cash
from pydantic import ValidationError

from agent_ui.campari import (
    AREAS,
    CampariAssessment,
    CampariReview,
    load_runbook,
    validate_campari_references,
)
from agent_ui.credit_assessment import render_assessment
from agent_ui.credit_memo_inputs import EvidenceReview, FacilityRequest


def test_bm_has_seven_evidence_bound_sections_without_an_average_score():
    result = assessment()
    assert result.recommendation == "Defer pending information"
    campari = result.campari
    assert all(getattr(campari, area).questions for area in AREAS)
    assert campari.character.status == "insufficient_evidence"
    assert not campari.character.evidence
    assert "£25,000,000.00" in campari.amount.conclusion
    assert campari.amount.status == "insufficient_evidence"
    assert "1.53×" in campari.means.conclusion
    assert any(
        e.scope == "company" and "current assets" in e.summary for e in campari.means.evidence
    )
    assert campari.insurance.status == "insufficient_evidence"
    assert "Character" in result.summary and "Amount" in result.summary
    text = "\n".join(render_assessment(result))
    assert all(area.capitalize() + " — " in text for area in AREAS)
    assert "score" not in CampariAssessment.model_fields
    assert len(campari.runbook_digest) == 64
    data = campari.model_dump()
    del data["character"]
    with pytest.raises(ValidationError):
        CampariAssessment.model_validate(data)


def test_group_and_unconfirmed_notes_remain_context_not_borrower_protection():
    row = {
        "id": "note",
        "kind": "note",
        "metric": "group_guarantees",
        "scope": "group",
        "period": "2026-03-28",
        "excerpt": "The group guarantees another entity's facility.",
        "url": "https://example.com/accounts#page=5",
    }
    result = assessment([row])
    insurance = result.campari.insurance
    assert insurance.status == "insufficient_evidence"
    assert insurance.evidence[0].scope == "group"
    assert any("cannot establish borrower" in risk for risk in insurance.risks)
    excluded = assessment(
        [row], reviews={"note": EvidenceReview(status="excluded", reason="Not borrower protection")}
    )
    assert not excluded.campari.insurance.evidence


def test_good_forecast_does_not_hide_missing_campari_or_manual_repayment_override():
    row = synthetic_cash()
    facility = FACILITY.model_copy(update={"repayment_case": case()})
    result = assessment([row], facility)
    assert result.campari.repayment.status == "supported"
    assert result.recommendation == "Defer pending information"
    assert "character" in result.campari.decisive_areas
    supported = CampariReview(
        status="supported",
        rationale="Synthetic review",
        source_reference="Synthetic evidence",
        reviewed=True,
    )
    facility = FACILITY.model_copy(update={"campari_reviews": {area: supported for area in AREAS}})
    result = assessment([row], facility)
    assert result.campari.repayment.status == "insufficient_evidence"
    assert result.recommendation == "Defer pending information"
    shortfall = facility.model_copy(update={"repayment_case": case(cash_available_gbp="50")})
    result = assessment([row], shortfall)
    assert result.campari.repayment.status == "concern"
    assert result.recommendation == "Recommend decline"


def test_analyst_concern_blocks_approval_and_unconfirmed_reviews_do_not_resolve_gaps():
    row = synthetic_cash()
    reviews = {
        area: CampariReview(
            status="supported",
            rationale="Synthetic addressed risks",
            source_reference="Synthetic evidence",
            reviewed=True,
        )
        for area in AREAS
    }
    reviews["insurance"] = CampariReview(
        status="concern",
        rationale="Prior ranking claim unresolved",
        source_reference="Synthetic security review",
        reviewed=True,
    )
    facility = FACILITY.model_copy(update={"repayment_case": case(), "campari_reviews": reviews})
    result = assessment([row], facility)
    assert result.recommendation == "Defer pending information"
    assert "insurance" in result.campari.decisive_areas
    reviews["insurance"] = reviews["character"].model_copy(update={"reviewed": False})
    assert assessment([row], facility).campari.insurance.status == "insufficient_evidence"


def test_source_refs_must_belong_to_reviewed_report_and_corrections_flow_through():
    row = synthetic_cash()
    review = CampariReview(
        status="supported", rationale="Reviewed source", evidence_ids=[row["id"]], reviewed=True
    )
    facility = FACILITY.model_copy(update={"campari_reviews": {"means": review}})
    for selections in ({}, {row["id"]: EvidenceReview(status="excluded", reason="Wrong source")}):
        with pytest.raises(ValueError, match="reviewed source evidence"):
            validate_campari_references(facility, [row], selections)
    selections = {
        row["id"]: EvidenceReview(status="corrected", corrected_value="50", reason="Checked source")
    }
    result = assessment([row], facility, selections)
    assert "50,000,000.00" in result.campari.means.evidence[0].summary
    assert "analyst-corrected" in result.campari.means.evidence[0].summary
    assert result.calculations[0].value == Decimal(2)
    with pytest.raises(ValidationError):
        CampariReview(status="supported", rationale=" ", source_reference="X", reviewed=True)
    with pytest.raises(ValidationError):
        CampariReview(status="supported", rationale="Claim without source", reviewed=True)
    with pytest.raises(ValidationError):
        FacilityRequest.model_validate(
            {**FACILITY.model_dump(), "campari_reviews": {"unknown": review.model_dump()}}
        )


def test_facility_runbooks_cover_every_area_and_distinguish_the_funding_cycle():
    for facility in ("Working-capital revolver", "Overdraft", "Term loan"):
        runbook = load_runbook(facility)
        assert set(runbook.model_dump()) == set(AREAS) | {
            "assessment_guidance",
            "guidance_reference",
        }
        assert "EBA/GL/2020/06" in runbook.guidance_reference
        assert "not lending limits" in runbook.assessment_guidance
    assert "inventory" in load_runbook("Working-capital revolver").amount[0]
    assert "peak daily" in load_runbook("Overdraft").amount[0]
    assert "balloon" in load_runbook("Term loan").repayment[0]
