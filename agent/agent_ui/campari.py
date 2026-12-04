"""CAMPARI evidence organisation and explicit analyst judgements, without a score."""

import hashlib
import json
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .campari_coverage import FinancialCoverage, financial_coverage
from .campari_writeup import CampariWriteup, build_writeup
from .capacity_assessment import CapacityFinding, capacity_findings
from .facility_coverage import facility_coverage
from .management_assessment import ManagementAssessment, assess_management, management_paragraphs

CampariArea = Literal[
    "character", "ability", "means", "purpose", "amount", "repayment", "insurance"
]
CampariStatus = Literal["supported", "concern", "insufficient_evidence"]
AREAS = ("character", "ability", "means", "purpose", "amount", "repayment", "insurance")
RUNBOOKS = {
    "Working-capital revolver": "working_capital",
    "Overdraft": "overdraft",
    "Term loan": "term_loan",
}


class CampariModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class CampariReview(CampariModel):
    status: CampariStatus
    rationale: str = Field(
        min_length=1,
        max_length=2000,
        description="Analyst judgement explaining the conclusion and addressing the stated risks.",
    )
    source_reference: str = Field(
        default="",
        max_length=1000,
        description="Document title, date and page or external source; analyst-supplied, not independently verified.",
    )
    evidence_ids: list[str] = Field(
        default_factory=list,
        max_length=30,
        description="Reviewed source figures or disclosures from this report; not derived calculation IDs.",
    )
    reviewed: bool = False

    @model_validator(mode="after")
    def require_basis(self):
        if self.reviewed and not (self.source_reference or self.evidence_ids):
            raise ValueError(
                "A reviewed CAMPARI conclusion requires a source reference or reviewed evidence IDs"
            )
        return self


class CampariEvidence(CampariModel):
    evidence_id: str
    summary: str
    source_url: str
    scope: str
    period: str


class CharacterCoverage(CampariModel):
    evidenced: list[CampariEvidence] = Field(default_factory=list)
    unchecked: list[str] = Field(default_factory=list)
    analyst_judgement: str
    judgement_status: Literal["pending", "recorded"] = "pending"


class CampariSection(CampariModel):
    capacity_findings: list[CapacityFinding] = Field(default_factory=list)
    status: CampariStatus
    conclusion: str
    evidence: list[CampariEvidence] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    questions: list[str] = Field(min_length=1)
    analyst_review: CampariReview | None = None
    character_coverage: CharacterCoverage | None = None
    financial_coverage: FinancialCoverage | None = None
    writeup: CampariWriteup | None = None


class CampariAssessment(CampariModel):
    management: ManagementAssessment | None = None
    character: CampariSection
    ability: CampariSection
    means: CampariSection
    purpose: CampariSection
    amount: CampariSection
    repayment: CampariSection
    insurance: CampariSection
    runbook_digest: str
    decisive_areas: list[CampariArea]


class FacilityRunbook(CampariModel):
    assessment_guidance: str = Field(default="", max_length=1500)
    guidance_reference: str = Field(default="", max_length=500)
    character: list[str] = Field(min_length=1)
    ability: list[str] = Field(min_length=1)
    means: list[str] = Field(min_length=1)
    purpose: list[str] = Field(min_length=1)
    amount: list[str] = Field(min_length=1)
    repayment: list[str] = Field(min_length=1)
    insurance: list[str] = Field(min_length=1)


def load_runbook(facility_type):
    directory = Path(__file__).parent / "knowledge" / "credit"
    common = json.loads((directory / "campari.json").read_text(encoding="utf-8"))
    specific = json.loads(
        (directory / f"{RUNBOOKS[facility_type]}.json").read_text(encoding="utf-8")
    )
    return FacilityRunbook.model_validate({**common, **specific})


def validate_campari_references(facility, rows, reviews):
    accepted = {
        row["id"]
        for row in rows
        if row.get("kind") != "calculation"
        and (review := reviews.get(row["id"]))
        and review.status in {"confirmed", "corrected"}
    }
    for review in facility.campari_reviews.values():
        if set(review.evidence_ids) - accepted:
            raise ValueError(
                "CAMPARI references must identify reviewed source evidence from this report, not excluded, unreviewed or derived rows"
            )


