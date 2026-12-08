import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_ui.banking_notes import banking_disclosure_scope
from agent_ui.credit_memo_inputs import EvidenceReview
from agent_ui.credit_report import build_credit_report
from agent_ui.evidence_models import Disclosure
from agent_ui.financial_history import build_financial_history
from agent_ui.financial_movements import explain_movements
from agent_ui.verified_notes import carry_verified_notes

ROWS = json.loads((Path(__file__).parent / "fixtures/barclays_note_scope.json").read_text())


def test_barclays_nine_source_passages():
    """Visually checked PDF pages 82, 158, 277, 279 and 283, 2025 accounts."""
    explicit = {"ev_154", "ev_156", "ev_160", "ev_162", "ev_164"}
    assert len(ROWS) == 9
    for row in ROWS:
        result = banking_disclosure_scope(row["excerpt"], "BARCLAYS BANK UK PLC")
        if row["id"] in explicit:
            assert result["scope"] == "group"
            assert result["scope_evidence"]["quotation"] == row["excerpt"]
            fact = Disclosure(
                topic=row["metric"],
                period=row["period"],
                page=row["page"],
                excerpt=row["excerpt"],
                basis="Filed disclosure",
                **result,
            )
            assert fact.model_dump()["scope_evidence"] == result["scope_evidence"]
        else:
            assert result == {}  # Context review or mixed scope; never infer from footer.


@pytest.mark.parametrize("name", ["EXAMPLE BANK PLC", "OTHER FINANCIAL LIMITED"])
def test_generic_issuer_group_and_counterparty_boundaries(name):
    stem = name.rsplit(" ", 1)[0]
    assert (
        banking_disclosure_scope(f"The {stem} Group uses securitisation as financing.", name)[
            "scope"
        ]
        == "group"
    )
    for text in [
        "The Wider Parent Group uses securitisation as financing.",
        f"The company lends to the {stem} Group.",
        f"The {stem} Group uses securitisation; the company does not.",
        f"Transactions between {name} and subsidiaries are eliminated in the {stem} Group.",
        f"The {stem} Group uses securitisation alongside the Wider Parent Group.",
        "There were no material related party transactions with associates during the year.",
    ]:
        assert banking_disclosure_scope(text, name) == {}


def test_barclays_reviewed_context_requires_exact_document_and_preserves_mixed_scope():
    records = json.loads(
        (Path(__file__).parent / "fixtures/barclays_verified_note_scope.json").read_text(
            encoding="utf-8"
        )
    )
    rows = deepcopy(ROWS)
    for row in rows:
        row.update(banking_disclosure_scope(row["excerpt"], "BARCLAYS BANK UK PLC"))
    workspace = {"rows": rows, "reviews": {}, "revision": 0}
    url, sha = records[0]["document_url"], records[0]["pdf_sha256"]
    result = carry_verified_notes(workspace, records, {url: sha})
    assert len(result["reviews"]) == 7
    for row in result["rows"]:
        if row["id"] in {"ev_166", "ev_168"}:
            assert row["scope"].startswith("as stated")
            assert row["id"] not in result["reviews"]
        else:
            assert row["scope"] == "group"
            assert row["scope_evidence"]["basis"] == "visual_page_review"
    negative = next(r for r in result["rows"] if r["id"] == "ev_170")
    assert "associates, joint ventures or pension funds" in negative["excerpt"]
    assert "does not cover parent" in result["reviews"]["ev_170"]["reason"]
    assert carry_verified_notes(workspace, records, {url: "0" * 64})["reviews"] == {}


def test_verified_group_notes_improve_context_without_explaining_company_movements(tmp_path):
    fixtures = Path(__file__).parent / "fixtures"
    records = json.loads(
        (fixtures / "barclays_verified_note_scope.json").read_text(encoding="utf-8")
    )
    rows = json.loads((fixtures / "barclays_note_scope_figures.json").read_text()) + deepcopy(ROWS)
    for row in rows:
        if row.get("kind"):
            row.update(banking_disclosure_scope(row["excerpt"], "BARCLAYS BANK UK PLC"))
    workspace = carry_verified_notes(
        {"rows": rows, "reviews": {}, "revision": 0},
        records,
        {records[0]["document_url"]: records[0]["pdf_sha256"]},
    )
    reviews = {
        r["id"]: EvidenceReview.model_validate(
            workspace["reviews"].get(r["id"], {"status": "confirmed"})
        )
        for r in workspace["rows"]
        if not r.get("kind") or r["id"] in workspace["reviews"]
    }
    history = explain_movements(
        build_financial_history(workspace["rows"], reviews),
        workspace["rows"],
        reviews,
        graph_path=tmp_path / "graph.db",
    )
    links = []
    for series in history.series:
        for movement in series.movements:
            assert not movement.explanation_ids  # Policies do not establish movement causes.
            assert any("cause remains unestablished" in text for text in movement.explanations)
            if series.scope == "company":
                assert not movement.related_disclosures
            else:
                links.extend(movement.related_disclosures)
    assert links and all(r.scope == "group" for r in links)
    report = build_credit_report(
        SimpleNamespace(summary="Historical review", findings=[], required_information=[]),
        history,
        None,
    )
    assert any(
        "Reviewed context (not an established cause)" in p.text for p in report.group_movements
    )
    assert any("Operating cash flow" in p.title for p in report.group_movements)
    assert all("Reviewed context" not in p.text for p in report.movements)
