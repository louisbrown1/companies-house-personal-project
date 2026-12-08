"""Replay verified filing pages. Set LIVE_GEMMA_BENCHMARK=1 for the model/cache comparison."""

import asyncio
import os
from time import monotonic

import pytest
from fixture_accounts import CASES, extract, score, source

from agent_ui import filing_history, filing_reader
from agent_ui.metric_coverage import coverage, retry_statement_pages
from agent_ui.scoped_accounts import extract_scoped_figures
from agent_ui.table_interpretation import interpret_document

# Metric, reporting scope, literal value, printed scale, PDF page.


def test_source_exemption_does_not_mask_a_group_fact_or_a_conflict():
    doc = source("ms")
    filing = {
        "period": "2026-03-28",
        "description": "group",
        "extraction_conflicts": [["group", "2026-03-28", "total_assets"]],
    }
    records = coverage(filing, doc, "00214436", "2025-03-29")
    actual = {(r.scope, str(r.period), r.metric): r for r in records}
    assert actual["company", "2026-03-28", "revenue"].status == "statement_omitted"
    assert actual["company", "2026-03-28", "revenue"].page == 99
    assert actual["group", "2026-03-28", "revenue"].status == "unlocated"
    assert actual["company", "2025-03-29", "revenue"].status == "unlocated"
    assert actual["group", "2026-03-28", "total_assets"].status == "conflict"
    assert retry_statement_pages(doc, [actual["company", "2026-03-28", "current_liabilities"]]) == [
        96
    ]


@pytest.mark.parametrize("case", ["bm", "chetwood"])
def test_deterministic_filing_extraction(case):
    doc = source(case)
    assert score(case, extract(case, doc), doc)["correct"] == len(CASES[case][2])


@pytest.mark.skipif(os.getenv("LIVE_GEMMA_BENCHMARK") != "1", reason="requires local Gemma")
def test_fresh_and_cached_benchmark(tmp_path, monkeypatch):
    from dotenv import load_dotenv

    load_dotenv()
    monkeypatch.setenv("MODEL_PROVIDER", "gemma")
    monkeypatch.setenv("DOCUMENT_TABLE_PLAN_CACHE", "1")
    monkeypatch.setattr(filing_reader, "CACHE", tmp_path)
    results = []
    for mode in ["fresh", "warm"]:
        for case, (_, period, expected) in CASES.items():
            start = monotonic()
            doc = source(case)
            filing = extract(case, doc)
            audits = []
            if case in {"ms", "greggs"}:
                from agent_ui.hybrid_accounts import merge_facts

                readings = [doc]
                if "standard_pages" in doc:
                    readings.insert(0, {**doc, "pages": doc["standard_pages"]})
                for reading in readings:
                    facts, audit = asyncio.run(interpret_document(reading, [period]))
                    audits.extend(audit["tables"])
                    for scope, field in [("company", "figures"), ("group", "group_figures")]:
                        additions = {
                            metric: fact for (s, _, metric), fact in facts.items() if s == scope
                        }
                        filing[field], conflicts = merge_facts(filing[field], additions)
                        assert not conflicts
            counts = score(case, filing, doc)
            print(
                mode,
                case,
                counts,
                "seconds",
                round(monotonic() - start, 2),
                "tables",
                [a["status"] for a in audits],
                flush=True,
            )
            results.append(
                counts["correct"] == len(expected)
                and not counts["incorrect"]
                and not counts["wrong_withholding_reason"]
            )
            if mode == "warm" and audits:
                results.append(all(a["status"] == "cached" for a in audits))
    assert all(results)


