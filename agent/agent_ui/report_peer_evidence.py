"""Assemble peer comparisons and select source-backed peer highlights."""

import asyncio

from . import report_highlights
from .validation import EvidenceBundle


async def build_report_peer_evidence(bundle, groups, peers, guidance, *, deadline):
    from .peer_comparison import add_peer_evidence

    try:
        add_peer_evidence(bundle, groups, peers)
        peer_ids = set(groups["peer_comparisons"][:4])
        if peer_ids:
            candidates = EvidenceBundle(
                evidence=[item for item in bundle.evidence if item.evidence_id in peer_ids],
                uncertainty=[],
            )
            try:
                async with asyncio.timeout(
                    max(0.001, min(30, deadline - asyncio.get_running_loop().time() - 5))
                ):
                    groups["peer_highlights"] = await report_highlights.select_highlights(
                        candidates, guidance
                    )
            except Exception:
                bundle.uncertainty.append(
                    "Peer highlight selection failed; validated comparisons remain available."
                )
    except Exception:
        bundle.uncertainty.append(
            "Peer comparison unavailable; primary company evidence remains available."
        )
