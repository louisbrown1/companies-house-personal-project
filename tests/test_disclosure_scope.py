"""Scope must follow the subject of each passage in the verified filing."""

import gzip
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from agent_ui.accounts_notes import disclosure_scope, extract_notes
from agent_ui.evidence_models import FilingDisclosure


@pytest.mark.parametrize("verified,expected", [(True, "company"), (False, None)])
def test_bm_source_pages_bind_both_passages(verified, expected):
    fixture = Path(__file__).parent / "fixtures/bm_disclosure_scope.json.gz"
    with gzip.open(fixture) as stream:
        doc = json.load(stream)
    doc["identity"]["verified"] = verified
    notes = extract_notes(doc, "2026-03-28", "2025-03-29", "B & M RETAIL LIMITED")
    margin = next(e for e in notes["excerpts"] if "seasonal ranges" in e["excerpt"])
    deposit = next(e for e in notes["excerpts"] if "matured in July" in e["excerpt"])
    assert (margin["page"], deposit["page"]) == (6, 87)
    for excerpt in (margin, deposit):
        fact = FilingDisclosure.model_validate(excerpt)
        assert fact.scope == expected
        if verified:
            assert fact.scope_evidence.issuer_header == "B&M Retail Limited"
    if verified:
        assert margin["scope_evidence"]["basis"] == "same_page_metric_definition"
        assert "run the company" in margin["scope_evidence"]["quotation"]
        assert deposit["scope_evidence"]["basis"] == "explicit_subject"
        assert "the company also held" in deposit["scope_evidence"]["quotation"]


@pytest.mark.parametrize(
    ("passage", "definition", "scope"),
    [
        ("The group held a short-term deposit.", "", "group"),
        ("Our operating margin fell.", "Operating margin is used to manage the group.", "group"),
        ("The company held a deposit while the group reported a loss.", "", None),
        ("Our operating margin fell.", "Trading margin is used to manage the company.", None),
        ("Our operating margin fell.", "Operating margin is not used to manage the company.", None),
        (
            "Our operating margin fell.",
            "Operating margin is used to manage the company and the group.",
            None,
        ),
        (
            "Our operating margin fell.",
            "Operating margin is used to manage the group. Operating margin is used to run the company.",
            None,
        ),
        ("The parent company held a deposit.", "", None),
        ("Demand fell and clearance volumes increased.", "", None),
    ],
)
def test_scope_is_passage_and_metric_specific(passage, definition, scope):
    result = disclosure_scope(passage, definition, "Example Retail Limited")
    assert result.get("scope") == scope
    assert bool(result.get("scope_evidence")) == bool(scope)
    assert disclosure_scope(passage, definition, None) == {}


def test_cannot_publish_scope_without_basis():
    with pytest.raises(ValidationError, match="source binding"):
        FilingDisclosure(
            topic="cash_comparability",
            page=12,
            excerpt="Funds matured.",
            attribution="Filed note",
            scope="group",
        )