def test_note_recovery_requires_explicit_scope_and_rejects_conflicting_totals():
    from agent_ui.metric_coverage import apply_revenue_notes

    def box(text, x, y):
        return {
            "text": text,
            "score": 1,
            "box": [[x, y], [x + 40, y], [x + 40, y + 12], [x, y + 12]],
        }

    filing = {"period": "2026-03-28", "description": "group"}
    # An omitted company income statement does not prohibit a separately published note.
    document = source("ms")
    records = [r for r in coverage(filing, document, "00214436") if r.metric == "revenue"]
    assert next(r for r in records if r.scope == "company").status == "statement_omitted"
    boxes = [
        box("Revenue", 10, 40),
        box("Company", 300, 70),
        box("Group", 440, 70),
        box("28 March 2026", 300, 95),
        box("28 March 2026", 440, 95),
        box("GBP000", 300, 120),
        box("GBP000", 440, 120),
        box("Total revenue", 10, 170),
        box("123", 300, 170),
        box("700", 440, 170),
    ]
    apply_revenue_notes(filing, [{"page": 8, "boxes": boxes}], records)
    assert filing["figures"]["revenue"]["value"] == "123"
    assert filing["group_figures"]["revenue"]["value"] == "700"
    assert filing["figures"]["revenue"]["scale"] == 1000
    assert filing["figures"]["revenue"]["page"] == 8
    assert all(
        r.status == "validated"
        for r in coverage(filing, document, "00214436")
        if r.metric == "revenue"
    )

    fresh = {"period": "2026-03-28", "description": "group"}
    apply_revenue_notes(
        fresh,
        [{"page": 8, "boxes": boxes}, {"page": 9, "boxes": [*boxes[:-1], box("701", 440, 170)]}],
        records,
    )
    assert "group_figures" not in fresh
    assert ["group", "2026-03-28", "revenue"] in fresh["extraction_conflicts"]
    assert fresh["figures"]["revenue"]["value"] == "123"
    ambiguous = {"period": "2026-03-28"}
    apply_revenue_notes(
        ambiguous,
        [{"page": 8, "boxes": [b for b in boxes if b["text"] not in {"Company", "Group"}]}],
        records,
    )
    assert "figures" not in ambiguous


def test_ms_related_party_sales_and_group_revenue_do_not_qualify_company_turnover():
    import gzip
    import json
    from pathlib import Path

    from agent_ui.metric_coverage import apply_revenue_notes
    from agent_ui.peer_comparison import sector_accounts_verified

    with gzip.open(
        Path(__file__).parent / "fixtures/ms_revenue_scope_notes.json.gz", "rt", encoding="utf-8"
    ) as stream:
        notes = json.load(stream)
    document = source("ms")
    assert notes["sha256"] == document["sha256"]
    texts = {p["page"]: " ".join(b["text"] for b in p["boxes"]) for p in notes["pages"]}
    assert "C22 RELATED PARTY TRANSACTIONS" in texts[133]
    assert "Trading sales" in texts[133] and "Company and its subsidiaries" in texts[133]
    assert "The Group tracks" in texts[135] and "Sales" in texts[135]

    def fact(value, scope, page):
        return dict(
            value=value,
            scope=scope,
            page=page,
            period="2026-03-28",
            currency="GBP",
            scale=1000000,
            excerpt=f"Validated {scope} figure: {value}",
        )

    filing = {
        "period": "2026-03-28",
        "figures": {"total_assets": fact("11032.9", "company", 96)},
        "group_figures": {"revenue": fact("14035.6", "group", 43)},
    }
    records = [r for r in coverage(filing, document, "00214436") if r.metric == "revenue"]
    apply_revenue_notes(filing, notes["pages"], records)
    assert "revenue" not in filing["figures"]
    assert filing["group_figures"]["revenue"]["value"] == "14035.6"
    assert not sector_accounts_verified({"filings": [filing]}, "retail", scope="company")
    statuses = {
        r.scope: r.status for r in coverage(filing, document, "00214436") if r.metric == "revenue"
    }
    assert statuses == {"company": "statement_omitted", "group": "validated"}


