"""Versioned sector knowledge and conservative metric coverage for credit memos."""

import hashlib
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .peer_models import ratio_denominator

ROOT = Path(__file__).parent / "knowledge" / "credit"
Profile = Literal[
    "general_corporate", "banking", "insurance", "insurance_life", "insurance_nonlife", "software"
]


class KnowledgeModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class MetricDefinition(KnowledgeModel):
    id: str
    inputs: list[str] = Field(min_length=1, max_length=3)
    profiles: list[Profile]
    formula: Literal["divide", "published"]
    unit: Literal["times", "percent", "GBP", "months"]
    areas: list[Literal["ability", "means", "amount", "repayment"]]
    limitation: str


class Catalogue(KnowledgeModel):
    version: int
    metrics: list[MetricDefinition]


class ProfileSelection(KnowledgeModel):
    profile: Profile = "general_corporate"
    status: Literal["supported", "unresolved", "conflicting"] = "unresolved"
    candidate: Profile | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    reason: str


class MetricResult(KnowledgeModel):
    metric: str
    status: Literal[
        "calculated",
        "published",
        "missing_inputs",
        "not_applicable",
        "needs_source_validation",
        "applicability_unresolved",
    ]
    scope: Literal["company", "group"]
    period: date | None = None
    currency: str | None = None
    value: Decimal | None = None
    unit: str
    formula: str
    evidence_ids: list[str] = Field(default_factory=list)
    missing_inputs: list[str] = Field(default_factory=list)
    limitation: str
    areas: list[str]
    entity_number: str | None = None
    reporting_basis: str | None = None
    averaging_window: str | None = None
    source_url: str | None = None
    document_sha256: str | None = None


class CreditKnowledge(KnowledgeModel):
    version: int
    digest: str
    selection: ProfileSelection
    guidance: str
    metrics: list[MetricResult]
    graph_snapshot: str | None = None


def catalogue():
    data = Catalogue.model_validate_json((ROOT / "metrics.json").read_text(encoding="utf-8"))
    if len({m.id for m in data.metrics}) != len(data.metrics):
        raise ValueError("Duplicate metric definitions")
    return data


def select_profile(facts, company):
    # Distinctive reviewed borrower financial inputs support a reporting profile,
    # not a claim that the borrower holds any particular regulatory authorisation.
    own = [r for r in facts if r.get("scope") == "company"]
    latest = max((r.get("period", "") for r in own), default="")
    own = [r for r in own if r.get("period") == latest]
    bank = [r for r in own if r.get("metric") in {"customer_loans", "customer_deposits"}]
    insurer = [
        r for r in own if r.get("metric") in {"insurance_contract_liabilities", "insurance_revenue"}
    ]
    if len({r["metric"] for r in bank}) == 2 and len({r["metric"] for r in insurer}) == 2:
        return ProfileSelection(
            status="conflicting",
            reason="Conflicting borrower sector indicators; use general guidance pending review.",
        )
    for profile, indicators in [("banking", bank), ("insurance", insurer)]:
        if len({r["metric"] for r in indicators}) == 2:
            return ProfileSelection(
                profile=profile,
                status="supported",
                evidence_ids=[r["id"] for r in indicators],
                reason="Reporting profile supported by reviewed borrower financial indicators; regulatory authorisation and insurance subtype are not inferred.",
            )
    codes = {str(c) for c in company.get("sic_codes", [])}
    candidate = (
        "banking"
        if codes & {"64191", "64192"}
        else "insurance"
        if codes & {"65110", "65120", "65201", "65202"}
        else "software"
        if codes & {"58210", "58290", "62012"}
        else None
    )
    return ProfileSelection(
        candidate=candidate,
        reason="General guidance only. SIC is a research hint, not verified business-model evidence; specialised applicability remains unresolved.",
    )


