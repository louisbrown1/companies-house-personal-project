"""Bounded, identity-bound recovery of precisely scoped peer facts."""

import asyncio
from datetime import date

from .evidence_models import FinancialFact
from .peer_comparison import load_peer_runbook, measurements, standalone_ratio
from .peer_models import PeerIdentity


async def recover_figures(accounts, peers, registry, sector, gaps, deadline):
    from . import filing_reader as reader
    from .document_navigation import read_pages
    from .filing_budget import filing_budget
    from .gap_actions import load_filing
    from .hybrid_accounts import enrich_filing
    from .metric_coverage import retry_coverage

    targets = sorted(
        [g for g in gaps if g.code.startswith("figure:")],
        key=lambda g: (g.metric not in {"current_assets", "current_liabilities"}, g.code),
    )
    if not targets:
        return accounts, peers, {"new_evidence": 0}
    first = targets[0]
    targets = [
        g for g in targets if (g.company_number, g.period) == (first.company_number, first.period)
    ][:4]
    borrower = next(
        (
            f
            for f in accounts.get("filings", [])
            if f.get("period") == first.period
            and f.get("document_identity", {}).get("verified")
            and f["document_identity"].get("company_number") == first.company_number
        ),
        None,
    )
    if borrower is not None:
        return await recover_borrower(
            accounts, peers, borrower, targets, registry, sector, deadline
        )
    snapshot = next(
        s
        for s in peers.financial_snapshots
        if s.company_number == first.company_number and str(s.period) == first.period
    )
    urls = {str(s.url) for s in snapshot.sources}
    if len(urls) != 1 or not snapshot.filing_sha256:
        raise ValueError("Recovery requires one hash-bound filing")
    filing = dict(
        period=first.period,
        url=next(iter(urls)),
        sha256=snapshot.filing_sha256,
        figures={},
        group_figures={},
        extraction_conflicts=snapshot.extraction_conflicts,
    )
    for source in snapshot.sources:
        filing["figures" if source.scope == "company" else "group_figures"][source.field] = dict(
            value=str(source.value),
            currency=source.unit,
            scale=source.scale,
            scope=source.scope,
            period=str(source.period),
            page=source.page,
            excerpt=source.excerpt,
            source_text=source.source_text,
            source_label=source.source_label,
        )
    pack = {
        "company_number": snapshot.company_number,
        "profile": {"company_name": snapshot.company_name},
    }
    detail = {"new_evidence": 0, "targets": [g.model_dump() for g in targets]}
    async with filing_budget(
        "Scoped financial follow-up", max(0.01, deadline - asyncio.get_running_loop().time())
    ):
        path, document = await load_filing(pack, filing, registry)
        filing["document_identity"] = document["identity"]
        pages = sorted({p for g in targets if g.metric != "revenue" for p in g.source_pages})[:4]
        if pages:
            read = await asyncio.to_thread(read_pages, path, document, pages)
            merged = {p["page"]: p for p in document["pages"] + read}
            document = {**document, "pages": list(merged.values())}
            document = await asyncio.to_thread(reader.refine_note_pages, path, document, pages)
            await enrich_filing(filing, {**document, "statement_pages": pages}, sector)
        if any(g.metric == "revenue" for g in targets):
            await retry_coverage(
                path,
                filing,
                document,
                snapshot.company_number,
                snapshot.company_name,
                sector,
                None,
                None,
                peer_scan=True,
            )
        detail["pages"] = pages
    # Accept only the requested exact scope/period, retaining previously validated cells.
    sources = {(s.scope, s.field): s for s in snapshot.sources}
    from .peer_comparison import source as metric_source

    for target in targets:
        key = "figures" if target.scope == "company" else "group_figures"
        raw = filing.get(key, {}).get(target.metric)
        if not raw or [target.scope, target.period, target.metric] in filing.get(
            "extraction_conflicts", []
        ):
            continue
        fact = FinancialFact.model_validate(raw)
        if (
            fact.scope == target.scope
            and str(fact.period) == target.period
            and fact.currency == "GBP"
        ):
            sources[target.scope, target.metric] = metric_source(filing, target.metric, fact, "GBP")
            detail["new_evidence"] += 1
    updated = snapshot.model_copy(update={"sources": list(sources.values())})
    peers.financial_snapshots = [updated if s == snapshot else s for s in peers.financial_snapshots]
    identity = PeerIdentity(
        company_name=snapshot.company_name,
        company_number=snapshot.company_number,
        sic_codes=[],
        registry_url=f"https://find-and-update.company-information.service.gov.uk/company/{snapshot.company_number}",
    )
    # Rebuild ratios from accepted snapshot inputs only; this does not admit a peer.
    accepted = {**filing, "figures": {}, "group_figures": {}}
    for source in updated.sources:
        accepted["figures" if source.scope == "company" else "group_figures"][source.field] = dict(
            value=str(source.value),
            scale=source.scale,
            currency=source.unit,
            scope=source.scope,
            period=str(source.period),
            page=source.page,
            excerpt=source.excerpt,
            source_text=source.source_text,
            source_label=source.source_label,
        )
    policy = load_peer_runbook(sector)[0]
    ratios, _ = measurements(
        snapshot.company_number, {"filings": [accepted]}, policy, date.fromisoformat(first.period)
    )
    known = {(m.company_number, m.scope, m.period, m.metric) for m in peers.standalone_measurements}
    known.update(
        (c.peer.company_number, c.peer.scope, c.peer.period, c.peer.metric)
        for c in peers.comparisons
    )
    for ratio in ratios:
        if (
            ratio.metric == "current_ratio"
            and (ratio.company_number, ratio.scope, ratio.period, ratio.metric) not in known
        ):
            item = standalone_ratio(ratio, identity, {"filings": [accepted]})
            item.withholding_reason = "Standalone source-validated ratio; compatible subject figures and all peer admission checks are still required."
            peers.standalone_measurements.append(item)
    return accounts, peers, detail