def test_valid_ratio_survives_missing_turnover_and_can_be_shown_standalone():
    from agent_ui.peer_comparison import (
        eligible_measurements,
        load_peer_runbook,
        measurements,
        render_peer_snapshot,
        standalone_ratio,
    )
    from agent_ui.peer_models import PeerIdentity

    identity = PeerIdentity(
        company_name="Marks and Spencer plc",
        company_number="00214436",
        sic_codes=[],
        registry_url="https://example.org/profile",
    )
    doc = source("ms")
    filing = {"period": "2026-03-28", "url": "https://example.org/filing", "figures": {}}
    for metric, value in [("current_assets", "1966.5"), ("current_liabilities", "4812.0")]:
        filing["figures"][metric] = dict(
            value=value,
            scale=1000000,
            page=96,
            scope="company",
            period=filing["period"],
            currency="GBP",
            excerpt=f"{metric} | {value}",
        )
    filing["metric_coverage"] = [
        r.model_dump(mode="json") for r in coverage(filing, doc, "00214436")
    ]
    accounts_data = {"filings": [filing]}
    policy = load_peer_runbook("retail")[0]
    values, _ = measurements("00214436", accounts_data, policy)
    admitted, gaps = eligible_measurements("00214436", accounts_data, policy)
    assert admitted == values and any(
        "turnover-based size matching unavailable" in gap for gap in gaps
    )
    text = " ".join(
        render_peer_snapshot(
            {
                "peer_report": {
                    "comparisons": [],
                    "candidates_considered": 1,
                    "standalone_measurements": [
                        standalone_ratio(m, identity, accounts_data).model_dump(mode="json")
                        for m in values
                    ],
                }
            }
        )
    )
    assert "Marks and Spencer plc" in text and "0.41x" in text and "p. 96" in text
    assert "Company turnover could not be validated" in text and "p. 99" in text


def test_filing_without_contents_indexes_company_policy_heading(monkeypatch, tmp_path):
    from agent_ui import document_navigation as nav

    doc = source("ms")
    monkeypatch.setattr(filing_reader, "CACHE", tmp_path)
    monkeypatch.setattr(
        nav,
        "read_pages",
        lambda path, document, pages, **kwargs: [
            p for p in document["pages"] if p["page"] in pages
        ],
    )
    index = nav.build_index(tmp_path / "unused.pdf", doc)
    assert any(
        s["start_page"] == 99 and "ACCOUNTING POLICIES" in s["title"] for s in index["sections"]
    )
    assert len(index["index_pages"]) <= nav.MAX_INDEX_PAGES


def test_conflicting_first_pass_cell_is_quarantined_at_its_own_scope():
    doc = source("chetwood")
    for box in doc["pages"][-1]["boxes"]:
        if box["text"] == "357,292":
            box["text"] = "357,293"
    conflicts = []
    company, _ = extract_scoped_figures(
        doc, "2025-03-31", "Chetwood Financial Limited", "company", conflicts
    )
    assert "cash" not in company
    assert ["company", "2025-03-31", "cash"] in conflicts
    assert ["group", "2025-03-31", "cash"] not in conflicts


def test_scope_specific_policy_is_read_even_if_model_only_selects_group_note():
    from agent_ui.metric_coverage import revenue_note_pages
    from agent_ui.page_selection import SelectionPlan

    index = {
        "page_count": 120,
        "sections": [
            {
                "section_id": "group_sales",
                "start_page": 42,
                "end_page": 48,
                "title": "Revenue",
                "scope_hint": "group",
            },
            {
                "section_id": "policies",
                "start_page": 88,
                "end_page": 90,
                "title": "C1 Accounting policies",
                "scope_hint": "company",
            },
        ],
    }
    plan = SelectionPlan(
        selections=[
            dict(
                field_id="company_revenue",
                section_ids=["group_sales"],
                reason="revenue",
                priority="high",
            )
        ],
        unresolved=[],
    )
    pages, decisions = revenue_note_pages(plan, index, {"company"})
    assert pages == [42, 43, 88]
    assert decisions[-1]["section_id"] == "policies"


