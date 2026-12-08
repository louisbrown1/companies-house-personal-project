from copy import deepcopy

import pytest

from agent_ui.verified_notes import carry_verified_notes, verification_addendum

URL = "https://find-and-update.company-information.service.gov.uk/company/12345678/filing-history/abc/document?format=pdf&download=0"
SHA = "a" * 64


def fixture():
    row = dict(
        id="new_id",
        kind="note",
        metric="lease_terms",
        url=URL + "#page=5",
        page=5,
        period="2026-03-28",
        scope="scope unconfirmed",
        excerpt="Uncertain lease text from the filing.",
    )
    record = dict(
        document_url=URL,
        pdf_sha256=SHA,
        pdf_cache_name="b" * 64 + ".pdf",
        page=5,
        period="2026-03-28",
        kind="note",
        metric="lease_terms",
        original_excerpt=row["excerpt"],
        original_scope=row["scope"],
        excerpt="The Company has an optional lease extension.",
        scope="company",
        scope_basis="Company identified explicitly on this page.",
        interpretation="Optional extension is not an immediate cash payment.",
        reviewed_on="2026-11-21",
    )
    workspace = dict(
        rows=[row],
        revision=2,
        reviews={"new_id": {"status": "confirmed"}},
        draft={"text": "stale"},
        facility={"campari_reviews": {"means": {"reviewed": True}}},
    )
    return workspace, record


def test_exact_filing_match_carries_correction_across_ids_and_invalidates_draft():
    workspace, record = fixture()
    result = carry_verified_notes(workspace, [record], {URL: SHA})
    assert result["rows"][0]["id"] == "new_id"
    assert result["rows"][0]["excerpt"] == record["excerpt"]
    assert result["reviews"]["new_id"]["reason"] == record["interpretation"]
    assert result["revision"] == 3 and result["draft"] is None
    assert not result["facility"]["campari_reviews"]["means"]["reviewed"]
    assert workspace["draft"] is not None
    assert carry_verified_notes(result, [record], {URL: SHA}) == result
    rendered = verification_addendum(record["original_excerpt"], result)
    assert record["original_excerpt"] not in rendered
    assert record["excerpt"] in rendered and record["interpretation"] in rendered


@pytest.mark.parametrize(
    "field,value",
    [
        ("page", 6),
        ("period", "2025-03-28"),
        ("metric", "group_funding_terms"),
        ("excerpt", "New source wording requires a new review."),
        ("scope", "group"),
        ("url", URL.replace("12345678", "87654321") + "#page=5"),
    ],
)
def test_changed_source_is_never_matched_by_positional_id(field, value):
    workspace, record = fixture()
    workspace["rows"][0][field] = value
    result = carry_verified_notes(workspace, [record], {URL: SHA})
    assert result["rows"] == workspace["rows"] and result["draft"] == workspace["draft"]
    assert not result["verification_carry_forward"]["applied"]


def test_hash_ambiguity_and_explicit_review_prevent_silent_overwrite():
    workspace, record = fixture()
    assert not carry_verified_notes(workspace, [record], {URL: "c" * 64})[
        "verification_carry_forward"
    ]["applied"]
    duplicate = deepcopy(workspace)
    duplicate["rows"].append({**duplicate["rows"][0], "id": "another_id"})
    assert not carry_verified_notes(duplicate, [record], {URL: SHA})["verification_carry_forward"][
        "applied"
    ]
    for review in (
        {"status": "excluded", "reason": "Do not use"},
        {"status": "confirmed", "reason": "Different reviewed interpretation"},
    ):
        workspace["reviews"]["new_id"] = review
        result = carry_verified_notes(workspace, [record], {URL: SHA})
        assert result["reviews"] == workspace["reviews"]
        assert not result["verification_carry_forward"]["applied"]


def test_new_verified_note_requires_same_document_period_and_hash():
    workspace, record = fixture()
    record.update(original_excerpt=None, original_scope=None, metric="borrower_management_roles")
    result = carry_verified_notes(workspace, [record], {URL: SHA})
    assert len(result["rows"]) == 2
    assert result["rows"][1]["source_pdf_sha256"] == SHA
    assert carry_verified_notes(result, [record], {URL: SHA}) == result


def test_saved_register_requires_current_hash_and_matching_cached_bytes(tmp_path, monkeypatch):
    import hashlib
    import json

    from agent_ui import verified_notes

    workspace, record = fixture()
    pdf = tmp_path / ".data/accounts" / record["pdf_cache_name"]
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(b"original filing bytes")
    record["pdf_sha256"] = hashlib.sha256(pdf.read_bytes()).hexdigest()
    register = tmp_path / "register.json"
    register.write_text(json.dumps([record]), encoding="utf-8")
    monkeypatch.setattr(verified_notes, "ROOT", tmp_path)
    monkeypatch.setattr(verified_notes, "REGISTER", register)
    assert not verified_notes.apply_saved_verified_notes(workspace)["verification_carry_forward"][
        "applied"
    ]
    workspace["rows"][0]["source_pdf_sha256"] = record["pdf_sha256"]
    assert (
        len(
            verified_notes.apply_saved_verified_notes(workspace)["verification_carry_forward"][
                "applied"
            ]
        )
        == 1
    )
    pdf.write_bytes(b"replaced filing bytes")
    assert not verified_notes.apply_saved_verified_notes(workspace)["verification_carry_forward"][
        "applied"
    ]


def test_visual_scope_review_renders_in_memo_without_ocr_header(monkeypatch):
    import asyncio

    from fixture_credit import COMPANY, FACILITY, bm_evidence

    from agent_ui.credit_memo import draft_memo
    from agent_ui.credit_memo_inputs import EvidenceReview

    monkeypatch.setenv("MODEL_PROVIDER", "gemini")
    workspace, record = fixture()
    workspace = carry_verified_notes(workspace, [record], {URL: SHA})
    rows = bm_evidence() + workspace["rows"]
    reviews = {r["id"]: EvidenceReview(status="confirmed") for r in rows}
    reviews["new_id"] = EvidenceReview.model_validate(workspace["reviews"]["new_id"])
    draft = asyncio.run(draft_memo(COMPANY, FACILITY, rows, reviews, ""))
    assert record["scope_basis"] in draft["text"]
    assert record["interpretation"] in draft["text"]
    assert draft["assessment"]["recommendation"] == "Defer pending information"