async def recover_borrower(accounts, peers, original, targets, registry, sector, deadline):
    """Revisit borrower gaps through the same hash-bound coverage validators."""
    from copy import deepcopy

    from .filing_budget import filing_budget
    from .gap_actions import load_filing
    from .metric_coverage import retry_coverage

    filing = deepcopy(original)
    if not filing.get("sha256") or not filing.get("url"):
        raise ValueError("Borrower recovery requires one hash-bound filing")
    identity = filing["document_identity"]
    pack = {
        "company_number": identity["company_number"],
        "profile": {"company_name": identity["company_name"]},
    }
    async with filing_budget(
        "Borrower financial follow-up", max(0.01, deadline - asyncio.get_running_loop().time())
    ):
        path, document = await load_filing(pack, filing, registry)
        await retry_coverage(
            path,
            filing,
            document,
            identity["company_number"],
            identity["company_name"],
            sector,
            None,
            None,
            targets={(g.scope, g.metric) for g in targets},
        )
    if not filing.get("document_identity", {}).get("verified"):
        return accounts, peers, {"new_evidence": 0, "reason": "Identity revalidation failed"}
    count = 0
    for target in targets:
        key = "figures" if target.scope == "company" else "group_figures"
        raw = filing.get(key, {}).get(target.metric)
        if not raw or target.metric in original.get(key, {}):
            continue
        if [target.scope, target.period, target.metric] in filing.get("extraction_conflicts", []):
            continue
        fact = FinancialFact.model_validate(raw)
        if fact.scope == target.scope and str(fact.period) == target.period:
            original.setdefault(key, {})[target.metric] = raw
            count += 1
    # Keep accepted cells unchanged and refresh coverage against the accepted set.
    from .metric_coverage import coverage

    original["metric_coverage"] = [
        r.model_dump(mode="json") for r in coverage(original, document, identity["company_number"])
    ]
    return (
        accounts,
        peers,
        {"new_evidence": count, "targets": [g.model_dump() for g in targets], "borrower": True},
    )