@pytest.mark.parametrize("supported", [True, False])
def test_carrier_coverage_does_not_retry_retailer_metrics(supported):
    filing = {
        "period": "2025-12-31",
        "figures": {},
        "business_profile": {
            "status": "supported" if supported else "unresolved",
            "profile": "insurance_carrier",
        },
    }
    metrics = {r.metric for r in coverage(filing, {"pages": []}, "12345678")}
    assert {"total_assets", "profit_before_tax", "profit_after_tax"} <= metrics
    if supported:
        assert {"cash", "operating_cash_flow", "total_equity"} <= metrics
        assert not metrics & {
            "current_assets",
            "current_liabilities",
            "revenue",
            "operating_profit",
        }
    else:
        assert {"current_assets", "current_liabilities", "revenue", "operating_profit"} <= metrics


def test_insurer_history_reuses_only_complete_same_scope_comparatives():
    required = {"profit_before_tax", "total_assets", "total_equity", "cash", "operating_cash_flow"}
    filing = {
        "document_identity": {"verified": True},
        "comparatives": {
            metric: {"period": "2024-12-31", "scope": "company", "excerpt": metric, "page": 2}
            for metric in required
        },
    }
    assert filing_history.comparative_history_complete(filing, "2024-12-31", "insurance_carrier")
    assert not filing_history.comparative_history_complete(filing, "2024-12-31", "trading")
    filing["comparatives"]["cash"]["scope"] = "group"
    assert not filing_history.comparative_history_complete(
        filing, "2024-12-31", "insurance_carrier"
    )


def test_peer_snapshot_keeps_company_and_group_figures_separate():
    from agent_ui.peer_comparison import financial_snapshot, render_peer_snapshot
    from agent_ui.peer_models import PeerIdentity, PeerReport

    identity = PeerIdentity(
        company_name="Marks and Spencer plc",
        company_number="00214436",
        sic_codes=[],
        registry_url="https://example.org/company",
    )

    def fact(value, scope, page):
        return dict(
            value=value,
            scope=scope,
            page=page,
            period="2026-03-28",
            currency="GBP",
            scale=1000000,
            excerpt=f"Published amount {value}",
        )

    filing = dict(
        period="2026-03-28",
        url="https://example.org/accounts.pdf",
        figures={
            "current_assets": fact("1966.5", "company", 96),
            "current_liabilities": fact("4812.0", "company", 96),
        },
        group_figures={"revenue": fact("14035.6", "group", 43)},
    )
    snapshot = financial_snapshot(identity, {"filings": [filing]})
    report = PeerReport(sector="retail", runbook_sha256="test", financial_snapshots=[snapshot])
    text = "\n".join(render_peer_snapshot({"peer_report": report.model_dump(mode="json")}))
    assert "| Figure | Company only | Consolidated group |" in text
    assert "| Revenue | Not validated | 14,035.6 [p. 43]" in text
    assert "| Current assets | 1,966.5 [p. 96]" in text
    assert "#page=43" in text
    assert not report.comparisons and not report.peers
    # Wrong scope/period and conflicting duplicates must not become display facts.
    filing["figures"]["revenue"] = fact("14035.6", "group", 43)
    filing["group_figures"]["cash"] = {**fact("922.6", "group", 44), "period": "2025-03-29"}
    filing["extraction_conflicts"] = [["company", "2026-03-28", "current_assets"]]
    clean = financial_snapshot(identity, {"filings": [filing]})
    assert {(s.scope, s.field) for s in clean.sources} == {
        ("group", "revenue"),
        ("company", "current_liabilities"),
    }
    from copy import deepcopy

    other = deepcopy(filing)
    other["group_figures"]["revenue"]["value"] = "14000"
    clean = financial_snapshot(identity, {"filings": [filing, other]})
    assert all(s.field != "revenue" for s in clean.sources)


def test_peer_snapshot_survives_unsuccessful_planner_retry():
    from agent_ui.gap_actions import merge_peers
    from agent_ui.peer_models import PeerFinancialSnapshot, PeerReport

    snapshot = PeerFinancialSnapshot(
        company_name="Example", company_number="00214436", period="2026-03-28", sources=[]
    )
    old = PeerReport(sector="retail", runbook_sha256="test", financial_snapshots=[snapshot])
    new = PeerReport(sector="retail", runbook_sha256="test")
    assert merge_peers(old, new).financial_snapshots == [snapshot]
