"""Concise CAMPARI presentation derived from reviewed findings, never new credit decisions."""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ReportParagraph(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: Literal[
        "Assessment",
        "What informs the assessment",
        "Decision requirement",
        "Analyst judgement",
        "Request basis",
    ]
    text: str
    evidence_ids: list[str] = Field(default_factory=list)


class CampariWriteup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    paragraphs: list[ReportParagraph]
    evidence_ids: list[str]


def include_sector_findings(assessment):
    """Refresh empty financial introductions after the validated catalogue is built."""
    if not assessment.knowledge:
        return
    for area in ("ability", "means"):
        section = getattr(assessment.campari, area)
        if any(
            f.scope == "company" and f.category in {"risk", "strength", "calculation"}
            for f in section.financial_coverage.evidenced_findings
        ):
            continue
        metrics = [
            m
            for m in assessment.knowledge.metrics
            if m.scope == "company"
            and area in m.areas
            and m.status in {"calculated", "published"}
            and m.value is not None
            and m.evidence_ids
        ][:2]
        if not metrics:
            continue
        paragraph = section.writeup.paragraphs[0]
        findings = " ".join(
            f"Reviewed company {m.metric.replace('_', ' ')} was {m.value:.2f} {m.unit} at {m.period}. {m.limitation}"
            for m in metrics
        )
        paragraph.text = paragraph.text.replace(
            "No reviewed borrower financial finding is available.", findings
        )
        paragraph.evidence_ids = list(dict.fromkeys(e for m in metrics for e in m.evidence_ids))
        section.writeup.evidence_ids = list(
            dict.fromkeys(e for p in section.writeup.paragraphs for e in p.evidence_ids)
        )


def plain(text):
    # Presentation only: preserve the exact registry codes in source evidence.
    for code, wording in {
        "ownership-of-shares": "ownership of shares",
        "voting-rights": "voting rights",
    }.items():
        for band, description in {
            "25-to-50-percent": "more than 25% but no more than 50%",
            "50-to-75-percent": "more than 50% but less than 75%",
            "75-to-100-percent": "75% or more",
        }.items():
            text = text.replace(code + "-" + band, wording + " of " + description)
    # Move only evidence citations to the source strip; preserve numbers and other brackets.
    text = re.sub(r"^Verified (?:on page \d+|note \d+, page \d+)\.\s*", "", text)
    return re.sub(
        r"\s*\[(?:ev_[\w]+|verified_note_[\w]+)(?:,\s*(?:ev_[\w]+|verified_note_[\w]+))*\]",
        "",
        text,
    ).strip()


NOTE_PRIORITIES = {
    "character": ("borrower_management_roles", "registered_director"),
    "ability": (
        "note_adjusted_operating_profit",
        "management_explanation",
        "borrower_management_roles",
    ),
    "means": ("cash_comparability", "group_funding_terms"),
    "purpose": ("management_explanation", "group_funding_terms"),
    "amount": ("cash_comparability", "group_funding_terms"),
    "repayment": ("group_funding_terms", "lease_maturity_schedule", "lease_terms"),
    "insurance": ("group_guarantees", "group_funding_terms", "lease_terms"),
}


def build_writeup(area, section, accepted, reviews):
    coverage = section.financial_coverage
    allowed = {row["id"]: row for row in accepted}
    paragraphs = []
    ids = []

    def add(label, text, citations=()):
        citations = list(dict.fromkeys(e for e in citations if e in allowed))
        paragraphs.append(ReportParagraph(label=label, text=plain(text), evidence_ids=citations))
        ids.extend(e for e in citations if e not in ids)

    if area in {"ability", "means"}:
        candidates = [
            f
            for f in coverage.evidenced_findings
            if f.scope == "company" and f.category in {"risk", "strength", "calculation"}
        ]
        candidates.sort(key=lambda f: {"risk": 0, "calculation": 1, "strength": 2}[f.category])
        selected = []
        cited = set()
        for finding in candidates:
            if finding.evidence_ids and set(finding.evidence_ids) <= cited:
                continue
            selected.append(finding)
            cited.update(finding.evidence_ids)
            if len(selected) == 2:
                break
        limitations = {
            "ability": "The historical results inform the borrower's ability to trade, but do not establish delivery of its current plan or future repayment.",
            "means": "Year-end resources do not establish cash available at peak borrowing. Restrictions, existing obligations and the timing of group balances still matter.",
        }
        add(
            "Assessment",
            " ".join(
                [f.summary for f in selected]
                + (["No reviewed borrower financial finding is available."] if not selected else [])
                + [limitations[area]]
            ),
            [eid for f in selected for eid in f.evidence_ids],
        )
    else:
        conclusion = section.conclusion.split(" Analyst judgement (not independently verified):")[0]
        add("Assessment", conclusion)
    if coverage and coverage.supplied_inputs:
        add(
            "Request basis",
            " ".join(
                item.provenance.replace("_", " ")
                + ": "
                + (
                    item.summary
                    if item.provenance == "analyst_reviewed_forecast"
                    else "facility terms as stated above"
                )
                + (" Source: " + item.source_reference if item.source_reference else "")
                for item in coverage.supplied_inputs
            )
            + " Supplied inputs are not independently verified.",
        )

    # Use already-reviewed interpretations, not raw OCR or model-generated facts.
    latest = max(
        (
            r.get("period", "")
            for r in accepted
            if not r.get("kind") and r.get("scope") == "company"
        ),
        default="",
    )
    priorities = NOTE_PRIORITIES[area]
    notes = [
        r
        for r in accepted
        if r.get("metric") in priorities
        and r.get("scope") == "company"
        and r.get("period") == latest
        and (review := reviews.get(r["id"]))
        and review.status == "confirmed"
        and review.reason
    ]
    notes.sort(key=lambda r: priorities.index(r["metric"]))
    selected = []
    metrics = set()
    for row in notes:
        if row["metric"] not in metrics:
            selected.append(row)
            metrics.add(row["metric"])
        if len(selected) == 2:
            break
    if selected:
        add(
            "What informs the assessment",
            " ".join(reviews[r["id"]].reason for r in selected),
            [r["id"] for r in selected],
        )
    elif area == "character" and section.character_coverage.evidenced:
        evidence = section.character_coverage.evidenced
        company = [e for e in evidence if e.scope == "company"]
        add(
            "What informs the assessment",
            "Reviewed borrower records establish dated appointments and corporate facts. They do not establish satisfactory credit conduct or effective governance."
            if company
            else "Published management material provides corporate or group context; borrower appointments and responsibilities remain unverified.",
            [e.evidence_id for e in (company or evidence)],
        )

    for finding in section.capacity_findings:
        add(
            "What informs the assessment",
            finding.narrative(),
            finding.evidence_ids,
        )

    review = section.analyst_review
    if review and review.reviewed:
        add(
            "Analyst judgement",
            "Recorded analyst judgement, not independently verified: " + review.rationale,
            review.evidence_ids,
        )
    # Preserve every unresolved decision condition once, separately from raw evidence.
    if section.missing_information:
        add("Decision requirement", " ".join(dict.fromkeys(section.missing_information)))
    else:
        add(
            "Decision requirement",
            "No outstanding section requirement is recorded. The overall lending recommendation and repayment checks still apply.",
        )
    return CampariWriteup(paragraphs=paragraphs, evidence_ids=ids)
