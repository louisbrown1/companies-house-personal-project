"""Evidence-bound credit screening; historical accounts cannot prove future repayment."""

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .campari import RUNBOOKS, CampariAssessment, build_campari, load_runbook, render_campari
from .credit_knowledge import CreditKnowledge
from .credit_report import CreditReport, build_credit_report, render_credit_report
from .financial_history import FinancialHistory, build_financial_history
from .financial_movements import explain_movements
from .memo_context import MemoContext
from .peer_models import ratio_denominator
from .registry_relationships import RegistryCheck


class AssessmentModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)


class AssessmentFinding(AssessmentModel):
    category: Literal["strength", "risk", "gap", "context"]
    reason: str
    evidence_ids: list[str] = Field(default_factory=list)


class RepaymentCase(AssessmentModel):
    """Analyst-reviewed forecast inputs, separate from extracted historical facts."""

    forecast_source: str = Field(min_length=1, max_length=1000)
    policy_source: str = Field(min_length=1, max_length=1000)
    horizon_months: int = Field(gt=0, le=600)
    cash_available_gbp: Decimal = Field(max_digits=18, decimal_places=2)
    downside_cash_available_gbp: Decimal = Field(max_digits=18, decimal_places=2)
    total_debt_service_gbp: Decimal = Field(gt=0, max_digits=18, decimal_places=2)
    minimum_dscr: Decimal = Field(ge=1, le=100)
    reviewed: bool = False
    runbook_checks: str = Field(min_length=1, max_length=4000)
    conditions: str = Field(default="", max_length=2000)


def repayment_recommendation(case, facility, has_gaps):
    """No default lending threshold: the analyst supplies documented lender policy."""
    if (
        not case
        or not case.reviewed
        or has_gaps
        or not facility.amount_gbp
        or not facility.tenor_months
        or not facility.repayment
        or case.horizon_months < facility.tenor_months
    ):
        return "Defer pending information"
    base = case.cash_available_gbp / case.total_debt_service_gbp
    downside = case.downside_cash_available_gbp / case.total_debt_service_gbp
    if base < 1:
        return "Recommend decline"
    if min(base, downside) < case.minimum_dscr:
        return "Defer pending information"
    return "Support subject to conditions" if case.conditions.strip() else "Support approval"


class AssessmentCalculation(AssessmentModel):
    metric: str
    value: Decimal
    unit: Literal["GBP", "times"]
    formula: str
    period: date
    scope: Literal["company"] = "company"
    evidence_ids: list[str]
    limitation: str


class CreditAssessment(AssessmentModel):
    knowledge: CreditKnowledge | None = None
    recommendation: Literal[
        "Support approval",
        "Support subject to conditions",
        "Defer pending information",
        "Recommend decline",
    ]
    summary: str
    runbook: str
    assessed_on: date
    findings: list[AssessmentFinding]
    calculations: list[AssessmentCalculation]
    required_information: list[str]
    campari: CampariAssessment
    financial_history: FinancialHistory | None = None
    credit_report: CreditReport | None = None
    registry_checks: list[RegistryCheck] = Field(default_factory=list)
    memo_context: MemoContext | None = None
    decision_authority: str = (
        "Decision support only; final credit decision belongs to the reviewer."
    )


