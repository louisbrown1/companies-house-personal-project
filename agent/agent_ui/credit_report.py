"""Credit-led presentation of validated history and evidence-bound interpretations."""

from pydantic import BaseModel, ConfigDict, Field

from .dashboard import Dashboard, build_dashboard


class CreditParagraph(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str
    text: str
    evidence_ids: list[str] = Field(default_factory=list)


class CreditReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    credit_view: str
    strengths: list[CreditParagraph]
    concerns: list[CreditParagraph]
    movements: list[CreditParagraph]
    group_movements: list[CreditParagraph] = Field(default_factory=list)
    liquidity: CreditParagraph
    decision_requirements: list[str]
    comparison_basis: str
    dashboard: Dashboard = Field(default_factory=Dashboard)


def amount_text(value, unit, currency="GBP"):
    if value is None:
        return "unavailable"
    if unit == "GBP":
        symbol = "£" if currency == "GBP" else currency + " "
        return (
            f"{symbol}{value:,.0f}" if abs(value) < 1000000 else f"{symbol}{value / 1000000:,.1f}m"
        )
    return f"{value:.2f}" + ("%" if unit == "%" else "×")


def movement_paragraph(series, movement):
    metric = series.metric.replace("_", " ")
    title = metric.capitalize()
    if movement.status == "withheld":
        return CreditParagraph(
            title=title + " comparison withheld",
            text=movement.qualification,
            evidence_ids=movement.evidence_ids,
        )
    old = next(p for p in series.points if p.period == movement.previous)
    new = next(p for p in series.points if p.period == movement.latest)
    change = movement.absolute_change
    direction = "increased" if change > 0 else "decreased" if change < 0 else "was unchanged"
    difference = (
        f"{abs(change):.2f} percentage points"
        if movement.unit == "percentage points"
        else amount_text(abs(change), series.unit, series.currency)
    )
    sentence = f"{metric.capitalize()} {direction}" + (f" by {difference}" if change else "")
    if movement.percentage_change is not None:
        sentence += f" ({abs(movement.percentage_change):.2f}%)"
    sentence += f", from {amount_text(movement.previous_value if movement.previous_value is not None else old.value, series.unit, series.currency)} at {old.period} to {amount_text(movement.latest_value if movement.latest_value is not None else new.value, series.unit, series.currency)} at {new.period}."
    text = " ".join(
        [
            sentence,
            *movement.explanations,
            *[
                (
                    "Reviewed context (not an established cause): " + r.interpretation
                    if r.review_status == "confirmed" and r.interpretation
                    else "Related disclosure for review (not an established cause): "
                    + r.metric.replace("_", " ")
                )
                + f" [{r.evidence_id}]."
                for r in movement.related_disclosures
            ],
            movement.implication,
            movement.qualification,
        ]
    )
    return CreditParagraph(
        title=title + " " + direction,
        text=text,
        evidence_ids=list(
            dict.fromkeys(
                movement.evidence_ids
                + movement.explanation_ids
                + [r.evidence_id for r in movement.related_disclosures]
            )
        ),
    )


def reviewed_profit_limitations(history, rows, reviews):
    """Show source-verified standalone disclosures even without an income statement."""
    indexed = {r["id"]: r for r in rows}
    contexts = set()
    for series in history.series:
        if series.scope != "company" or not series.movements:
            continue
        movement = series.movements[-1]
        hashes = {indexed.get(e, {}).get("source_pdf_sha256") for e in movement.evidence_ids}
        if len(hashes) == 1 and None not in hashes:
            contexts.add((movement.source_filing_url, str(movement.latest), next(iter(hashes))))
    paragraphs = []
    for row in rows:
        review = reviews.get(row["id"])
        if (
            row.get("metric") != "profit_disclosure_limitations"
            or row.get("scope") != "company"
            or not review
            or review.status != "confirmed"
            or not review.reason
            or not row.get("source_pdf_sha256")
            or row.get("source_verification", {}).get("sha256") != row["source_pdf_sha256"]
            or (row.get("url", "").split("#")[0], row.get("period"), row["source_pdf_sha256"])
            not in contexts
        ):
            continue
        paragraphs.append(
            CreditParagraph(
                title="Standalone company: profit disclosure and limits",
                text=review.reason,
                evidence_ids=[row["id"]],
            )
        )
    return paragraphs[:3]


def build_credit_report(assessment, history, facility, *, rows=(), reviews=None):
    candidates = {
        s.metric: s
        for s in history.series
        if s.scope == "company"
        and s.currency == "GBP"
        and s.accounting_basis == "reported"
        and s.movements
    }
    paragraphs = []
    for metric in (
        "net_interest_income",
        "total_income",
        "profit_before_tax",
        "profit_after_tax",
        "loan_impairment_expense",
        "revenue",
        "operating_profit",
        "operating_margin",
        "operating_cash_flow",
        "cash",
        "customer_loans",
        "customer_deposits",
        "loan_deposit_ratio",
        "equity_assets_ratio",
    ):
        if metric in candidates:
            s = candidates[metric]
            paragraph = movement_paragraph(s, s.movements[-1])
            paragraph.title = "Standalone company: " + paragraph.title
            paragraphs.append(paragraph)
    paragraphs.extend(reviewed_profit_limitations(history, rows, reviews or {}))
    group_paragraphs = []
    for s in history.series:
        if (
            s.scope == "group"
            and s.currency == "GBP"
            and s.accounting_basis == "reported"
            and s.movements
            and s.metric
            in {
                "net_interest_income",
                "total_income",
                "profit_before_tax",
                "profit_after_tax",
                "customer_loans",
                "customer_deposits",
                "cash",
                "operating_cash_flow",
            }
        ):
            paragraph = movement_paragraph(s, s.movements[-1])
            paragraph.title = "Group context: " + paragraph.title
            paragraph.text = (
                "Consolidated group only; not the standalone borrower. " + paragraph.text
            )
            group_paragraphs.append(paragraph)
    group_series = {
        s.metric: s
        for s in history.series
        if s.scope == "group"
        and s.currency == "GBP"
        and s.accounting_basis == "reported"
        and s.movements
    }
    if "total_income" in group_series and "profit_before_tax" in group_series:
        income = group_series["total_income"].movements[-1]
        earnings = group_series["profit_before_tax"].movements[-1]
        if (
            income.source_filing_url
            and income.source_filing_url == earnings.source_filing_url
            and (income.previous, income.latest) == (earnings.previous, earnings.latest)
            and income.absolute_change is not None
            and earnings.absolute_change is not None
            and income.absolute_change > 0
            and earnings.absolute_change < 0
        ):
            group_paragraphs.insert(
                0,
                CreditParagraph(
                    title="Group context: income growth did not lift profit",
                    text="Consolidated group only; not the standalone borrower. Income rose while pre-tax profit fell in the same filing's comparison. Higher income therefore did not translate into stronger pre-tax earnings. "
                    + (
                        "The reviewed profit discussion below distinguishes the numerical reconciliation from management's account of the drivers."
                        if earnings.explanation_ids
                        else "Review costs, impairment charges and exceptional items to establish the drivers; the two totals alone do not explain them."
                    ),
                    evidence_ids=list(dict.fromkeys(income.evidence_ids + earnings.evidence_ids)),
                ),
            )
    lead = ""
    revenue = candidates.get("revenue")
    profit = candidates.get("operating_profit")
    if revenue and profit:
        a, b = revenue.movements[-1], profit.movements[-1]
        if (
            a.latest == b.latest
            and a.previous == b.previous
            and a.absolute_change is not None
            and b.absolute_change is not None
            and a.absolute_change > 0
            and b.absolute_change < 0
        ):
            lead = "Revenue growth has not translated into stronger operating earnings. "
    funding = candidates.get("loan_deposit_ratio")
    if funding:
        movement = funding.movements[-1]
        if movement.status == "comparable" and movement.absolute_change:
            direction = "more" if movement.absolute_change > 0 else "less"
            lead += (
                f"The standalone bank had {direction} customer lending relative to customer deposits: "
                f"loans-to-deposits moved from {movement.previous_value:.2f}% to {movement.latest_value:.2f}%. "
                "This is a funding-mix indicator, not a regulatory liquidity assessment. "
            )
    view = lead + assessment.summary
    if facility is not None:
        amount = f"£{facility.amount_gbp:,.0f}" if facility.amount_gbp else "an unspecified amount"
        view = (
            f"{assessment.recommendation} for the proposed {amount} {facility.facility_type.lower()}. "
            + view
        )

    def findings(category):
        return [
            CreditParagraph(
                title="Credit strength" if category == "strength" else "Credit concern",
                text=f.reason,
                evidence_ids=f.evidence_ids,
            )
            for f in assessment.findings
            if f.category == category
        ][:3]

    liquidity = []
    ids = []
    banking = any(s.metric in {"customer_loans", "customer_deposits"} for s in history.series)
    liquidity_metrics = (
        ("customer_deposits", "loan_deposit_ratio", "equity_assets_ratio")
        if banking
        else ("cash", "operating_cash_flow", "current_ratio")
    )
    for metric in liquidity_metrics:
        s = candidates.get(metric)
        if s and s.points[-1].value is not None:
            p = s.points[-1]
            liquidity.append(
                f"{metric.replace('_', ' ').capitalize()} was {amount_text(p.value, s.unit)} at {p.period}."
            )
            ids += p.evidence_ids
    liquidity.append(
        "Loans-to-deposits describes the relationship between customer lending and deposit funding; it is not LCR or NSFR. Accounting equity-to-assets is not CET1. Assess deposit stability, wholesale funding, asset quality and regulatory liquidity and capital within the bank's own perimeter. Group resources cannot be assumed available to the borrower."
        if banking
        else "These historical measures do not establish unrestricted cash or undrawn committed facilities today. Reconcile lease and debt service, capital expenditure, distributions and group transfers, and test monthly peak borrowing and clean-down against current forecasts."
    )
    return CreditReport(
        dashboard=build_dashboard(history, rows),
        credit_view=view,
        strengths=findings("strength"),
        concerns=findings("risk"),
        movements=paragraphs,
        group_movements=group_paragraphs,
        liquidity=CreditParagraph(
            title="Liquidity and repayment",
            text=" ".join(liquidity),
            evidence_ids=list(dict.fromkeys(ids)),
        ),
        decision_requirements=assessment.required_information,
        comparison_basis="Historical filed accounts only. Company and group, currencies and accounting bases remain separate. Later reviewed comparatives may replace earlier values; source versions are retained. Qualified changes are as-filed, not annualised. No forecast or lender threshold is inferred.",
    )


def render_credit_report(report, history):
    lines = ["Credit view", report.credit_view, "", report.comparison_basis]
    for heading, items in [
        ("Credit strengths", report.strengths),
        ("Credit concerns", report.concerns),
    ]:
        lines += ["", heading]
        lines += [p.text + " [" + ", ".join(p.evidence_ids) + "]" for p in items] or [
            "No validated finding available for this heading."
        ]
    lines += ["", "Multi-year financial indicators"]
    for series in history.series:
        values = " | ".join(
            f"{p.period}: {amount_text(p.value, series.unit, series.currency)}"
            + (" (revised comparative)" if p.status == "revised_comparative" else "")
            for p in series.points
        )
        ids = list(dict.fromkeys(e for p in series.points for e in p.evidence_ids))
        lines.append(
            f"{series.scope} · {series.accounting_basis} · {series.currency} · {series.metric.replace('_', ' ')}: {values} [{', '.join(ids)}]"
        )
    for paragraph in [*report.movements, *report.group_movements, report.liquidity]:
        lines += [
            "",
            paragraph.title,
            paragraph.text,
            "Evidence IDs (reading order): " + ", ".join(paragraph.evidence_ids),
        ]
    return lines