def evaluate_metric(spec, facts, scope, profile):
    base = dict(
        metric=spec.id,
        scope=scope,
        unit=spec.unit,
        formula=spec.formula,
        limitation=spec.limitation,
        areas=spec.areas,
    )
    if profile not in spec.profiles:
        return MetricResult(**base, status="not_applicable")
    own = [r for r in facts if r.get("scope") == scope]
    period = max((r.get("period", "") for r in own), default=None)
    selected = []
    missing = []
    for name in spec.inputs:
        matches = [r for r in own if r.get("period") == period and r.get("metric") == name]
        if len(matches) != 1:
            missing.append(name)
        else:
            selected.append(matches[0])
    if missing:
        return MetricResult(**base, status="missing_inputs", period=period, missing_inputs=missing)
    ids = [r["id"] for r in selected]
    if spec.formula == "published":
        return MetricResult(
            **base, status="needs_source_validation", period=period, evidence_ids=ids
        )
    try:
        if (
            len(selected) != 2
            or len(
                {
                    (
                        r["currency"],
                        r["url"].partition("#")[0],
                        r.get("accounting_basis", "reported"),
                    )
                    for r in selected
                }
            )
            != 1
        ):
            raise ValueError("Incompatible source, currency or basis")
        values = []
        for r in selected:
            value = Decimal(str(r["value"]))
            scale = Decimal(str(r["scale"]))
            if not value.is_finite() or not scale.is_finite() or scale <= 0:
                raise ValueError("Invalid numeric input")
            if r["metric"] == "current_liabilities":
                value = ratio_denominator(
                    r["metric"],
                    value,
                    r.get("source_text"),
                    r.get("source_label"),
                    r.get("excerpt", ""),
                )
            if (
                r["metric"]
                in {
                    "interest_bearing_debt",
                    "customer_loans",
                    "customer_deposits",
                    "current_assets",
                    "total_assets",
                }
                and value < 0
            ):
                raise ValueError("Unexpected negative balance; source reconciliation required")
            values.append(value * scale)
        if values[1] <= 0:
            raise ValueError("Nonpositive denominator")
        value = values[0] / values[1] * (100 if spec.unit == "percent" else 1)
    except (ValueError, ArithmeticError, KeyError, TypeError):
        return MetricResult(
            **base, status="needs_source_validation", period=period, evidence_ids=ids
        )
    return MetricResult(
        **base,
        status="calculated",
        period=period,
        currency=selected[0]["currency"],
        value=value,
        evidence_ids=ids,
    )


def build_knowledge(company, facts, rows=(), reviews=None):
    definitions = catalogue()
    selection = select_profile(facts, company)
    from .business_profiles import BusinessProfile
    from .evidence_graph import filing_identity

    profiles = []
    for row in rows:
        if (
            not row.get("business_profile")
            or not reviews
            or not (review := reviews.get(row["id"]))
            or review.status != "confirmed"
        ):
            continue
        try:
            profile = BusinessProfile.model_validate(row["business_profile"])
            number, _ = filing_identity(row["url"])
            if (
                profile.status != "supported"
                or profile.company_number != number
                or number != company["company_number"]
                or row.get("scope") != "company"
                or row.get("period") != profile.period
            ):
                continue
            if not any(
                e.quotation == row.get("excerpt") and e.page == row.get("page")
                for e in profile.evidence
            ):
                continue
            profiles.append((profile, row["id"]))
        except ValueError:
            continue
    if profiles:
        latest = max(p.period for p, _ in profiles)
        profiles = [(p, e) for p, e in profiles if p.period == latest]
        kinds = {p.profile for p, _ in profiles}
        if len(kinds) == 1:
            selected = (
                "insurance" if next(iter(kinds)) == "insurance_carrier" else "general_corporate"
            )
            selection = ProfileSelection(
                profile=selected,
                status="supported",
                evidence_ids=[e for _, e in profiles],
                reason="Reviewed filing activity profile; insurance brokers/services use corporate measures, not carrier solvency.",
            )
        else:
            selection = ProfileSelection(
                status="conflicting",
                reason="Conflicting reviewed activity profiles; specialist applicability unresolved.",
            )
    text = (ROOT / "sectors" / (selection.profile + ".md")).read_text(encoding="utf-8")
    if selection.candidate:
        text += "\nProvisional research guidance only; business model not verified:\n" + (
            ROOT / "sectors" / (selection.candidate + ".md")
        ).read_text(encoding="utf-8")
    # The catalogue is code-validated; runbooks are bounded advisory context.
    if len(text) > 4000:
        raise ValueError("Sector guidance exceeds context budget")
    results = [
        evaluate_metric(m, facts, scope, selection.profile)
        for scope in ["company", "group"]
        for m in definitions.metrics
    ]
    for result, spec in zip(results, definitions.metrics * 2, strict=True):
        if spec.formula == "published" and result.status != "not_applicable":
            apply_published(result, rows, reviews or {}, company["company_number"])
    if selection.status != "supported":
        for result in results:
            if result.status == "not_applicable":
                result.status = "applicability_unresolved"
    elif selection.profile == "insurance":
        for result in results:
            if result.metric == "combined_ratio":
                result.status = "applicability_unresolved"
    return CreditKnowledge(
        version=definitions.version,
        digest=hashlib.sha256((definitions.model_dump_json() + text).encode()).hexdigest(),
        selection=selection,
        guidance=text,
        metrics=results,
    )