def assess_credit(facility, facts, rows, reviews, *, today=None):
    """Use reviewed borrower facts only; never infer a forecast or lender policy."""
    today = today or date.today()
    runbook = RUNBOOKS[facility.facility_type]
    guidance = load_runbook(facility.facility_type)
    findings = []
    calculations = []
    requirements = (
        guidance.amount
        + guidance.repayment
        + [
            "Current management accounts and a reconciled borrower cash-flow forecast, including downside assumptions.",
            "Existing and proposed principal, interest, lease payments and capital expenditure, with timing and no double counting.",
            "Lender credit policy, covenant thresholds, security ranking and any restrictions on borrower cash.",
        ]
    )
    borrower = [r for r in facts if r["scope"] == "company" and r.get("currency") == "GBP"]
    # The latest known filing remains the target even if its figures were not accepted.
    known_borrower = [
        r
        for r in rows
        if not r.get("kind") and r.get("scope") == "company" and r.get("currency") == "GBP"
    ]
    period = max((r["period"] for r in known_borrower + borrower), default=None)
    if any(r["id"] not in reviews for r in rows):
        findings.append(
            AssessmentFinding(
                category="gap",
                reason="Some report evidence is still unreviewed; review or explicitly exclude it with a reason before an approval recommendation.",
            )
        )
    if not period:
        findings.append(
            AssessmentFinding(
                category="gap",
                reason="No reviewed GBP borrower financial figures; group figures cannot establish borrower repayment capacity.",
            )
        )
    selected = {}
    for metric in (
        "operating_cash_flow",
        "cash",
        "operating_profit",
        "current_assets",
        "current_liabilities",
    ):
        matches = [r for r in borrower if r["period"] == period and r["metric"] == metric]
        if len(matches) == 1:
            row = matches[0]
            value = Decimal(str(row["value"])) * Decimal(str(row["scale"]))
            if value.is_finite() and Decimal(str(row["scale"])) > 0:
                selected[metric] = (row, value)
        elif len(matches) > 1:
            findings.append(
                AssessmentFinding(
                    category="gap",
                    reason=f"Ambiguous {metric.replace('_', ' ')} inputs; calculation withheld.",
                    evidence_ids=[r["id"] for r in matches],
                )
            )
    if period and (
        date.fromisoformat(period) > today or (today - date.fromisoformat(period)).days > 548
    ):
        findings.append(
            AssessmentFinding(
                category="gap",
                reason=f"Reporting date {period} is future-dated or more than 18 months old; obtain current evidence.",
            )
        )
    for metric, label in (
        ("operating_cash_flow", "Operating cash flow"),
        ("operating_profit", "Operating profit"),
    ):
        if metric in selected:
            row, value = selected[metric]
            findings.append(
                AssessmentFinding(
                    category="risk" if value <= 0 else "strength",
                    reason=f"{label} was £{value:,.2f} at {period}. "
                    + (
                        "This weakens the historical repayment case."
                        if value <= 0
                        else "This supports the historical trading picture but does not establish cash available for debt service."
                    ),
                    evidence_ids=[row["id"]],
                )
            )
    if "operating_cash_flow" not in selected:
        findings.append(
            AssessmentFinding(
                category="gap",
                reason="Borrower operating cash flow is missing or ambiguous for the latest reviewed period; profit is not a substitute.",
            )
        )
    if facility.amount_gbp and "operating_cash_flow" in selected:
        row, value = selected["operating_cash_flow"]
        calculations.append(
            AssessmentCalculation(
                metric="Historical operating cash flow / requested facility",
                value=value / facility.amount_gbp,
                unit="times",
                formula="operating_cash_flow × printed scale / requested amount GBP",
                period=period,
                evidence_ids=[row["id"]],
                limitation="Historical scale comparison only, not DSCR, forecast headroom or an assumption that the facility repays annually.",
            )
        )
    if facility.amount_gbp and "current_assets" in selected:
        asset, value = selected["current_assets"]
        if value > 0:
            calculations.append(
                AssessmentCalculation(
                    metric="Requested facility / current assets",
                    value=facility.amount_gbp / value,
                    unit="times",
                    formula="requested amount GBP / (company current assets × printed scale)",
                    period=period,
                    evidence_ids=[asset["id"]],
                    limitation="Historical scale only; not a lending limit, funding requirement or debt-service coverage ratio.",
                )
            )
    if "current_assets" in selected and "current_liabilities" in selected:
        asset, a = selected["current_assets"]
        liability, _ = selected["current_liabilities"]
        if asset["url"].partition("#")[0] == liability["url"].partition("#")[0]:
            try:
                b = (
                    ratio_denominator(
                        "current_liabilities",
                        Decimal(liability["value"]),
                        liability.get("source_text"),
                        liability.get("source_label"),
                        liability["excerpt"],
                    )
                    * liability["scale"]
                )
                ratio = a / b
                calculations.append(
                    AssessmentCalculation(
                        metric="Net working capital",
                        value=a - b,
                        unit="GBP",
                        formula="current assets - source-validated current liabilities magnitude",
                        period=period,
                        evidence_ids=[asset["id"], liability["id"]],
                        limitation="Historical year-end balance; not unrestricted cash or a test of insolvency.",
                    )
                )
                calculations.append(
                    AssessmentCalculation(
                        metric="Current ratio",
                        value=ratio,
                        unit="times",
                        formula="current_assets / source-validated current_liabilities magnitude",
                        period=period,
                        evidence_ids=[asset["id"], liability["id"]],
                        limitation="Year-end liquidity; inventory may not convert to cash before liabilities fall due.",
                    )
                )
                findings.append(
                    AssessmentFinding(
                        category="risk" if ratio < 1 else "context",
                        reason=f"Current ratio is {ratio:.2f}×. "
                        + (
                            "Current liabilities exceed current assets; investigate the working-capital cycle."
                            if ratio < 1
                            else "Year-end asset cover does not prove liquidity at peak drawings."
                        ),
                        evidence_ids=[asset["id"], liability["id"]],
                    )
                )
            except (ValueError, ArithmeticError):
                findings.append(
                    AssessmentFinding(
                        category="gap",
                        reason="Current ratio withheld because the liability denominator is not source-validated.",
                    )
                )
    growth_facts = borrower + [
        r
        for r in rows
        if r.get("series_only")
        and r.get("scope") == "company"
        and reviews.get(r["id"])
        and reviews[r["id"]].status == "confirmed"
    ]
    for row in rows:
        review = reviews.get(row["id"])
        if (
            row.get("kind") == "calculation"
            and row.get("metric") == "operating_profit_growth"
            and review
            and review.status == "confirmed"
        ):
            inputs = [
                next(
                    (fact for fact in growth_facts if fact["id"] == eid),
                    None,
                )
                for eid in row.get("inputs", [])
            ]
            if len(inputs) == 2 and all(inputs):
                latest, previous = inputs
                prior_review = reviews.get(previous["id"])
                if (
                    latest["period"] == period
                    and previous["period"] < period
                    and prior_review
                    and prior_review.status != "corrected"
                ):
                    previous_value = Decimal(previous["value"]) * previous["scale"]
                    latest_value = Decimal(latest["value"]) * latest["scale"]
                    if previous_value > 0:
                        change = (latest_value / previous_value - 1) * 100
                        findings.append(
                            AssessmentFinding(
                                category="risk" if change < 0 else "context",
                                reason=f"Operating profit changed {change:+.2f}% between the reviewed periods. Test whether the forecast reflects the change in trading performance.",
                                evidence_ids=[latest["id"], previous["id"]],
                            )
                        )
        if (
            row.get("kind") not in {"note", "management"}
            or not review
            or review.status != "confirmed"
        ):
            continue
        scoped = row.get("scope") == "company" and row.get("period") == period
        findings.append(
            AssessmentFinding(
                category="context" if scoped else "gap",
                reason=(
                    "Reviewed borrower disclosure: "
                    if scoped
                    else "Disclosure cannot establish current borrower cash availability (scope or period differs): "
                )
                + row["excerpt"]
                + (
                    f" Analyst interpretation: {review.reason}"
                    if review.reason
                    else " Repayment impact needs analyst interpretation."
                ),
                evidence_ids=[row["id"]],
            )
        )
    if not facility.amount_gbp or not facility.tenor_months or not facility.repayment:
        requirements.append("Complete the facility amount, tenor and proposed repayment source.")
    case = facility.repayment_case
    recommendation = repayment_recommendation(
        case, facility, any(f.category == "gap" for f in findings)
    )
    if case and case.reviewed:
        for label, cash in (
            ("Base forecast DSCR", case.cash_available_gbp),
            ("Downside forecast DSCR", case.downside_cash_available_gbp),
        ):
            calculations.append(
                AssessmentCalculation(
                    metric=label,
                    value=cash / case.total_debt_service_gbp,
                    unit="times",
                    formula="analyst-reviewed cash available for debt service / total scheduled debt service",
                    period=today,
                    evidence_ids=[],
                    limitation=f"Analyst-supplied forecast, not extracted accounts: {case.forecast_source}. Horizon {case.horizon_months} months. Policy minimum {case.minimum_dscr}× ({case.policy_source}).",
                )
            )
        findings.append(
            AssessmentFinding(
                category="context", reason="Analyst-reviewed runbook checks: " + case.runbook_checks
            )
        )
        if case.conditions.strip():
            findings.append(
                AssessmentFinding(
                    category="context", reason="Conditions before drawdown: " + case.conditions
                )
            )
    findings.append(
        AssessmentFinding(
            category="gap" if recommendation == "Defer pending information" else "context",
            reason="Forecast debt-service capacity, peak borrowing headroom or lender policy compliance remain unresolved. Missing evidence is not evidence of inability to repay."
            if recommendation == "Defer pending information"
            else "Recommendation uses the analyst-reviewed forecast and documented policy inputs; these are not independently verified by the model.",
        )
    )
    campari = build_campari(facility, facts, rows, reviews, findings, calculations, recommendation)
    if recommendation.startswith("Support") and campari.decisive_areas:
        recommendation = "Defer pending information"
    for area in campari.decisive_areas:
        requirements.extend(getattr(campari, area).missing_information)
    summaries = {
        "Defer pending information": "The evidence does not yet resolve the material credit questions for the requested facility. Resolve the decisive CAMPARI areas and financial checks before recommending approval.",
        "Recommend decline": "The reviewed base forecast does not cover total scheduled debt service. Recommend declining the proposed structure; a revised amount or repayment structure requires reassessment.",
        "Support approval": "Reviewed base and downside forecasts meet the supplied coverage threshold and the analyst has documented completion of the facility runbook checks. The case supports approval, subject to the reviewer's final decision.",
        "Support subject to conditions": "Reviewed base and downside forecasts meet the supplied coverage threshold. Support is conditional on the documented conditions being satisfied before drawdown.",
    }
    assessment = CreditAssessment(
        recommendation=recommendation,
        summary=summaries[recommendation]
        + (
            " Unresolved CAMPARI areas: "
            + ", ".join(area.capitalize() for area in campari.decisive_areas)
            + "."
            if campari.decisive_areas
            else ""
        ),
        runbook=runbook,
        assessed_on=today,
        findings=findings,
        calculations=calculations,
        required_information=list(dict.fromkeys(requirements))
        if recommendation == "Defer pending information"
        else [],
        campari=campari,
    )
    from .registry_relationships import checks

    assessment.registry_checks = checks(rows, reviews)
    assessment.financial_history = explain_movements(
        build_financial_history(rows, reviews), rows, reviews
    )
    assessment.credit_report = build_credit_report(
        assessment, assessment.financial_history, facility, rows=rows, reviews=reviews
    )
    return assessment