# Canonical extraction metrics, not names of companies or searches through narrative prose.
METRIC_AREAS = {
    "management_biography": ("character", "ability"),
    "registered_director": ("character", "ability"),
    "registry_coverage": ("character",),
    "registry_charge": ("means", "repayment", "insurance"),
    "registry_control": ("character",),
    "registry_appointment": ("character", "ability"),
    "registry_other_appointment": ("character", "ability"),
    "registry_charges_coverage": ("means", "insurance"),
    "registry_control_coverage": ("character",),
    "registry_appointments_coverage": ("character", "ability"),
    "management_background": ("character", "ability"),
    "management_research_gap": ("character", "ability"),
    "borrower_management_roles": ("character", "ability"),
    "revenue": ("ability", "purpose"),
    "operating_profit": ("ability", "means"),
    "operating_cash_flow": ("ability", "means", "amount", "repayment"),
    "cash": ("means",),
    "current_assets": ("means", "amount"),
    "current_liabilities": ("means", "amount"),
    "total_assets": ("means",),
    "total_liabilities": ("means",),
    "total_equity": ("means",),
    "management_explanation": ("ability", "purpose"),
    "note_adjusted_operating_profit": ("ability",),
    "lease_maturity_schedule": ("repayment",),
    "lease_terms": ("means", "repayment"),
    "lease_principal_paid": ("repayment",),
    "lease_interest_paid": ("repayment",),
    "dividends_paid": ("means", "repayment"),
    "intragroup_investing_cash_flow": ("means",),
    "intragroup_financing_cash_flow": ("means",),
    "group_funding_terms": ("means", "insurance"),
    "cash_comparability": ("means",),
    "group_guarantees": ("insurance",),
}


