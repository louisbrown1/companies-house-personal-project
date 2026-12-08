"""Replay real OCR and an overflow fixture on local Gemma with empty model caches.

Set PYTHONPATH to the agent directory for the revision being measured. Run
python tests/benchmark_okf.py from the project root. No filing download is required.
"""

import argparse
import asyncio
import inspect
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from dotenv import load_dotenv
from fixture_accounts import extract, score, source
from fixture_documents import investec_document as document
from okf_overflow_fixture import overflow_document

from agent_ui import filing_reader
from agent_ui import hybrid_accounts as hybrid
from agent_ui.table_interpretation import interpret_document

INVESTEC_EXPECTED = {
    ("group", "profit_before_tax"): "439641",
    ("group", "profit_after_tax"): "353551",
    ("group", "net_interest_income"): "733205",
    ("group", "interest_income"): "1735860",
    ("group", "effective_interest_income"): "1636947",
    ("company", "customer_loans"): "13683100",
    ("company", "customer_deposits"): "20496140",
    ("company", "cash"): "3716428",
    ("company", "operating_cash_flow"): "-681789",
}


async def retailer():
    doc = source("ms")
    filing = extract("ms", doc)
    statuses = []
    for reading in [{**doc, "pages": doc["standard_pages"]}, doc]:
        facts, audit = await interpret_document(reading, [filing["period"]])
        statuses.extend(t["status"] for t in audit["tables"])
        for scope, field in [("company", "figures"), ("group", "group_figures")]:
            additions = {metric: fact for (s, _, metric), fact in facts.items() if s == scope}
            filing[field], conflicts = hybrid.merge_facts(filing[field], additions)
            if conflicts:
                raise ValueError(f"Conflicting source facts for {conflicts}")
    return {**score("ms", filing, doc), "tables": statuses}


async def bank(doc):
    period = "2026-03-31"
    args = (
        ({"period": period, "banking": True}, "2025-03-31")
        if "filing" in inspect.signature(hybrid.extract_hybrid).parameters
        else ()
    )
    facts, audit = await hybrid.extract_hybrid(doc, "bank", *args)
    correct = incorrect = missing = 0
    checks = {}
    for (scope, metric), value in INVESTEC_EXPECTED.items():
        fact = facts.get((scope, period, metric))
        checks[f"{scope}.{metric}"] = (
            {key: fact[key] for key in ("value", "scale", "currency", "page", "source_row")}
            if fact
            else None
        )
        if fact is None:
            missing += 1
        elif (fact["value"], fact["scale"], fact["currency"]) == (value, 1000, "GBP"):
            correct += 1
        else:
            incorrect += 1
    selection = audit.get("row_selection", {})
    return {
        "correct": correct,
        "incorrect": incorrect,
        "missing": missing,
        "checks": checks,
        "unmapped": selection.get("unmapped", {}),
        "ambiguous": audit["model_candidate_rows"],
        "offered": len(selection["offered"])
        if selection
        else min(24, audit["model_candidate_rows"]),
        "status": audit["model_status"],
        "conflicts": len(audit["conflicts"]),
    }


async def run(version):
    with TemporaryDirectory(prefix="okf-benchmark-") as cache:
        filing_reader.CACHE = hybrid.CACHE = Path(cache)
        for case in ("ms", "investec", "overflow"):
            start = monotonic()
            if case == "ms":
                result = await retailer()
            else:
                result = await bank(document() if case == "investec" else overflow_document())
            print(
                json.dumps(
                    {
                        "version": version,
                        "case": case,
                        "seconds": round(monotonic() - start, 2),
                        **result,
                    }
                ),
                flush=True,
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", default="working-tree", help="Label for the measured code")
    load_dotenv(".env")
    os.environ["MODEL_PROVIDER"] = "gemma"
    os.environ["DOCUMENT_TABLE_PLAN_CACHE"] = "1"
    asyncio.run(run(parser.parse_args().version))