def render_assessment(assessment):
    lines = ["Credit assessment", assessment.recommendation, assessment.summary, ""]
    if assessment.credit_report and assessment.financial_history:
        lines = render_credit_report(assessment.credit_report, assessment.financial_history)
    lines += render_campari(assessment.campari)
    for finding in assessment.findings:
        citation = " [" + ", ".join(finding.evidence_ids) + "]" if finding.evidence_ids else ""
        lines.append(f"{finding.category.capitalize()}: {finding.reason}{citation}")
    lines += ["", "Validated calculations"]
    for calc in assessment.calculations:
        lines.append(
            f"{calc.metric}: {calc.value:.2f}{'×' if calc.unit == 'times' else ' GBP'} · {calc.period} · company [{', '.join(calc.evidence_ids)}]. {calc.limitation}"
        )
    if assessment.knowledge:
        knowledge = assessment.knowledge
        lines += [
            "",
            "Sector metric coverage",
            f"Profile: {knowledge.selection.profile} ({knowledge.selection.status}). {knowledge.selection.reason}",
        ]
        for metric in knowledge.metrics:
            if metric.status in {"not_applicable", "applicability_unresolved"}:
                continue
            value = (
                f"{metric.value:.2f} {metric.unit}"
                if metric.value is not None
                else metric.status.replace("_", " ")
            )
            lines.append(
                f"{metric.scope} · {metric.metric.replace('_', ' ')} · {value} · {metric.period or 'period unavailable'} [{', '.join(metric.evidence_ids)}]. {metric.limitation}"
            )
    lines += [
        "",
        "Required before a credit decision",
        *[f"• {item}" for item in assessment.required_information],
        assessment.decision_authority,
        "",
    ]
    return lines
