# SQLite evidence graph

The credit-assessment path now uses `financial_movements.explain_movements` to ingest a content-addressed snapshot into `.data/evidence_graph.sqlite3` and retrieve related disclosures. No GraphRAG dependency, database server, embedding model or additional model call is involved.

Pydantic validates evidence nodes, reporting-context nodes, containment/calculation edges and retrieved disclosures. SQLite stores JSON node payloads and indexed, foreign-key-constrained edges. Nodes preserve evidence IDs, original source values, corrections, review state, source URL/page/hash, issuer, period and company/group scope. The graph supplements the OKF extraction workflow: temporary bundles still organise source pages, runbooks still guide interpretation, and calculation functions remain authoritative for arithmetic.

A movement traverses its input facts to their reporting context and back to disclosures. Every input must resolve to the same filing, issuer, document hash and scope. Only the current reporting period's disclosure context is traversed. Unknown scope, missing hashes, excluded reviews and unsupported sources are withheld. Phase one supports Companies House filings; corporate websites and wider ownership relationships are not indexed.

Retrieval returns at most four candidates. Topic rules and simple keyword ranking prioritise relevant disclosures; this is not semantic search or proof of causation. Up to two existing confirmed interpretations are presented with attribution. Other candidates remain explicitly labelled context for review. No review status, calculation, approval recommendation or live runbook is changed by retrieval. Database unavailability leaves financial calculations intact and explicitly withholds disclosure retrieval.

Snapshots include source content and review state, so corrections, exclusions and revised documents cannot reuse stale links. Snapshots are retained locally for audit; there is no automatic retention policy yet. The database is derived and can be rebuilt from report evidence. It should follow the same local access and retention controls as saved report workspaces.

## Regression and saved-report replay

Run `uv run pytest tests/test_evidence_graph.py tests/test_financial_movements.py`.

Run the offline comparison from the repository:

```powershell
uv run python -m agent.agent_ui.evidence_graph_evaluation --case barclays=output/barclays-yoy-20261121/evidence.json --case bm=output/bm-same-filing-20261121/after-workspace.json --filings bm=output/bm-same-filing-20261121/collection-check.json --filings bm=output/bm-multiyear-20261121/accounts.json --output output/evidence-graph-20261121
```

`--filings` is optional legacy-provenance restoration for evaluation only. It restores missing hashes from saved verified extraction only when issuer, document URL, metric, value, units, scope, period and page match. It does not edit the original workspace. Bare extraction inputs have numeric facts accepted for the replay only; narrative evidence is not automatically approved. Saved workspaces retain their existing reviews. No live extraction, Gemma call or GUI state update occurs in this comparison.

The initial comparison changes eight B&M movements, including better-targeted revenue commentary and withholding an explanation with incomplete input provenance. Barclays remains unchanged because its saved note scopes are unresolved. This demonstrates retrieval behaviour and safety boundaries, not a general measured increase in model accuracy. Graph retrieval adds milliseconds of local processing; it is not a speed improvement over the earlier in-memory topic lookup.
