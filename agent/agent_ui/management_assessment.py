"""Concise synthesis of reviewed professional evidence; no inferred appointments."""

import re

from pydantic import BaseModel, ConfigDict, Field

from .management_interpretation import ManagementDraft


class ManagementPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str
    evidence_ids: list[str] = Field(min_length=1)


class ManagementAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    borrower: str
    strengths: list[ManagementPoint] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    execution_risks: list[ManagementPoint] = Field(default_factory=list)
    automatic_draft: ManagementDraft | None = None


def assess_management(accepted, reviews, findings):
    bios = [r for r in accepted if r.get("metric") == "management_biography"]
    if not bios:
        return None
    directors = [r for r in accepted if r.get("metric") == "registered_director"]
    result = ManagementAssessment(
        borrower=f"{len(directors)} reviewed borrower director records establish registered appointments only. "
        "Corporate/group biographies are assessed separately; matching names do not verify borrower duties or delegated authority.",
        gaps=[
            "Confirm who is accountable for the borrower's trading, cash forecasting and facility decisions.",
            "Published career histories and reviewer interpretations do not verify performance, effective controls or delivery of the business plan.",
        ],
    )
    # Select representative leadership, finance and governance interpretations, never
    # manufacture competence from keyword counts or infer duties from name matches.
    selected = set()
    for pattern in (r"chief executive|\bceo\b", r"chief financial|\bcfo\b", r"\bchair\b"):
        for row in bios:
            review = reviews.get(row["id"])
            if (
                row["id"] not in selected
                and re.search(pattern, row.get("published_role", ""), re.I)
                and review
                and review.reason
            ):
                result.strengths.append(
                    ManagementPoint(
                        text=f"{row.get('person', 'Published officer')} ({row['published_role']}; corporate/group): {review.reason}",
                        evidence_ids=[row["id"]],
                    )
                )
                selected.add(row["id"])
                break
    if not result.strengths:
        result.gaps.append(
            "Biographies are available, but a reviewed interpretation of their relevance is still needed."
        )
    interim = [
        r["id"] for r in bios if re.search(r"\binterim\b", r.get("published_role", ""), re.I)
    ]
    if interim:
        result.execution_risks.append(
            ManagementPoint(
                text="Interim corporate/group leadership warrants checking succession, continuity and delegated authority; it does not by itself establish weak management.",
                evidence_ids=interim,
            )
        )
    accepted_ids = {r["id"] for r in accepted}
    for finding in findings:
        if (
            finding.category == "risk"
            and finding.evidence_ids
            and set(finding.evidence_ids) <= accepted_ids
        ):
            if any(
                r["id"] in finding.evidence_ids and r.get("metric") == "operating_profit"
                for r in accepted
            ):
                result.execution_risks.append(
                    ManagementPoint(
                        text=finding.reason
                        + " Relevant career experience does not demonstrate that management can reverse this performance.",
                        evidence_ids=finding.evidence_ids,
                    )
                )
    return result


def management_paragraphs(assessment):
    if assessment is None:
        return []
    lines = ["Management assessment", "Borrower responsibilities: " + assessment.borrower]
    if assessment.automatic_draft:
        draft = assessment.automatic_draft
        lines.append(draft.message)
        if draft.content:
            for label, points in (
                ("Draft strengths", draft.content.strengths),
                ("Draft gaps", draft.content.gaps),
                ("Draft execution risks", draft.content.execution_risks),
            ):
                for point in points:
                    lines.append(
                        f'{label}: {point.text} [{point.evidence_id}] Source: "{point.quotation}"'
                    )
    for point in assessment.strengths:
        lines.append(
            "Experience and strengths (reviewer interpretation): "
            + point.text
            + " ["
            + ", ".join(point.evidence_ids)
            + "]"
        )
    lines.append("Gaps: " + " ".join(assessment.gaps))
    for point in assessment.execution_risks:
        lines.append("Execution risk: " + point.text + " [" + ", ".join(point.evidence_ids) + "]")
    return lines
