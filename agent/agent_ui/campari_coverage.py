"""Partial Ability and Means assessments from reviewed evidence, not forecast approval."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class CoverageFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: Literal["strength", "risk", "gap", "context", "calculation"]
    summary: str
    evidence_ids: list[str] = Field(min_length=1)
    scope: Literal["company", "mixed or unconfirmed"]


class SuppliedInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provenance: Literal["hypothetical_request", "applicant_request", "analyst_reviewed_forecast"]
    summary: str
    source_reference: str = ""


class FinancialCoverage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evidenced_findings: list[CoverageFinding] = Field(default_factory=list)
    supplied_inputs: list[SuppliedInput] = Field(default_factory=list)
    partial_conclusion: str
    unchecked: list[str]
    analyst_judgement: str
    judgement_status: Literal["pending", "recorded"] = "pending"


def financial_coverage(area, section, accepted, reviews, findings, calculations, questions):
    indexed = {r["id"]: r for r in accepted}
    relevant = {e.evidence_id for e in section.evidence}
    latest = max(
        (
            r.get("period", "")
            for r in accepted
            if not r.get("kind") and r.get("scope") == "company"
        ),
        default="",
    )
    items = []
    conclusions = []
    for finding in findings:
        ids = set(finding.evidence_ids)
        if not ids or not ids <= indexed.keys() or not ids.intersection(relevant):
            continue
        company = all(indexed[eid].get("scope") == "company" for eid in ids)
        items.append(
            CoverageFinding(
                category=finding.category,
                summary=finding.reason,
                evidence_ids=finding.evidence_ids,
                scope="company" if company else "mixed or unconfirmed",
            )
        )
        # Only validated borrower financial findings support the partial conclusion.
        if (
            company
            and finding.category in {"risk", "strength"}
            and all(not indexed[eid].get("kind") for eid in ids)
        ):
            conclusions.append(finding.reason + " [" + ", ".join(finding.evidence_ids) + "]")
    if area == "means":
        for calc in calculations:
            if (
                calc.metric != "Current ratio"
                or not set(calc.evidence_ids) <= indexed.keys()
                or any(indexed[eid].get("scope") != "company" for eid in calc.evidence_ids)
            ):
                continue
            summary = f"Validated company current ratio: {calc.value:.2f}× at {calc.period}. This is a year-end balance-sheet measure, not cash available at peak utilisation."
            items.insert(
                0,
                CoverageFinding(
                    category="calculation",
                    summary=summary,
                    evidence_ids=calc.evidence_ids,
                    scope="company",
                ),
            )
            conclusions.insert(0, summary + " [" + ", ".join(calc.evidence_ids) + "]")
        # Surface accepted note interpretations without converting them into cash inputs.
        for row in accepted:
            if (
                row.get("metric") not in {"group_funding_terms", "cash_comparability"}
                or row.get("scope") != "company"
                or row.get("period") != latest
            ):
                continue
            review = reviews.get(row["id"])
            if review and review.status == "confirmed" and review.reason:
                conclusions.append(
                    "Reviewed note interpretation: " + review.reason + f" [{row['id']}]"
                )
    if area == "ability":
        limit = "Historical trading and cash generation inform a partial Ability assessment; they do not demonstrate delivery of the current business plan or future repayment."
        biographies = [r for r in accepted if r.get("metric") == "management_biography"]
        if biographies:
            limit += f" {len(biographies)} person-specific biographies provide corporate/group context separately; they do not verify borrower responsibilities."
        judgement = "Assess earnings resilience, the credibility of the business plan and management's ability to execute it, using current trading and forecasts. Record the analyst's conclusion separately from historical evidence."
    else:
        limit = "Historical borrower resources inform a partial Means assessment; current availability, restrictions, seasonal needs and legally available group support remain unchecked."
        judgement = "Assess whether current borrower resources and verified funding are adequate for this facility, after restrictions and existing obligations. Do not treat group receivables or historical cash generation as available repayment cash."
    if not conclusions:
        limit = (
            "No unambiguous reviewed borrower financial finding supports a positive or adverse partial conclusion. "
            + limit
        )
    unchecked = list(questions)
    if area == "means" and any(
        r.get("metric") == "cash_comparability"
        and r.get("scope") == "company"
        and r.get("period") == latest
        and r.get("source_verification", {}).get("method") == "visual_pdf_review"
        and (review := reviews.get(r["id"]))
        and review.status == "confirmed"
        and review.reason
        for r in accepted
    ):
        unchecked = [q for q in unchecked if not q.startswith("Comparability:")]
    return FinancialCoverage(
        evidenced_findings=items,
        partial_conclusion=" ".join(conclusions + [limit]),
        unchecked=unchecked,
        analyst_judgement=judgement,
    )