def apply_published(result, rows, reviews, number):
    from .regulatory_evidence import reviewed_observation

    observations = []
    invalid = []
    for row in rows:
        if (
            row.get("kind") != "regulatory"
            or row.get("metric") != result.metric
            or row.get("scope") != result.scope
        ):
            continue
        review = reviews.get(row["id"])
        if not review or review.status != "confirmed":
            continue
        try:
            observation = reviewed_observation(row)
            if observation.entity_number != number:
                raise ValueError("Another issuer")
            observations.append((row["id"], observation))
        except (ValueError, KeyError):
            invalid.append(row["id"])
    if invalid:
        result.status = "needs_source_validation"
        result.evidence_ids = invalid
        return
    if not observations:
        return
    latest = max(o.fact.period for _, o in observations)
    selected = [(eid, o) for eid, o in observations if o.fact.period == latest]
    result.period = latest
    result.evidence_ids = [eid for eid, _ in selected]
    signatures = {
        (o.fact.value, o.fact.reporting_basis, getattr(o.fact, "averaging_window", None))
        for _, o in selected
    }
    observation = selected[0][1]
    fact = observation.fact
    if (
        len(signatures) != 1
        or fact.reporting_basis in {"unspecified", "period_end_unspecified"}
        or (fact.reporting_basis == "average" and not fact.averaging_window)
    ):
        result.status = "needs_source_validation"
        return
    result.status = "published"
    result.value = fact.value
    result.unit = "percent"
    result.entity_number = observation.entity_number
    result.reporting_basis = fact.reporting_basis
    result.averaging_window = getattr(fact, "averaging_window", None)
    result.source_url = str(observation.source_url)
    result.document_sha256 = observation.document_sha256
    result.missing_inputs = []
    result.limitation += (
        f" Entity {observation.entity_number}; {fact.scope}; basis: {fact.reporting_basis}"
    )
    if result.averaging_window:
        result.limitation += f" ({result.averaging_window})"
    result.limitation += "."


def persist_metrics(knowledge, rows, reviews):
    """Store derived results with input edges; failed persistence never validates evidence."""
    import sqlite3

    from .credit_memo_inputs import EvidenceReview
    from .evidence_graph import EvidenceGraph

    indexed = {r["id"]: r for r in rows}
    derived = []
    statuses = dict(reviews)
    for result in knowledge.metrics:
        if result.status != "calculated" or not result.evidence_ids:
            continue
        source = indexed[result.evidence_ids[0]]
        eid = "knowledge_" + result.metric + "_" + result.scope + "_" + str(result.period)
        derived.append(
            {
                **source,
                "id": eid,
                "kind": "calculation",
                "metric": result.metric,
                "value": str(result.value),
                "scale": 1,
                "unit": result.unit,
                "inputs": result.evidence_ids,
                "formula": result.formula,
                "excerpt": result.limitation,
                "knowledge_digest": knowledge.digest,
            }
        )
        statuses[eid] = EvidenceReview(
            status="confirmed",
            reason="Calculated from reviewed inputs by the versioned metric catalogue; not a separate source observation.",
        )
    if not derived and not any(r.get("kind") == "regulatory" for r in rows):
        return
    try:
        with EvidenceGraph() as graph:
            snapshot = graph.ingest(list(rows) + derived, statuses)
            if any(r["id"] not in graph.skipped for r in derived) or any(
                r.get("kind") == "regulatory" and r["id"] not in graph.skipped for r in rows
            ):
                knowledge.graph_snapshot = snapshot
    except (sqlite3.Error, OSError):
        pass
