"""Select and apply the highlight order for reviewed memo evidence."""

import asyncio

from .validation import EvidenceBundle, EvidenceItem


def memo_highlight_candidates(facts):
    """Bound local-model prioritisation to compact, latest borrower observations.

    Full excerpts and source history remain in the reviewed report. This prompt
    only asks the model to order evidence IDs; it does not interpret source text.
    """
    borrower = [r for r in facts if r["scope"] == "company"]
    period = max((r["period"] for r in borrower), default=None)
    priority = (
        "cash",
        "operating_cash_flow",
        "operating_profit",
        "profit_before_tax",
        "profit_after_tax",
        "revenue",
        "current_assets",
        "current_liabilities",
        "customer_loans",
        "customer_deposits",
        "total_equity",
        "total_assets",
        "net_interest_income",
        "total_income",
        "total_liabilities",
    )
    latest = [r for r in borrower if r["period"] == period]
    latest.sort(
        key=lambda r: (
            priority.index(r["metric"]) if r["metric"] in priority else len(priority),
            r["metric"],
            r["id"],
        )
    )
    return [
        EvidenceItem(
            evidence_id=r["id"],
            claim=r["metric"],
            source={"kind": "companies_house_api", "url": r["url"]},
            structured_fact={
                r["metric"]: {
                    k: r[k] for k in ("value", "scale", "currency", "scope", "period", "page")
                }
            },
            verbatim_excerpt=r["excerpt"],
            confidence=1,
        )
        for r in latest[:20]
    ]


async def prioritise_facts(facts, facility):
    focus = []
    if facts:
        from .model_config import model_provider

        if model_provider() == "gemma":
            from .report_highlights import select_highlights

            candidates = memo_highlight_candidates(facts)
            if candidates:
                try:
                    async with asyncio.timeout(40):
                        focus = await select_highlights(
                            EvidenceBundle(evidence=candidates, uncertainty=[]),
                            f"Prioritise borrower liquidity, profitability and cash generation for a {facility.facility_type}.",
                        )
                except Exception:
                    focus = []
    rank = {eid: index for index, eid in enumerate(focus)}
    facts.sort(key=lambda r: (r["scope"] != "company", rank.get(r["id"], len(rank))))
    return focus
