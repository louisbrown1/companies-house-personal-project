"""Replay verified filing pages. Set LIVE_GEMMA_BENCHMARK=1 for the model/cache comparison."""

import asyncio
import gzip
import json
import os
from decimal import Decimal
from pathlib import Path
from time import monotonic

import pytest

from agent_ui import accounts
from agent_ui.metric_coverage import coverage, retry_statement_pages
from agent_ui.scoped_accounts import extract_scoped_figures
from agent_ui.table_interpretation import interpret_document

FIXTURES = Path(__file__).parent / "fixtures"
# Metric, reporting scope, literal value, printed scale, PDF page.
CASES = {
    "bm": (
        "01357507",
        "2026-03-28",
        [
            ("revenue", "company", 4624, 1000000, 56),
            ("current_assets", "company", 1040, 1000000, 57),
            ("current_liabilities", "company", -681, 1000000, 57),
        ],
    ),
    "greggs": (
        "00502851",
        "2025-12-27",
        [
            ("revenue", "group", "2151.2", 1000000, 130),
            ("total_assets", "group", "1484.0", 1000000, 131),
            ("total_equity", "group", "625.2", 1000000, 131),
            ("total_equity", "company", "623.7", 1000000, 131),
        ],
    ),
    "ms": (
        "00214436",
        "2026-03-28",
        [
            ("revenue", "group", "14035.6", 1000000, 43),
            ("current_assets", "company", "1966.5", 1000000, 96),
            ("current_liabilities", "company", "4812.0", 1000000, 96),
            ("total_assets", "company", "11032.9", 1000000, 96),
        ],
    ),
    "chetwood": (
        "09964966",
        "2025-03-31",
        [
            ("profit_before_tax", "company", 2760, 1000, 32),
            ("total_assets", "company", 4529104, 1000, 29),
            ("total_assets", "group", 4532547, 1000, 28),
        ],
    ),
}


def source(case):
    if case == "chetwood":
        return json.loads((FIXTURES / "chetwood_statements_2025.json").read_text())
    with gzip.open(FIXTURES / f"{case}_coverage.json.gz") as src:
        return json.load(src)


def score(case, filing, doc):
    number, period, expected = CASES[case]
    counts = dict(correct=0, incorrect=0, missing=0, wrong_withholding_reason=0)
    for metric, scope, value, scale, page in expected:
        fact = filing.get("group_figures" if scope == "group" else "figures", {}).get(metric)
        if fact is None:
            counts["missing"] += 1
        elif (
            Decimal(fact["value"]),
            fact["scale"],
            fact["page"],
            fact["scope"],
            fact["period"],
            fact["currency"],
        ) == (Decimal(value), scale, page, scope, period, "GBP"):
            counts["correct"] += 1
        else:
            counts["incorrect"] += 1
    if case == "ms":
        revenue = next(
            r
            for r in coverage(filing, doc, number)
            if r.scope == "company" and r.metric == "revenue"
        )
        counts["wrong_withholding_reason"] += int(
            (revenue.status, revenue.page) != ("statement_omitted", 99)
        )
        counts["incorrect"] += int("revenue" in filing["figures"])
    return counts


def extract(case, doc):
    _, period, _ = CASES[case]
    filing = {"period": period, "figures": {}, "group_figures": {}}
    if case == "bm":
        filing["figures"], _ = accounts.extract_figures(doc, period, "B & M Retail Limited")
    elif case == "chetwood":
        for scope, key in [("company", "figures"), ("group", "group_figures")]:
            filing[key], _ = extract_scoped_figures(
                doc, period, "Chetwood Financial Limited", scope
            )
    return filing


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
    monkeypatch.setattr(accounts, "CACHE", tmp_path)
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
    records = [r for r in coverage(filing, {"pages": []}, "00214436") if r.metric == "revenue"]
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


def test_standalone_ratio_can_be_displayed_without_admitting_peer():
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
    assert not admitted and any("p. 99" in gap for gap in gaps)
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
    monkeypatch.setattr(accounts, "CACHE", tmp_path)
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
