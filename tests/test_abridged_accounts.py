import gzip
import json
from copy import deepcopy
from pathlib import Path

from PIL import Image

from agent_ui import abridged_accounts, evidence_gap_planner, metric_coverage, table_interpretation
from agent_ui.currency_glyphs import same_glyph
from agent_ui.document_context import bind_document
from agent_ui.peer_models import PeerReport

ROOT = Path(__file__).parent / "fixtures" / "abridged"


def document():
    data = json.loads(gzip.decompress((ROOT / "hatchster-2025.json.gz").read_bytes()))
    data["registry_binding"] = dict(
        source="companies_house_filing_history", company_number="05698103", period="2025-04-30"
    )
    return bind_document(data, "HATCHSTER LIMITED", "05698103", "2025-04-30")


def test_abridged_scope_requires_verified_identity_cover_and_statutory_declaration():
    doc = document()
    assert abridged_accounts.company_scope(doc)
    renamed = deepcopy(doc)
    renamed["identity"]["company_name"] = "Other Example Limited"
    for page in renamed["pages"]:
        for box in page["boxes"]:
            box["text"] = box["text"].replace("HATCHSTER LIMITED", "Other Example Limited")
    assert abridged_accounts.company_scope(renamed)
    for box in renamed["pages"][3]["boxes"]:
        box["text"] = box["text"].replace("Other Example Limited", "OtherExampleLimited")
    assert abridged_accounts.company_scope(renamed)
    for change in ("identity", "cover", "declaration", "group"):
        bad = deepcopy(doc)
        if change == "identity":
            bad["identity"]["verified"] = False
        elif change in {"cover", "declaration"}:
            bad["pages"] = [p for p in bad["pages"] if p["page"] != (1 if change == "cover" else 4)]
        else:
            bad["pages"][2]["boxes"][1]["text"] = "Consolidated balance sheet"
        assert not abridged_accounts.company_scope(bad)


def test_not_filed_is_distinguished_from_missing_balance_figures_and_notes_are_cited():
    doc = document()
    notes = abridged_accounts.disclosures(doc, "2025-04-30")
    assert {n["topic"] for n in notes} >= {
        "income_statement",
        "director_loans",
        "employees",
        "revaluation_reserve",
    }
    assert next(n for n in notes if n["topic"] == "director_loans")["page"] == 11
    rows = metric_coverage.coverage({"period": "2025-04-30", "figures": {}}, doc, "05698103")
    assert next(r for r in rows if r.metric == "revenue").status == "statement_omitted"
    assert next(r for r in rows if r.metric == "current_assets").status == "unlocated"


def test_currency_shape_recovery_is_conservative_and_rejects_other_symbols():
    reference = Image.open(ROOT / "unit-2.png")
    assert same_glyph(Image.open(ROOT / "unit-0.png"), reference)
    # A less certain pound glyph remains unresolved, rather than relaxing the gate.
    assert not same_glyph(Image.open(ROOT / "unit-1.png"), reference)
    for path in ROOT.glob("negative-*.png"):
        assert not same_glyph(Image.open(path), reference), path.name


def test_whole_pound_source_cells_require_confident_units_and_do_not_map_reserves_to_profit():
    doc = document()
    page = next(p for p in doc["pages"] if p["page"] == 3)
    units = [b for b in page["boxes"] if 325 < b["box"][0][1] < 365]
    for unit in units:
        unit.update(text="£", score=0.99)
    tables = table_interpretation.build_tables(doc, ["2025-04-30", "2024-04-30"])
    table = next(t for t in tables if t["page"] == 3)
    column = table["columns"][0]
    row = next(r for r in table["rows"] if "Total current assets" in r["label"])
    proposal = {
        "columns": [
            dict(
                column_id=column["id"],
                period="2025-04-30",
                scope_id=column["scopes"][0]["id"],
                unit_id=column["units"][0]["id"],
                basis_ids=[],
            )
        ],
        "rows": [dict(row_id=row["id"], metric="current_assets")],
    }
    facts, _ = table_interpretation.validate_plan(proposal, table)
    fact = facts["company", "2025-04-30", "current_assets"]
    assert fact["scale"] == 1 and fact["value"] == "751870"
    assert not table_interpretation.metric_compatible("profit_after_tax", "Profit and loss account")


