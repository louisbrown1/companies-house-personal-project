import json
from pathlib import Path

import pytest
from fixture_credit import COMPANY, FACILITY
from fixture_credit import biography_record as record

from agent_ui.credit_memo import draft_memo
from agent_ui.credit_memo_inputs import EvidenceReview
from agent_ui.management_biographies import biography_rows
from agent_ui.management_interpretation import interpret_management, validate_interpretation


def response(row):
    return json.dumps(
        dict(
            strengths=[
                dict(
                    topic="retail_execution",
                    evidence_id="b1",
                    quote_id="q0",
                )
            ],
            gaps=[],
            execution_risks=[],
        )
    )


@pytest.mark.asyncio
async def test_blank_source_review_gets_draft_without_inheriting_analyst_approval(monkeypatch):
    row = biography_rows([record()])[0]
    reviews = {row["id"]: EvidenceReview(status="confirmed")}

    async def model(prompt):
        assert "CAMPARI Character and Ability" in prompt
        assert "working capital" in prompt
        assert "Alex previously led a retail group" in prompt
        return response(row)

    monkeypatch.setattr("agent_ui.management_interpretation.request_interpretation", model)
    result = await draft_memo(COMPANY, FACILITY, [row], reviews, "")
    management = result["assessment"]["campari"]["management"]
    assert management["automatic_draft"]["status"] == "draft"
    assert management["automatic_draft"]["content"]["strengths"][0]["quotation"] in row["excerpt"]
    assert not management["strengths"]
    assert reviews[row["id"]].reason is None
    assert "AI draft" in result["text"]
    assert "reviewed interpretation of their relevance is still needed" not in result["text"]
    assert result["assessment"]["recommendation"] == "Defer pending information"


@pytest.mark.parametrize(
    "field,value",
    [
        ("evidence_id", "unknown"),
        ("quote_id", "q999"),
    ],
)
def test_invented_sources_and_quotes_rejected(field, value):
    row = biography_rows([record()])[0]
    data = json.loads(response(row))
    data["strengths"][0][field] = value
    with pytest.raises(ValueError):
        validate_interpretation(json.dumps(data), [row])


@pytest.mark.asyncio
async def test_excluded_sources_never_sent_and_failure_is_explicit(monkeypatch):
    row = biography_rows([record()])[0]

    async def model(prompt):
        raise TimeoutError("local model unavailable")

    monkeypatch.setattr("agent_ui.management_interpretation.request_interpretation", model)
    assert await interpret_management([row], {}, FACILITY) is None
    assert (
        await interpret_management(
            [row], {row["id"]: EvidenceReview(status="excluded", reason="wrong person")}, FACILITY
        )
        is None
    )
    result = await interpret_management(
        [row], {row["id"]: EvidenceReview(status="confirmed")}, FACILITY
    )
    assert result.status == "unavailable" and result.content is None
    assert "Retry memo generation" in result.message


def test_valid_points_survive_invalid_citations_without_silent_coverage_loss():
    row = biography_rows([record()])[0]
    data = json.loads(response(row))
    data["gaps"] = [{**data["strengths"][0], "quote_id": "q999"}]
    result = validate_interpretation(json.dumps(data), [row])
    assert len(result.strengths) == 1 and result.gaps == []
    assert result.rejected_points == 1
    assert result.strengths[0].evidence_id == row["id"]


def test_topic_must_match_source_and_generated_career_claims_are_rejected():
    row = biography_rows([record()])[0]
    data = json.loads(response(row))
    data["strengths"][0]["topic"] = "leadership_transition"
    with pytest.raises(ValueError):
        validate_interpretation(json.dumps(data), [row])

    data = json.loads(response(row))
    data["strengths"][0]["text"] = "202 years of experience"
    with pytest.raises(ValueError):
        validate_interpretation(json.dumps(data), [row])


def test_bm_three_topic_mismatches_reanchor_to_explicit_same_person_experience():
    fixture = json.loads(
        (Path(__file__).parent / "fixtures/management_selection_bm.json").read_text(
            encoding="utf-8"
        )
    )
    result = validate_interpretation(json.dumps(fixture["selection"]), fixture["sources"])
    assert result.rejected_points == 0
    assert len(result.reanchored_selections) == 3
    assert [len(result.strengths), len(result.gaps), len(result.execution_risks)] == [3, 3, 3]
    sources = {r["id"]: r["excerpt"] for r in fixture["sources"]}
    for adjustment in result.reanchored_selections:
        assert adjustment.quotation in sources[adjustment.source_evidence_id]
        assert adjustment.replacement_quotation in sources[adjustment.source_evidence_id]
        assert adjustment.quotation != adjustment.replacement_quotation
    assert "Finance team" in result.reanchored_selections[0].replacement_quotation
    assert "retail" in result.reanchored_selections[1].replacement_quotation
    assert "Finance team" in result.reanchored_selections[2].replacement_quotation


def test_reanchoring_never_borrows_another_persons_experience_or_invents_quotes():
    sources = [
        dict(id="first", excerpt="The officer studied mathematics at a university."),
        dict(
            id="second", excerpt="Another officer held finance and controller roles for many years."
        ),
    ]
    data = dict(
        strengths=[dict(topic="financial_oversight", evidence_id="b1", quote_id="q0")],
        gaps=[],
        execution_risks=[],
    )
    with pytest.raises(ValueError):
        validate_interpretation(json.dumps(data), sources)
    data["strengths"][0].update(evidence_id="b2", quote_id="q999")
    with pytest.raises(ValueError):
        validate_interpretation(json.dumps(data), sources)
