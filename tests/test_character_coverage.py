from fixture_credit import FACILITY, assessment, bm_evidence
from fixture_credit import biography_record as record
from fixture_credit import management_pack as pack

from agent_ui.campari import CampariReview, render_campari
from agent_ui.credit_memo_inputs import EvidenceReview
from agent_ui.management_biographies import biography_rows
from agent_ui.management_evidence import registry_rows


def sources():
    return bm_evidence() + registry_rows(pack()) + biography_rows([record()])


def test_character_distinguishes_evidenced_unchecked_and_pending_judgement():
    result = assessment(sources())
    section = result.campari.character
    coverage = section.character_coverage
    assert len(coverage.evidenced) == 3
    assert {e.scope for e in coverage.evidenced} == {"company", "scope unconfirmed"}
    assert any("borrower duties are unverified" in e.summary for e in coverage.evidenced)
    assert any("Collection complete" in e.summary for e in coverage.evidenced)
    assert any("Conduct checks" in gap for gap in coverage.unchecked)
    assert any("Credit conduct" in gap for gap in coverage.unchecked)
    assert coverage.judgement_status == "pending"
    assert section.status == "insufficient_evidence" and not section.risks
    assert "not adverse findings" in section.conclusion
    assert result.recommendation == "Defer pending information"
    text = "\n".join(render_campari(result.campari))
    assert all(
        label in text
        for label in ("Assessment:", "Decision requirement:", "Evidence IDs (reading order):")
    )


def test_unreviewed_and_excluded_sources_do_not_fill_character():
    rows = sources()
    reviews = {r["id"]: EvidenceReview(status="excluded", reason="Not accepted") for r in rows}
    for selected in ({}, reviews):
        coverage = assessment(rows, reviews=selected).campari.character.character_coverage
        assert not coverage.evidenced
        assert any(
            "director appointments have not been established" in g for g in coverage.unchecked
        )
        assert any("experience has not been established" in g for g in coverage.unchecked)


def test_analyst_judgement_is_separate_from_independently_unchecked_conduct():
    review = CampariReview(
        status="supported",
        rationale="Synthetic documented assessment",
        source_reference="Analyst file",
        reviewed=True,
    )
    facility = FACILITY.model_copy(update={"campari_reviews": {"character": review}})
    result = assessment(sources(), facility=facility)
    section = result.campari.character
    assert section.status == "supported"
    assert section.character_coverage.judgement_status == "recorded"
    assert "Synthetic documented assessment" in section.character_coverage.analyst_judgement
    assert section.character_coverage.unchecked
    assert "still needed" not in section.conclusion
    assert result.recommendation == "Defer pending information"