def test_borrower_gaps_exclude_omitted_income_and_have_source_bound_retry_memory():
    from agent_ui.planner_attempts import retry_basis

    doc = document()
    filing = dict(
        period="2025-04-30",
        sha256="a" * 64,
        url="https://example.org/filing.pdf",
        figures={},
        document_identity=doc["identity"],
    )
    filing["metric_coverage"] = [
        r.model_dump(mode="json") for r in metric_coverage.coverage(filing, doc, "05698103")
    ]
    accounts = {"filings": [filing]}
    peers = PeerReport(sector="trading", runbook_sha256="test", selection_mode="explicit")
    gaps = evidence_gap_planner.gaps_for(accounts, peers)
    assert any(g.metric == "current_assets" for g in gaps)
    assert not any(g.metric == "revenue" for g in gaps)
    basis = retry_basis("retry_figures", {}, accounts, peers, gaps)
    assert basis and basis.target_fingerprints
    filing["sha256"] = "b" * 64
    assert retry_basis("retry_figures", {}, accounts, peers, gaps).fingerprint != basis.fingerprint


def test_borrower_followup_preserves_accepted_cells_and_rejects_wrong_scope(monkeypatch):
    import asyncio

    from agent_ui import figure_followup, gap_actions

    doc = document()
    old = dict(
        value="10",
        scale=1,
        currency="GBP",
        scope="company",
        period="2025-04-30",
        page=3,
        excerpt="Cash 10",
    )
    filing = dict(
        period="2025-04-30",
        sha256="a" * 64,
        url="https://example.org/filing.pdf",
        figures={"cash": old.copy()},
        document_identity=doc["identity"],
    )
    accounts = {"filings": [filing]}
    peers = PeerReport(sector="trading", runbook_sha256="test", selection_mode="explicit")
    targets = [
        evidence_gap_planner.Gap(
            code="figure:test:" + metric,
            description="test",
            company_number="05698103",
            period="2025-04-30",
            scope="company",
            metric=metric,
        )
        for metric in ["current_assets", "current_liabilities", "cash"]
    ]

    async def load(*args):
        return Path("unused.pdf"), doc

    async def retry(path, candidate, *args, **kwargs):
        assert kwargs["targets"] == {("company", g.metric) for g in targets}
        candidate["figures"].update(
            cash={**old, "value": "999"},
            current_assets={**old, "value": "20"},
            current_liabilities={**old, "scope": "group", "value": "30"},
        )

    monkeypatch.setattr(gap_actions, "load_filing", load)
    monkeypatch.setattr(metric_coverage, "retry_coverage", retry)

    async def run():
        return await figure_followup.recover_figures(
            accounts, peers, None, "trading", targets, asyncio.get_running_loop().time() + 30
        )

    _, _, detail = asyncio.run(run())
    assert detail["new_evidence"] == 1
    assert filing["figures"]["cash"] == old
    assert filing["figures"]["current_assets"]["value"] == "20"
    assert "current_liabilities" not in filing["figures"]


def test_abridged_notes_pass_evidence_contract_without_invented_group_disclosures():
    from fixture_accounts import financial_filing

    from agent_ui.financial_health import add_financial_evidence
    from agent_ui.validation import EvidenceBundle

    doc = document()
    filing = financial_filing("2025-04-30", {})
    filing["document_identity"] = doc["identity"]
    filing["filing_disclosures"] = abridged_accounts.disclosures(doc, filing["period"])
    filing["abridged_scope_evidence"] = abridged_accounts.company_scope(doc)[0]["text"]
    bundle = EvidenceBundle(evidence=[], uncertainty=[])
    groups = {}
    add_financial_evidence(bundle, groups, {"filings": [filing], "gaps": []})
    notes = [e for e in bundle.evidence if e.claim == "accounts_note_disclosure"]
    assert len(notes) == 6
    assert all(e.typed_fact.scope == "company" for e in notes)
    assert len(groups["financial_notes"]) == 6


def test_abridged_creditor_deduction_supports_ratio_but_long_term_debt_does_not():
    from decimal import Decimal

    import pytest

    from agent_ui.peer_models import ratio_denominator

    label = "Creditors: amounts falling due within one year:"
    value = ratio_denominator(
        "current_liabilities", Decimal("-775052"), "(775,052)", label, label + " | (775,052)"
    )
    assert value == Decimal("775052")
    assert round(Decimal("751870") / value, 2) == Decimal("0.97")
    with pytest.raises(ValueError):
        ratio_denominator(
            "current_liabilities",
            Decimal("-775052"),
            "(775,052)",
            "Creditors: amounts falling due after more than one year:",
            "Creditors | (775,052)",
        )
