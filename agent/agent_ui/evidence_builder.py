"""Append validated evidence without choosing its meaning or source confidence."""

from .validation import EvidenceItem, Source


def append_evidence(
    evidence: list[EvidenceItem],
    *,
    claim: str,
    source: Source | dict,
    verbatim_excerpt: str,
    structured_fact: dict,
    confidence: float,
    group: list[str] | None = None,
) -> str:
    """Validate before mutation; preserve ordering and allocate an unused citation ID."""
    sequence = max((int(item.evidence_id.removeprefix("ev_")) for item in evidence), default=0) + 1
    evidence_id = f"ev_{sequence:03d}"
    item = EvidenceItem(
        evidence_id=evidence_id,
        claim=claim,
        source=source,
        verbatim_excerpt=verbatim_excerpt,
        structured_fact=structured_fact,
        confidence=confidence,
    )
    evidence.append(item)
    if group is not None:
        group.append(evidence_id)
    return evidence_id