def build_campari(facility, facts, rows, reviews, findings, calculations, recommendation):
    validate_campari_references(facility, rows, reviews)
    runbook = load_runbook(facility.facility_type)
    questions = runbook.model_dump()
    sections = {
        area: CampariSection(
            status="insufficient_evidence",
            conclusion="Evidence is insufficient to conclude on this area.",
            questions=questions[area],
            missing_information=questions[area],
        )
        for area in AREAS
    }
    sections[
        "character"
    ].conclusion = "Management track record and governance have not been assessed from the reviewed filing figures. Customer ratings do not establish integrity or creditworthiness."
    accepted = list(facts) + [
        row
        for row in rows
        if row.get("kind") in {"note", "management", "registry", "research"}
        and (review := reviews.get(row["id"]))
        and review.status == "confirmed"
    ]
    from .registry_relationships import reviewed_registry

    valid_registry_ids = {row["id"] for row, _ in reviewed_registry(rows, reviews)}
    accepted = [
        row for row in accepted if not row.get("registry_record") or row["id"] in valid_registry_ids
    ]
    finding_ids = {eid for finding in findings for eid in finding.evidence_ids}
    accepted.extend(
        row
        for row in rows
        if row.get("series_only")
        and row["id"] in finding_ids
        and (review := reviews.get(row["id"]))
        and review.status == "confirmed"
    )
    for row in accepted:
        areas = METRIC_AREAS.get(
            row.get("metric", ""), ("means",) if row.get("kind") in {"note", "management"} else ()
        )
        if not areas:
            continue
        if row.get("kind"):
            summary = row["excerpt"]
            if row.get("metric") in {"management_background", "management_biography"}:
                summary = (
                    "Corporate/group website roles; borrower appointments unverified. " + summary
                )
            if (review := reviews.get(row["id"])) and review.reason:
                summary += " Reviewer interpretation: " + review.reason
        else:
            value = Decimal(str(row["value"])) * Decimal(str(row["scale"]))
            summary = f"{row['metric'].replace('_', ' ')}: {row['currency']} {value:,.2f}"
            if reviews.get(row["id"]) and reviews[row["id"]].status == "corrected":
                summary += " (analyst-corrected)"
        evidence = CampariEvidence(
            evidence_id=row["id"],
            summary=summary,
            source_url=row.get("url", ""),
            scope=row.get("scope", "scope unconfirmed"),
            period=row.get("period", "period unconfirmed"),
        )
        for area in areas:
            sections[area].evidence.append(evidence)
            if row.get("scope") != "company" and area != "character":
                sections[area].risks.append(
                    f"[{row['id']}] Scope is {row.get('scope', 'unconfirmed')}; this cannot establish borrower resources or obligations."
                )
    character = sections["character"]
    coverage = CharacterCoverage(
        unchecked=list(questions["character"]),
        analyst_judgement="Assess whether the evidenced appointments, published experience and governance arrangements are adequate for this borrower and facility. Resolve material conduct and accountability questions and record a cited Character conclusion; source confirmation alone is not that judgement.",
    )
    # Summarise reviewed sources, without interpreting registration as good conduct
    # or corporate/group biographies as borrower appointments.
    for row in accepted:
        metric = row.get("metric")
        if metric == "registered_director" and row.get("scope") == "company":
            summary = row["excerpt"]
        elif metric in {
            "registry_coverage",
            "registry_control",
            "registry_appointment",
            "registry_other_appointment",
            "registry_control_coverage",
            "registry_appointments_coverage",
        }:
            summary = row["excerpt"]
        elif metric == "borrower_management_roles" and row.get("scope") == "company":
            summary = "Filed borrower role disclosure: " + row["excerpt"]
        elif metric == "management_background":
            summary = "Published corporate/group role listing reviewed separately; it does not establish borrower appointments or credit conduct."
        elif metric == "management_biography":
            summary = f"Published professional biography: {row.get('person', 'Unnamed officer')} — {row.get('published_role', 'Role unspecified')}. Corporate/group context; career claims are not independently corroborated and borrower duties are unverified."
        else:
            continue
        coverage.evidenced.append(
            CampariEvidence(
                evidence_id=row["id"],
                summary=summary,
                source_url=row.get("url", ""),
                scope=row.get("scope", "scope unconfirmed"),
                period=row.get("period", "period unconfirmed"),
            )
        )
    if not any(
        r.get("metric") == "registered_director" and r.get("scope") == "company" for r in accepted
    ):
        coverage.unchecked.insert(
            0,
            "Borrower director appointments have not been established from reviewed company-scoped records.",
        )
    if not any(r.get("metric") == "management_biography" for r in accepted):
        coverage.unchecked.insert(
            0, "Relevant management experience has not been established from reviewed biographies."
        )
    character.character_coverage = coverage
    character.missing_information = list(coverage.unchecked)
    character.conclusion = (
        (
            "Reviewed sources support a preliminary, limited Character assessment. "
            if coverage.evidenced
            else "Reviewed evidence is not yet sufficient for a preliminary Character assessment. "
        )
        + "Borrower records and corporate/group experience are distinguished below. Unchecked conduct and governance matters are unresolved questions, not adverse findings; a documented analyst judgement is still needed."
    )
    for finding in findings:
        if finding.category != "risk":
            continue
        areas = {
            area
            for row in accepted
            if row["id"] in finding.evidence_ids
            for area in METRIC_AREAS.get(row.get("metric", ""), ())
        }
        for area in areas:
            sections[area].status = "concern"
            sections[area].risks.append(
                finding.reason + " [" + ", ".join(finding.evidence_ids) + "]"
            )
    for area in ("ability", "means"):
        section = sections[area]
        section.financial_coverage = financial_coverage(
            area, section, accepted, reviews, findings, calculations, questions[area]
        )
        section.conclusion = section.financial_coverage.partial_conclusion
        section.missing_information = list(section.financial_coverage.unchecked)
    case = facility.repayment_case
    if recommendation == "Recommend decline":
        sections["repayment"].status = "concern"
        sections[
            "repayment"
        ].conclusion = "Reviewed base forecast cash does not cover scheduled debt service for the proposed structure."
    elif recommendation.startswith("Support"):
        sections["repayment"].status = "supported"
        sections["repayment"].missing_information = []
        sections[
            "repayment"
        ].conclusion = "Analyst-reviewed base and downside coverage meet the supplied lender threshold. Monthly liquidity and facility checks rely on the analyst's documented review."
    else:
        sections[
            "repayment"
        ].conclusion = "Historical cash generation does not establish forecast debt-service capacity or repayment at peak utilisation. Forecast, policy or source-evidence gaps remain."
    if case and case.reviewed:
        sections[
            "repayment"
        ].conclusion += (
            f" Analyst-supplied forecast: {case.forecast_source}; policy: {case.policy_source}."
        )
    for area in ("purpose", "amount", "repayment", "insurance"):
        section = sections[area]
        section.financial_coverage = facility_coverage(
            area, section, facility, accepted, calculations, questions[area]
        )
        section.conclusion = section.financial_coverage.partial_conclusion
    for area, review in facility.campari_reviews.items():
        section = sections[area]
        section.analyst_review = review
        if not review.reviewed:
            continue
        if section.financial_coverage:
            section.financial_coverage.judgement_status = "recorded"
            section.financial_coverage.analyst_judgement = (
                "Analyst judgement recorded (not independently verified): " + review.rationale
            )
        if area == "character":
            section.character_coverage.judgement_status = "recorded"
            section.character_coverage.analyst_judgement = (
                "Analyst judgement recorded (not independently verified): " + review.rationale
            )
            section.conclusion = section.conclusion.replace(
                "a documented analyst judgement is still needed.",
                "an analyst judgement is recorded separately below.",
            )
        section.conclusion += " Analyst judgement (not independently verified): " + review.rationale
        # An analyst's section conclusion cannot override the validated repayment gates.
        if area != "repayment" or (section.status == "supported" and review.status != "supported"):
            section.status = review.status
            if review.status == "supported":
                section.missing_information = []
        if review.status == "concern":
            section.risks.append(review.rationale)
    decisive = [area for area in AREAS if sections[area].status != "supported"]
    for area, section in sections.items():
        section.capacity_findings = capacity_findings(area, calculations, findings, facility)
        section.writeup = build_writeup(area, section, accepted, reviews)
    digest = hashlib.sha256(runbook.model_dump_json().encode()).hexdigest()
    return CampariAssessment(
        **sections,
        decisive_areas=decisive,
        runbook_digest=digest,
        management=assess_management(accepted, reviews, findings),
    )


