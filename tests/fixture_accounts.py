"""Shared test builders; each call returns fresh mutable evidence."""

import gzip
import json
from decimal import Decimal
from pathlib import Path

from agent_ui.filing_statements import extract_figures
from agent_ui.financial_health import add_financial_evidence
from agent_ui.metric_coverage import coverage
from agent_ui.scoped_accounts import extract_scoped_figures
from agent_ui.validation import EvidenceBundle

FIXTURES = Path(__file__).parent / "fixtures"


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


def extract(case, doc):
    _, period, _ = CASES[case]
    filing = {"period": period, "figures": {}, "group_figures": {}}
    if case == "bm":
        filing["figures"], _ = extract_figures(doc, period, "B & M Retail Limited")
    elif case == "chetwood":
        for scope, key in [("company", "figures"), ("group", "group_figures")]:
            filing[key], _ = extract_scoped_figures(
                doc, period, "Chetwood Financial Limited", scope
            )
    return filing


def filing(period, filed, transaction="abc"):
    return {
        "category": "accounts",
        "date": filed,
        "description_values": {"made_up_date": period},
        "transaction_id": transaction,
        "description": "accounts-with-accounts-type-full",
        "links": {
            "document_metadata": "https://document-api.company-information.service.gov.uk/document/abc"
        },
    }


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


def financial_filing(period, values):
    return {
        "period": period,
        "filed": period,
        "description": "full",
        "url": "https://example.com/accounts",
        "figures": {
            key: {
                "value": str(value),
                "scale": 1000000,
                "currency": "GBP",
                "scope": "company",
                "period": period,
                "page": 1,
                "excerpt": key,
            }
            for key, value in values.items()
        },
    }


def analyse(new, old=None):
    bundle, groups = EvidenceBundle(evidence=[], uncertainty=[]), {}
    add_financial_evidence(bundle, groups, {"filings": [new] + ([old] if old else []), "gaps": []})
    observations = [
        e.structured_fact["financial_observation"]["observation"]
        for e in bundle.evidence
        if e.claim == "financial_observation"
    ]
    return "\n".join(observations), bundle
