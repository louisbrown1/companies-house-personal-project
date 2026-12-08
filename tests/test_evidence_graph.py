from copy import deepcopy

import pytest
from fixture_credit import build, comparative, row

from agent_ui.credit_memo_inputs import EvidenceReview
from agent_ui.evidence_graph import EvidenceGraph, GraphNode
from agent_ui.financial_movements import explain_movements

URL = "https://find-and-update.company-information.service.gov.uk/company/01357507/filing-history/test/document"


def sources():
    current = row("now", "2026-03-28", 110)
    previous = comparative("prior", "2025-03-29", 100, "2026-03-28")
    generic = dict(
        id="generic",
        kind="management",
        metric="management_explanation",
        scope="company",
        period="2026-03-28",
        excerpt="Profit declined and management plans a recovery.",
    )
    sales = dict(
        generic,
        id="sales",
        excerpt="Revenue and sales increased with store openings, while like-for-like sales fell.",
    )
    data = [current, previous, generic, sales]
    for r in data:
        r.update(url=URL + "#page=1", page=1, source_pdf_sha256="a" * 64)
    reviews = {r["id"]: EvidenceReview(status="confirmed", reason=r["excerpt"]) for r in data}
    return data, reviews


def test_graph_ranks_relevant_reviewed_notes_and_round_trips_sqlite(tmp_path):
    rows, reviews = sources()
    path = tmp_path / "graph.db"
    history = explain_movements(build(rows), rows, reviews, graph_path=path)
    movement = history.series[0].movements[0]
    assert movement.explanation_ids[0] == "sales"
    with EvidenceGraph(path) as graph:
        found = graph.related(
            movement.graph_snapshot,
            ["now", "prior"],
            "company",
            "2026-03-28",
            URL,
            ("management_explanation",),
            ("sales",),
        )
        assert found[0].evidence_id == "sales"
        raw = graph.db.execute(
            "SELECT payload FROM nodes WHERE snapshot=? AND id=?", (movement.graph_snapshot, "now")
        ).fetchone()[0]
        assert GraphNode.model_validate_json(raw).payload["value"] == "110"


@pytest.mark.parametrize(
    "change",
    [
        {"scope": "group"},
        {"scope": "unconfirmed"},
        {"period": "2025-03-29"},
        {"source_pdf_sha256": "b" * 64},
        {"source_pdf_sha256": ""},
        {"url": URL.replace("01357507", "09740322") + "#page=1"},
        {"url": URL.replace("/test/", "/other/") + "#page=1"},
        {"url": URL + "#page=2"},
        {"company_number": "09740322"},
    ],
)
def test_graph_rejects_other_scopes_periods_documents_and_issuers(tmp_path, change):
    rows, reviews = sources()
    rows[2].update(change)
    rows[3].update(change)
    result = explain_movements(build(rows), rows, reviews, graph_path=tmp_path / "graph.db")
    assert not result.series[0].movements[0].explanation_ids
    assert not result.series[0].movements[0].related_disclosures


def test_exclusion_and_correction_create_new_snapshots_without_stale_links(tmp_path):
    rows, reviews = sources()
    with EvidenceGraph(tmp_path / "graph.db") as graph:
        old = graph.ingest(rows, reviews)
        reviews["sales"] = EvidenceReview(status="excluded", reason="Wrong interpretation")
        new = graph.ingest(rows, reviews)
        assert new != old
        found = graph.related(
            new, ["now", "prior"], "company", "2026-03-28", URL, ("management_explanation",)
        )
        assert {n.evidence_id for n in found} == {"generic"}
        changed = deepcopy(rows)
        changed[0]["value"] = "120"
        assert graph.ingest(changed, reviews) != new
        changed = deepcopy(rows)
        changed[3]["excerpt"] = "Updated evidence"
        assert graph.ingest(changed, reviews) != new


def test_unreviewed_context_does_not_become_reviewed_explanation(tmp_path):
    rows, reviews = sources()
    reviews.pop("sales")
    reviews.pop("generic")
    result = explain_movements(build(rows), rows, reviews, graph_path=tmp_path / "graph.db")
    movement = result.series[0].movements[0]
    assert not movement.explanation_ids
    assert movement.related_disclosures
    assert all(
        n.relationship == "related_context_not_causation" for n in movement.related_disclosures
    )
    assert "cause remains unestablished" in movement.explanations[0]


