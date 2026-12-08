"""Replay saved report evidence to compare topic lookup with SQLite graph retrieval.

uv run python -m agent.agent_ui.evidence_graph_evaluation --case name=path.json --output output/graph-comparison
No filings are downloaded, no model is called and no GUI review is changed.
"""

import argparse
import json
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from time import perf_counter

from .credit_memo_inputs import EvidenceReview
from .financial_history import build_financial_history
from .financial_movements import explain_movements


def restore_provenance(rows, filings):
    """Legacy history rows: restore hashes only from matching verified saved extraction."""
    rows = deepcopy(rows)
    restored = 0
    for row in rows:
        if row.get("source_pdf_sha256") or row.get("kind"):
            continue
        for filing in filings:
            identity = filing.get("document_identity", {})
            if not identity.get("verified") or row["url"].partition("#")[0] != filing["url"]:
                continue
            expected_company = filing["url"].split("/company/", 1)[1].split("/", 1)[0]
            if identity.get("company_number") != expected_company:
                continue
            candidates = [
                filing.get(key, {}).get(row["metric"], {})
                for key in ("figures", "comparatives", "group_figures", "group_comparatives")
            ]
            for fact in candidates:
                if (
                    fact
                    and all(
                        fact.get(k) == row.get(k)
                        for k in ("scope", "period", "page", "scale", "currency")
                    )
                    and Decimal(str(fact["value"])) == Decimal(str(row["value"]))
                ):
                    row["source_pdf_sha256"] = filing["sha256"]
                    restored += 1
                    break
            if row.get("source_pdf_sha256"):
                break
    return rows, restored


def evaluate(name, path, output, filings=()):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = data if isinstance(data, list) else data["rows"]
    # A bare extraction has no analyst review: accept numeric inputs only for replay.
    reviews = (
        {r["id"]: EvidenceReview(status="confirmed") for r in rows if not r.get("kind")}
        if isinstance(data, list)
        else {k: EvidenceReview.model_validate(v) for k, v in data["reviews"].items()}
    )
    rows, restored = restore_provenance(rows, filings)
    history = build_financial_history(rows, reviews)
    started = perf_counter()
    baseline = explain_movements(history, rows, reviews, use_graph=False)
    baseline_ms = (perf_counter() - started) * 1000
    started = perf_counter()
    graph = explain_movements(history, rows, reviews, graph_path=output / "graph.db")
    graph_ms = (perf_counter() - started) * 1000
    started = perf_counter()
    warm = explain_movements(history, rows, reviews, graph_path=output / "graph.db")
    warm_ms = (perf_counter() - started) * 1000
    assert warm == graph
    indexed = {r["id"]: r for r in rows}
    changes = []
    checked = 0
    for before_series, after_series in zip(baseline.series, graph.series, strict=True):
        for before, after in zip(before_series.movements, after_series.movements, strict=True):
            assert (
                before.previous_value,
                before.latest_value,
                before.absolute_change,
                before.percentage_change,
            ) == (
                after.previous_value,
                after.latest_value,
                after.absolute_change,
                after.percentage_change,
            )
            ids = after.explanation_ids + [r.evidence_id for r in after.related_disclosures]
            for eid in ids:
                r = indexed[eid]
                assert r["scope"] == after_series.scope
                assert r["period"] == str(after.latest)
                assert r["url"].partition("#")[0] == after.source_filing_url
                checked += 1
            if before.explanation_ids != after.explanation_ids or after.related_disclosures:
                changes.append(
                    {
                        "metric": after_series.metric,
                        "scope": after_series.scope,
                        "period": str(after.latest),
                        "before_ids": before.explanation_ids,
                        "after_ids": after.explanation_ids,
                        "before": before.explanations,
                        "after": after.explanations,
                        "candidate_context": [
                            r.model_dump(mode="json") for r in after.related_disclosures
                        ],
                    }
                )
    result = {
        "case": name,
        "restored_hashes_from_verified_extraction": restored,
        "rows": len(rows),
        "changed_movements": len(changes),
        "linked_disclosures_checked": checked,
        "scope_or_filing_errors": 0,
        "numeric_changes": 0,
        "baseline_ms": round(baseline_ms, 2),
        "graph_ms": round(graph_ms, 2),
        "warm_graph_ms": round(warm_ms, 2),
        "warm_identical": True,
        "changes": changes,
        "evaluation_basis": "Saved evidence replay; no new extraction or model call. Numeric-only test acceptance for bare extraction files; saved analyst reviews retained for workspaces.",
    }
    (output / (name + "-baseline.json")).write_text(
        baseline.model_dump_json(indent=2), encoding="utf-8"
    )
    (output / (name + "-graph.json")).write_text(graph.model_dump_json(indent=2), encoding="utf-8")
    (output / (name + "-comparison.json")).write_text(
        json.dumps(result, indent=2), encoding="utf-8"
    )
    lines = [
        f"{name}: financial movement explanation comparison",
        result["evaluation_basis"],
        f"Changed movements: {len(changes)}; numerical changes: 0; scope/filing errors: 0.",
        "",
    ]
    if not changes:
        lines.append(
            "No explanation changes. The graph does not infer missing source scope or analyst review."
        )
    for change in changes:
        lines += [
            f"{change['scope']} | {change['period']} | {change['metric']}",
            "Before: " + " ".join(change["before"]),
            "Before evidence: " + ", ".join(change["before_ids"]),
            "After: " + " ".join(change["after"]),
            "After evidence: " + ", ".join(change["after_ids"]),
            "Additional context for review: "
            + ", ".join(n["evidence_id"] for n in change["candidate_context"]),
            "",
        ]
    (output / (name + "-comparison.txt")).write_text("\n".join(lines), encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--case",
        action="append",
        required=True,
        help="case_name=path to saved evidence/workspace JSON",
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--filings",
        action="append",
        default=[],
        help="case_name=verified saved accounts extraction for legacy hash restoration",
    )
    args = parser.parse_args()
    provenance = {}
    for item in args.filings:
        case_name, source = item.split("=", 1)
        document = json.loads(Path(source).read_text(encoding="utf-8"))
        provenance.setdefault(case_name, []).extend(document["filings"])
    args.output.mkdir(parents=True, exist_ok=True)
    results = []
    for case in args.case:
        name, path = case.split("=", 1)
        if not name.replace("-", "").replace("_", "").isalnum():
            parser.error("Case name must be alphanumeric with optional hyphens or underscores")
        results.append(evaluate(name, path, args.output, provenance.get(name, ())))
    (args.output / "summary.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(json.dumps([{k: v for k, v in r.items() if k != "changes"} for r in results], indent=2))


if __name__ == "__main__":
    main()
