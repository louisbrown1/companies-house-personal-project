import pytest
from fixture_credit import assessment, bm_evidence
from fixture_credit import biography_record as record
from pydantic import ValidationError

from agent_ui.management_biographies import biography_rows
from agent_ui.management_evidence import merge_management_rows


def test_biographies_on_shared_url_have_separate_ids_and_unconfirmed_borrower_roles():
    rows = biography_rows([record(), record("Sam Jones", "Chief Financial Officer"), record()])
    assert len(rows) == 2 and rows[0]["id"] != rows[1]["id"]
    assert all(r["scope"] == "scope unconfirmed" for r in rows)
    assert "Alex Smith" in rows[0]["excerpt"] and "Company-published" in rows[0]["excerpt"]
    result = assessment(bm_evidence() + rows)
    assert result.recommendation == "Defer pending information"
    assert "2 person-specific biographies" in result.campari.ability.conclusion
    assert all(
        e.scope == "scope unconfirmed"
        for e in result.campari.ability.evidence
        if e.evidence_id.startswith("management_bio_")
    )


def test_incomplete_biographies_are_not_promoted_and_updated_text_requires_review():
    with pytest.raises(ValidationError):
        biography_rows([{**record(), "excerpt": "Board menu"}])
    row = biography_rows([record()])[0]
    w = dict(
        rows=[row], revision=1, reviews={row["id"]: {"status": "confirmed"}}, draft={"text": "old"}
    )
    changed = {**row, "excerpt": row["excerpt"] + " Newly published role."}
    merged = merge_management_rows(w, [changed])
    assert merged["reviews"] == {} and merged["draft"] is None