def test_snapshot_isolation_and_duplicate_ids(tmp_path):
    rows, reviews = sources()
    with EvidenceGraph(tmp_path / "graph.db") as graph:
        first = graph.ingest(rows, reviews)
        other = deepcopy(rows)
        for r in other:
            r["url"] = r["url"].replace("01357507", "09740322")
        second = graph.ingest(other, reviews)
        assert first != second
        assert not graph.related(
            second, ["now", "prior"], "company", "2026-03-28", URL, ("management_explanation",)
        )
        with pytest.raises(ValueError, match="Duplicate"):
            graph.ingest(rows + [rows[0]], reviews)


def test_graph_failure_does_not_stop_financial_report_or_fall_back_to_unbounded_notes(
    tmp_path, monkeypatch
):
    import sqlite3

    from agent_ui import financial_movements

    rows, reviews = sources()

    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError("database locked")

    monkeypatch.setattr(financial_movements, "EvidenceGraph", unavailable)
    result = explain_movements(build(rows), rows, reviews, graph_path=tmp_path / "graph.db")
    m = result.series[0].movements[0]
    assert m.absolute_change == 10000000
    assert not m.explanation_ids
    assert m.evidence_retrieval_status == "unavailable"


def test_repeated_enrichment_is_idempotent(tmp_path):
    rows, reviews = sources()
    first = explain_movements(build(rows), rows, reviews, graph_path=tmp_path / "graph.db")
    second = explain_movements(first, rows, reviews, graph_path=tmp_path / "graph.db")
    assert first == second


def test_legacy_hash_restoration_requires_matching_verified_filing():
    from agent_ui.evidence_graph_evaluation import restore_provenance

    rows, _ = sources()
    original = deepcopy(rows)
    rows[0].pop("source_pdf_sha256")
    filing = {
        "document_identity": {"verified": True, "company_number": "01357507"},
        "url": URL,
        "sha256": "a" * 64,
        "figures": {"revenue": original[0]},
    }
    restored, count = restore_provenance(rows, [filing])
    assert count == 1
    assert restored[0]["source_pdf_sha256"] == "a" * 64
    assert "source_pdf_sha256" not in rows[0]
    for key, value in [("value", "999"), ("scope", "group"), ("page", 9)]:
        bad = deepcopy(filing)
        bad["figures"]["revenue"][key] = value
        assert restore_provenance(rows, [bad])[1] == 0
    filing["document_identity"]["verified"] = False
    assert restore_provenance(rows, [filing])[1] == 0


@pytest.mark.parametrize("name", ["barclays", "bm"])
def test_saved_bank_and_retail_evidence_preserve_scope_and_values(tmp_path, name):
    import gzip
    import json
    from pathlib import Path

    from agent_ui.financial_history import build_financial_history

    cases = json.loads(
        gzip.decompress(
            (Path(__file__).parent / "fixtures/evidence_graph_cases.json.gz").read_bytes()
        )
    )
    case = next(c for c in cases if c["name"] == name)
    rows = case["rows"]
    reviews = {k: EvidenceReview.model_validate(v) for k, v in case["reviews"].items()}
    history = build_financial_history(rows, reviews)
    result = explain_movements(history, rows, reviews, graph_path=tmp_path / "graph.db")
    by_id = {r["id"]: r for r in rows}
    for old_series, series in zip(history.series, result.series, strict=True):
        for old, movement in zip(old_series.movements, series.movements, strict=True):
            assert old.absolute_change == movement.absolute_change
            for eid in movement.explanation_ids + [
                d.evidence_id for d in movement.related_disclosures
            ]:
                assert by_id[eid]["scope"] == series.scope
                assert by_id[eid]["period"] == str(movement.latest)
                assert by_id[eid]["url"].partition("#")[0] == movement.source_filing_url
    if name == "bm":
        revenue = next(s for s in result.series if s.metric == "revenue" and s.scope == "company")
        assert revenue.movements[-1].explanation_ids[0] == "ev_055"
        assert "Store openings" in revenue.movements[-1].explanations[0]
    else:
        assert not any(
            m.explanation_ids or m.related_disclosures for s in result.series for m in s.movements
        )
