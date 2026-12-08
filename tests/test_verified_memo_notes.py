from fixture_credit import assessment, bm_evidence

from agent_ui.credit_memo_inputs import EvidenceReview


def test_verified_lease_terms_reach_repayment_without_becoming_forecast_cash():
    row = dict(
        id="lease_note",
        kind="note",
        metric="lease_terms",
        scope="company",
        period="2026-03-28",
        url="https://example.com/accounts#page=84",
        excerpt="The Company has discretion over a future extension option.",
    )
    rows = bm_evidence() + [row]
    reviews = {r["id"]: EvidenceReview(status="confirmed") for r in rows}
    reviews[row["id"]] = EvidenceReview(
        status="confirmed", reason="An optional extension valuation is not a scheduled payment."
    )
    result = assessment(rows, reviews=reviews)
    for section in (result.campari.means, result.campari.repayment):
        evidence = next(e for e in section.evidence if e.evidence_id == row["id"])
        assert evidence.scope == "company"
        assert reviews[row["id"]].reason in evidence.summary
    assert result.recommendation == "Defer pending information"
    assert not any("DSCR" in c.metric for c in result.calculations)
    reviews[row["id"]] = EvidenceReview(status="excluded", reason="Unverified OCR")
    excluded = assessment(rows, reviews=reviews)
    assert all(e.evidence_id != row["id"] for e in excluded.campari.repayment.evidence)
