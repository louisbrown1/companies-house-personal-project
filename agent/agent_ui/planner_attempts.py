"""Remember completed, fruitless source-bound retries, never facts or model prose."""

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from pydantic import BaseModel

# Bump the relevant version when its extraction method changes, not on each run.
STRATEGIES = {
    "retry_figures": "scoped-table-and-coverage-v2",
    "retry_notes": "indexed-note-ocr-refinement-v1",
    "inspect_filing": "indexed-commercial-passages-v1",
}


class RetryBasis(BaseModel):
    action: str
    strategy: str
    fingerprint: str
    target_fingerprints: list[str]
    reason: str


def retry_basis(action, pack, accounts, peers, gaps):
    if action not in STRATEGIES:
        return None
    selection = {}
    if action == "retry_figures":
        targets = sorted(
            [g for g in gaps if g.code.startswith("figure:")],
            key=lambda g: (g.metric not in {"current_assets", "current_liabilities"}, g.code),
        )
        if not targets:
            return None
        first = targets[0]
        targets = [
            g
            for g in targets
            if (g.company_number, g.period) == (first.company_number, first.period)
        ][:4]
        source = next(
            (
                s
                for s in peers.financial_snapshots
                if s.company_number == first.company_number and str(s.period) == first.period
            ),
            None,
        )
        borrower = next(
            (
                f
                for f in accounts.get("filings", [])
                if f.get("period") == first.period
                and f.get("document_identity", {}).get("verified")
                and f["document_identity"].get("company_number") == first.company_number
                and f.get("sha256")
            ),
            None,
        )
        if borrower:
            sources = [{"sha256": borrower["sha256"], "period": borrower["period"]}]
        elif source is not None and source.filing_sha256:
            sources = [{"sha256": source.filing_sha256, "period": str(source.period)}]
        else:
            return None
        pages = sorted({p for g in targets for p in g.source_pages})
        entity = first.company_number
    else:
        filings = accounts.get("filings", [])
        if not filings or not filings[0].get("sha256"):
            return None
        source = filings[0]
        selection = source.get("page_selection", {})
        sources = [{"sha256": source["sha256"], "period": source.get("period")}]
        pages = sorted(set(source.get("page_selection", {}).get("selected_pages", [])))
        targets = (
            [g for g in gaps if g.code.startswith("notes:")]
            if action == "retry_notes"
            else [g for g in gaps if g.code == "eligible_peers"]
        )
        entity = pack.get("company_number")
    if not targets or not entity:
        return None
    payload = {
        "action": action,
        "strategy": STRATEGIES[action],
        "entity": entity,
        "sources": sources,
        "pages": pages,
        "index_sha256": selection.get("index_sha256"),
        "targets": sorted(
            [
                {
                    "code": g.code,
                    "company": g.company_number,
                    "scope": g.scope,
                    "period": g.period,
                    "metric": g.metric,
                    "missing_items": sorted(g.missing_items),
                }
                for g in targets
            ],
            key=lambda g: g["code"],
        ),
    }
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    target_fingerprints = []
    for target in targets:
        single = {
            **payload,
            "targets": [
                {
                    "code": target.code,
                    "company": target.company_number,
                    "scope": target.scope,
                    "period": target.period,
                    "metric": target.metric,
                    "missing_items": sorted(target.missing_items),
                }
            ],
        }
        if action == "retry_figures":
            single["pages"] = sorted(set(target.source_pages))
        elif action == "retry_notes":
            retrieval = [
                item
                for round_ in selection.get("rounds", [])
                for item in round_.get("retrieval", [])
                if "notes:" + item.get("field_id", "") == target.code
            ]
            if retrieval:
                single["pages"] = sorted({p for item in retrieval for p in item.get("pages", [])})
        target_fingerprints.append(
            hashlib.sha256(json.dumps(single, sort_keys=True).encode()).hexdigest()
        )
    return RetryBasis(
        action=action,
        strategy=STRATEGIES[action],
        fingerprint=fingerprint,
        target_fingerprints=target_fingerprints,
        reason="Untried source/target/strategy combination; existing validators still apply",
    )


class AttemptStore:
    def __init__(self, path=None):
        self.path = Path(
            path or os.getenv("PLANNER_ATTEMPTS_PATH", ".data/planner-attempts.sqlite3")
        )

    @contextmanager
    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=2)
        try:
            with conn:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS exhausted (fingerprint TEXT PRIMARY KEY, strategy TEXT NOT NULL)"
                )
                yield conn
        finally:
            conn.close()

    def exhausted(self, basis):
        with self.connect() as conn:
            return all(
                conn.execute(
                    "SELECT 1 FROM exhausted WHERE fingerprint=?", (fingerprint,)
                ).fetchone()
                is not None
                for fingerprint in basis.target_fingerprints
            )

    def record(self, basis, step):
        # Failed, cancelled, partial and timed-out executions remain retryable.
        if step.status != "no_gain" or step.detail.get("new_evidence", 0) != 0:
            return
        from .planner_effectiveness import changes

        delta = changes(step.before, step.after)
        if delta.closed or delta.resolved_items:
            return
        with self.connect() as conn:
            conn.executemany(
                "INSERT OR IGNORE INTO exhausted VALUES (?, ?)",
                [(fingerprint, basis.strategy) for fingerprint in basis.target_fingerprints],
            )
