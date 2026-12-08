from fixture_credit import FACILITY, assessment, bm_evidence

from agent_ui.campari import CampariReview, render_campari
from agent_ui.credit_memo_inputs import EvidenceReview


def test_ability_and_means_show_validated_historical_findings_not_approval():
    result = assessment()
    for area in ("ability", "means"):
        section = getattr(result.campari, area)
        coverage = section.financial_coverage
        assert coverage.evidenced_findings
        assert all(f.evidence_ids for f in coverage.evidenced_findings)
        assert coverage.unchecked
        assert coverage.judgement_status == "pending"
        assert coverage.partial_conclusion == section.conclusion
        assert section.status != "supported"
    assert "operating" in result.campari.ability.conclusion.lower()
    assert "1.53×" in result.campari.means.conclusion
    assert "not cash available" in result.campari.means.conclusion
    assert result.recommendation == "Defer pending information"
    text = "\n".join(render_campari(result.campari))
    assert "Assessment:" in text and "Evidence IDs (reading order):" in text


def test_excluded_financials_do_not_create_positive_partial_conclusion():
    rows = bm_evidence()
    reviews = {r["id"]: EvidenceReview(status="excluded", reason="Not reviewed") for r in rows}
    result = assessment(rows, reviews=reviews)
    for area in ("ability", "means"):
        coverage = getattr(result.campari, area).financial_coverage
        assert not coverage.evidenced_findings
        assert "No unambiguous reviewed borrower financial finding" in coverage.partial_conclusion
    assert "1.53" not in result.campari.means.conclusion


def test_group_and_stale_note_interpretations_stay_out_of_borrower_conclusion():
    for scope, period in (("group", "2026-03-28"), ("company", "2020-03-28")):
        note = dict(
            id="funding",
            kind="note",
            metric="group_funding_terms",
            scope=scope,
            period=period,
            url="https://example.com/filing",
            excerpt="Intergroup funding is shown in receivables.",
        )
        rows = bm_evidence() + [note]
        reviews = {r["id"]: EvidenceReview(status="confirmed") for r in rows}
        reviews["funding"] = EvidenceReview(
            status="confirmed", reason="Do not assume funds are available now."
        )
        means = assessment(rows, reviews=reviews).campari.means
        assert any("funding" in f.evidence_ids for f in means.financial_coverage.evidenced_findings)
        assert "Reviewed note interpretation" not in means.conclusion


def test_current_company_note_interpretation_is_cited_without_changing_calculations():
    rows = bm_evidence()
    period = max(r["period"] for r in rows if not r.get("kind") and r["scope"] == "company")
    note = dict(
        id="funding",
        kind="note",
        metric="group_funding_terms",
        scope="company",
        period=period,
        url="https://example.com/filing",
        excerpt="Intergroup funding is classified as a non-current receivable.",
    )
    rows += [note]
    reviews = {r["id"]: EvidenceReview(status="confirmed") for r in rows}
    reviews["funding"] = EvidenceReview(
        status="confirmed", reason="This receivable is not evidenced as near-term repayment cash."
    )
    result = assessment(rows, reviews=reviews)
    assert "near-term repayment cash. [funding]" in result.campari.means.conclusion
    assert result.calculations == assessment().calculations


def test_recorded_ability_and_means_judgements_do_not_override_repayment():
    review = CampariReview(
        status="supported",
        rationale="Synthetic assessed judgement",
        source_reference="Analyst file",
        reviewed=True,
    )
    facility = FACILITY.model_copy(update={"campari_reviews": {"ability": review, "means": review}})
    result = assessment(facility=facility)
    for area in ("ability", "means"):
        coverage = getattr(result.campari, area).financial_coverage
        assert coverage.judgement_status == "recorded"
        assert "Synthetic assessed judgement" in coverage.analyst_judgement
        assert coverage.unchecked
    assert result.recommendation == "Defer pending information"


def test_verified_cash_comparison_resolves_only_historical_comparability():
    rows = bm_evidence()
    period = max(r["period"] for r in rows if not r.get("kind") and r["scope"] == "company")
    note = dict(
        id="cash_note",
        kind="note",
        metric="cash_comparability",
        scope="company",
        period=period,
        url="https://example.com/accounts",
        excerpt="The prior deposit matured during the current reporting period.",
        source_verification={"method": "visual_pdf_review"},
    )
    rows.append(note)
    reviews = {r["id"]: EvidenceReview(status="confirmed") for r in rows}
    reviews["cash_note"] = EvidenceReview(
        status="confirmed", reason="Do not add the matured deposit to year-end cash."
    )
    result = assessment(rows, reviews=reviews)
    unchecked = result.campari.means.financial_coverage.unchecked
    assert unchecked and not any(q.startswith("Comparability:") for q in unchecked)
    assert result.recommendation == "Defer pending information"
    note["scope"] = "group"
    assert any(
        q.startswith("Comparability:")
        for q in assessment(rows, reviews=reviews).campari.means.financial_coverage.unchecked
    )
