from fixture_credit import build, comparative, row

from agent_ui.credit_memo_inputs import EvidenceReview
from agent_ui.financial_movements import explain_movements


def test_explanations_require_review_scope_period_and_topic_and_keep_attribution():
    rows = [
        row("a", "2025-03-29", 100),
        row("b", "2026-03-28", 110),
        comparative("p", "2025-03-29", 100, "2026-03-28"),
    ]
    for eid, scope, period, status in [
        ("valid", "company", "2026-03-28", "confirmed"),
        ("group", "group", "2026-03-28", "confirmed"),
        ("stale", "company", "2025-03-29", "confirmed"),
        ("excluded", "company", "2026-03-28", "excluded"),
    ]:
        rows.append(
            dict(
                id=eid,
                kind="management",
                metric="management_explanation",
                scope=scope,
                period=period,
                excerpt="raw source",
            )
        )
    reviews = {
        r["id"]: EvidenceReview(
            status="excluded" if r["id"] == "excluded" else "confirmed",
            reason="Interpretation " + r["id"],
        )
        for r in rows
    }
    for r in rows:
        r.update(
            url="https://find-and-update.company-information.service.gov.uk/company/01357507/filing-history/test/document#page=1",
            page=1,
            source_pdf_sha256="a" * 64,
        )
    history = build(rows)
    result = explain_movements(history, rows, reviews)
    m = result.series[0].movements[0]
    assert m.explanation_ids == ["valid"]
    assert m.explanations == [
        "Management explanation (reviewed, not independently corroborated): Interpretation valid"
    ]
    assert not history.series[0].movements[0].explanations
    reviews["valid"] = EvidenceReview(status="excluded", reason="Withdrawn")
    m = explain_movements(history, rows, reviews).series[0].movements[0]
    assert not m.explanation_ids
    assert "cause remains unestablished" in m.explanations[0]
