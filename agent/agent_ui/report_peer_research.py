"""Collect peer evidence, follow up on gaps and benchmark parent groups."""

import asyncio
import os


async def collect_report_peers(pack, accounts, registry_tool, company_type, groups, *, deadline):
    """Return peer and account results after bounded follow-up and benchmarking."""
    from .evidence_gap_planner import run_gap_planner
    from .peer_comparison import collect_peer_comparison
    from .peer_models import PeerReport

    # Reserve a bounded follow-up allowance instead of giving the initial peer
    # pass all remaining time. The report's absolute deadline is never extended.
    remaining = max(0, deadline - asyncio.get_running_loop().time() - 30)
    followup_reserve = (
        min(600, remaining / 3) if os.getenv("EVIDENCE_GAP_PLANNER_ENABLED", "1") == "1" else 0
    )
    try:
        peers, guidance = await collect_peer_comparison(
            pack, accounts, registry_tool, company_type, deadline=deadline - 30 - followup_reserve
        )
    except Exception:
        peers = PeerReport(
            sector=company_type,
            runbook_sha256="unavailable",
            gaps=["Initial peer comparison unavailable."],
        )
        guidance = "Select only validated financial comparison IDs."
    accounts, peers, planner = await run_gap_planner(
        pack, accounts, peers, registry_tool, company_type, deadline=deadline - 30
    )
    from .report_harness import record_planner

    record_planner(planner)
    from .parent_group_benchmark import collect_parent_benchmark

    groups["parent_group_benchmark"] = await collect_parent_benchmark(
        pack["company_number"],
        pack["profile"]["company_name"],
        accounts,
        peers,
        deadline=deadline - 30,
        registry_tool=registry_tool,
    )
    groups["gap_planner"] = planner.model_dump(mode="json")
    return accounts, peers, guidance
