from fixture_credit import assessment, bm_evidence
from fixture_credit import biography_record as record

from agent_ui.credit_memo_inputs import EvidenceReview
from agent_ui.management_assessment import management_paragraphs
from agent_ui.management_biographies import biography_rows


def test_reviewed_management_synthesis_keeps_scope_and_repayment_gates():
    bios = biography_rows([record(), record("Sam Jones", "Interim Chief Financial Officer")])
    rows = bm_evidence() + bios
    reviews = {r["id"]: EvidenceReview(status="confirmed") for r in rows}
    reviews[bios[0]["id"]] = EvidenceReview(
        status="confirmed",
        reason="Prior retail leadership is relevant; delivery remains unverified.",
    )
    result = assessment(rows, reviews=reviews)
    management = result.campari.management
    assert len(management.strengths) == 1
    assert management.strengths[0].evidence_ids == [bios[0]["id"]]
    assert "corporate/group" in management.strengths[0].text
    assert "matching names do not verify" in management.borrower
    assert any("succession" in p.text for p in management.execution_risks)
    assert "Prior retail leadership" in "\n".join(management_paragraphs(management))
    assert result.recommendation == "Defer pending information"


def test_unreviewed_and_excluded_biographies_cannot_inform_synthesis():
    bios = biography_rows([record(), record("Sam Jones", "Interim Chief Financial Officer")])
    rows = bm_evidence() + bios
    reviews = {r["id"]: EvidenceReview(status="confirmed") for r in bm_evidence()}
    reviews[bios[0]["id"]] = EvidenceReview(status="excluded", reason="Wrong person")
    assert assessment(rows, reviews=reviews).campari.management is None


def test_no_interpretation_does_not_invent_strengths():
    result = assessment(bm_evidence() + biography_rows([record()]))
    assert not result.campari.management.strengths
    assert any("reviewed interpretation" in gap for gap in result.campari.management.gaps)
