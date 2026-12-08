import pytest
from fixture_credit import COMPANY, FACILITY, assessment, bm_evidence, row

from agent_ui.campari import AREAS, render_campari
from agent_ui.credit_memo_inputs import EvidenceReview


@pytest.mark.parametrize("variant", ["company", "group", "unreviewed", "excluded", "invalid"])
def test_bank_means_introduction_matches_validated_reviewed_company_metrics(variant):
    from agent_ui.campari_writeup import include_sector_findings
    from agent_ui.credit_knowledge import build_knowledge
    from agent_ui.credit_memo_evidence import reviewed_facts
    from agent_ui.memo_context import MemoContext, apply_sections, build_packages, default_selection

    rows = []
    for metric, value in [("total_equity", 20152), ("total_assets", 303118)]:
        item = row(metric, "2025-12-31", value)
        item.update(metric=metric, scope="group" if variant == "group" else "company")
        if variant == "invalid" and metric == "total_assets":
            item["value"] = "0"
        rows.append(item)
    reviews = (
        {
            r["id"]: EvidenceReview(
                status="excluded" if variant == "excluded" else "confirmed", reason="Test review"
            )
            for r in rows
        }
        if variant != "unreviewed"
        else {}
    )
    result = assessment(rows, reviews=reviews)
    result.knowledge = build_knowledge(COMPANY, reviewed_facts(rows, reviews), rows, reviews)
    before = result.recommendation
    include_sector_findings(result)
    packages = build_packages(COMPANY, FACILITY, result, rows, reviews)
    apply_sections(
        result,
        MemoContext(
            packages=packages,
            selections={p.section: default_selection(p) for p in packages},
        ),
    )
    intro = result.campari.means.writeup.paragraphs[0]
    if variant == "company":
        assert "Reviewed company equity to assets was 6.65 percent at 2025-12-31" in intro.text
        assert "No reviewed borrower financial finding" not in intro.text
        assert set(intro.evidence_ids) == {"total_equity", "total_assets"}
        assert "not regulatory capital or liquid resources" in intro.text
    else:
        assert "Reviewed company equity to assets" not in intro.text
    assert "Year-end resources do not establish cash available at peak borrowing" in intro.text
    assert result.recommendation == before == "Defer pending information"


def test_writeup_cites_only_used_sources_in_order_without_reprinting_excerpts():
    rows = bm_evidence()
    period = max(r["period"] for r in rows if r["scope"] == "company")
    rows.append(
        dict(
            id="ev_note",
            kind="note",
            metric="cash_comparability",
            scope="company",
            period=period,
            url="https://example.com/source",
            excerpt="RAW EXCERPT SHOULD REMAIN IN EVIDENCE REVIEW",
        )
    )
    reviews = {r["id"]: EvidenceReview(status="confirmed") for r in rows}
    reviews["ev_note"] = EvidenceReview(
        status="confirmed",
        reason="The historical deposit was released; it is not additional current cash.",
    )
    result = assessment(rows, reviews=reviews)
    writeup = result.campari.means.writeup
    assert "ev_note" in writeup.evidence_ids
    assert writeup.evidence_ids == list(
        dict.fromkeys(e for p in writeup.paragraphs for e in p.evidence_ids)
    )
    text = "\n".join(render_campari(result.campari))
    assert "RAW EXCERPT" not in text and "https://example.com/source" not in text
    assert reviews["ev_note"].reason in text
    assert result.recommendation == "Defer pending information"
    for area in AREAS:
        section = getattr(result.campari, area)
        assert all(
            gap in " ".join(p.text for p in section.writeup.paragraphs)
            for gap in section.missing_information
        )


def test_group_stale_and_excluded_interpretations_cannot_become_borrower_narrative():
    for scope, period, status in [
        ("group", "2026-03-28", "confirmed"),
        ("company", "2020-03-28", "confirmed"),
        ("company", "2026-03-28", "excluded"),
    ]:
        rows = bm_evidence() + [
            dict(
                id="ev_note",
                kind="note",
                metric="cash_comparability",
                scope=scope,
                period=period,
                url="https://example.com",
                excerpt="Dated deposit disclosure",
            )
        ]
        reviews = {r["id"]: EvidenceReview(status="confirmed") for r in rows}
        reviews["ev_note"] = EvidenceReview(
            status=status, reason="DO NOT PROMOTE THIS INTERPRETATION"
        )
        writeup = assessment(rows, reviews=reviews).campari.means.writeup
        assert "ev_note" not in writeup.evidence_ids
        assert all("DO NOT PROMOTE" not in p.text for p in writeup.paragraphs)


def test_no_evidence_does_not_produce_positive_narrative_or_fabricated_ids():
    result = assessment([], reviews={})
    for area in AREAS:
        assert not getattr(result.campari, area).writeup.evidence_ids
    assert (
        "No reviewed borrower financial finding"
        in result.campari.ability.writeup.paragraphs[0].text
    )
    assert result.recommendation == "Defer pending information"


def test_plain_ownership_bands_keep_boundaries_and_source_codes_unchanged():
    from agent_ui.campari_writeup import plain

    source = "ownership-of-shares-25-to-50-percent; voting-rights-50-to-75-percent; ownership-of-shares-75-to-100-percent"
    text = plain(source)
    assert "more than 25% but no more than 50%" in text
    assert "more than 50% but less than 75%" in text
    assert "75% or more" in text
    assert source.startswith("ownership-of-shares-25-to-50-percent")