def render_campari(campari):
    lines = ["", *management_paragraphs(campari.management), "", "CAMPARI assessment"]
    for area in AREAS:
        section = getattr(campari, area)
        if section.writeup:
            lines += ["", f"{area.capitalize()} — {section.status.replace('_', ' ')}"]
            for paragraph in section.writeup.paragraphs:
                lines += [paragraph.label + ": " + paragraph.text]
            lines += [
                "Evidence IDs (reading order): "
                + (
                    ", ".join(section.writeup.evidence_ids)
                    or "No reviewed source cited; see stated limitations."
                )
            ]
            continue
        lines += [
            "",
            f"{area.capitalize()} — {section.status.replace('_', ' ')}",
            ("Partial conclusion: " if section.financial_coverage else "") + section.conclusion,
        ]
        if section.character_coverage:
            coverage = section.character_coverage
            lines += ["Evidenced"]
            lines += [
                f"{item.summary} [{item.evidence_id}] {item.source_url}"
                for item in coverage.evidenced
            ]
            if not coverage.evidenced:
                lines.append("No reviewed Character sources available.")
            lines += [
                "Unchecked — not adverse findings",
                *coverage.unchecked,
                "Analyst judgement — " + coverage.judgement_status,
                coverage.analyst_judgement,
            ]
        if section.financial_coverage:
            coverage = section.financial_coverage
            if coverage.supplied_inputs:
                lines += ["Supplied inputs — not independently verified"]
                lines += [
                    f"{item.provenance.replace('_', ' ')}: {item.summary} {item.source_reference}"
                    for item in coverage.supplied_inputs
                ]
            lines += ["Evidenced findings"]
            lines += [
                f"{item.category.capitalize()} · {item.scope}: {item.summary} [{', '.join(item.evidence_ids)}]"
                for item in coverage.evidenced_findings
            ]
            if not coverage.evidenced_findings:
                lines.append("No reviewed source findings available.")
            lines += [
                "Unchecked — not adverse findings",
                *coverage.unchecked,
                "Analyst judgement — " + coverage.judgement_status,
                coverage.analyst_judgement,
            ]
        for evidence in section.evidence:
            lines.append(
                f"[{evidence.evidence_id}] {evidence.scope} · {evidence.period}: {evidence.summary} {evidence.source_url}"
            )
        lines += [f"Risk: {risk}" for risk in section.risks]
        lines += [f"Required: {gap}" for gap in section.missing_information]
        if section.analyst_review:
            review = section.analyst_review
            lines.append(
                f"Analyst review {'confirmed' if review.reviewed else 'unconfirmed'}: {review.source_reference} [{', '.join(review.evidence_ids)}]"
            )
    return lines
