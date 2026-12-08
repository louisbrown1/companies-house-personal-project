"""Render a draft credit memo from its assessment and reviewed evidence."""

from decimal import Decimal

from .credit_assessment import render_assessment
from .credit_memo_evidence import calculated_value
from .peer_models import ratio_denominator


def liquidity_observation(facts):
    borrower = [r for r in facts if r["scope"] == "company"]
    if not borrower:
        return None
    period = max(r["period"] for r in borrower)
    inputs = []
    for metric in ("current_assets", "current_liabilities"):
        matches = [r for r in borrower if r["period"] == period and r["metric"] == metric]
        if len(matches) != 1:
            return None
        inputs.append(matches[0])
    assets, liabilities = inputs
    try:
        den = ratio_denominator(
            "current_liabilities",
            Decimal(liabilities["value"]),
            liabilities.get("source_text"),
            liabilities.get("source_label"),
            liabilities["excerpt"],
        )
    except ValueError:
        return None
    ratio = Decimal(assets["value"]) * assets["scale"] / (den * liabilities["scale"])
    return f"At {period}, the borrower had £{ratio:.2f} of current assets per £1 of current liabilities [{assets['id']}, {liabilities['id']}]. This year-end measure does not establish cash available at peak borrowing."


def render_memo(company, facility, assessment, rows, reviews, facts, analyst_view):
    amount = f"£{facility.amount_gbp:,.2f}" if facility.amount_gbp else "Amount unspecified"
    lines = [
        "Draft credit memo",
        f"{company['company_name']} ({company['company_number']})",
        "",
        *render_assessment(assessment),
        "Facility request"
        + (" (hypothetical)" if facility.hypothetical else " (applicant supplied)"),
        f"{facility.facility_type} · {amount} · {str(facility.tenor_months) + ' months' if facility.tenor_months else 'Tenor unspecified'}",
        facility.purpose,
        f"Proposed repayment: {facility.repayment or 'Unspecified'}",
        f"Proposed security: {facility.security or 'Unspecified'}",
        "",
        "Reviewed financial evidence",
    ]
    if not facts:
        lines.append("No financial figures have been accepted for this draft.")
    for r in facts:
        amount = Decimal(r["value"]) * r["scale"]
        printed_amount = f"(£{abs(amount):,.2f})" if amount < 0 else f"£{amount:,.2f}"
        review = reviews[r["id"]]
        correction = (
            f" · analyst correction: {review.reason}" if review.status == "corrected" else ""
        )
        lines.append(
            f"{r['scope'].capitalize()} · {r['period']} · {r['metric'].replace('_', ' ')} {printed_amount}{correction} [{r['id']}] {r['url']}"
        )
    lines += ["", "Repayment assessment"]
    accepted = {r["id"]: r for r in facts}
    accepted.update(
        {
            r["id"]: r
            for r in rows
            if r.get("series_only")
            and (review := reviews.get(r["id"]))
            and review.status == "confirmed"
        }
    )
    if not any(r.get("kind") == "calculation" for r in rows):
        observation = liquidity_observation(facts)
        if observation:
            lines.append(observation)
    for r in rows:
        review = reviews.get(r["id"])
        if not r.get("kind") or not review or review.status != "confirmed":
            continue
        citation = f"[{r['id']}] {r['url']}"
        label = r["metric"].replace("_", " ")
        if r["kind"] == "calculation":
            ids = r["inputs"]
            inputs = [accepted[i] for i in ids if i in accepted]
            value = calculated_value(r["metric"], inputs) if len(inputs) == len(ids) else None
            if (
                r["metric"].endswith("_growth")
                and reviews.get(ids[1])
                and reviews[ids[1]].status == "corrected"
            ):
                value = (
                    None  # A revised prior value needs reconciliation to the comparative column.
                )
            if value is None:
                lines.append(
                    f"{r['scope'].capitalize()} {label} ({r['period']}) withheld. Check both reviewed inputs and the denominator: {', '.join(ids)}."
                )
                continue
            lines.append(
                f"{r['scope'].capitalize()} {label} at {r['period']}: {value} ({', '.join(ids)}). {citation}"
            )
        else:
            source = {
                "regulatory": "Published regulatory disclosure",
                "management": "Management explanation",
                "registry": "Registry record",
                "research": "Management research",
            }.get(r["kind"], "Accounts note")
            page = f" · p. {r['page']}" if r.get("page") else ""
            lines.append(
                f"{source} · {r['scope']} · {r['period']}{page}: “{r['excerpt']}” {citation}"
            )
            if proof := r.get("scope_evidence"):
                basis = proof.get("issuer_header") or proof.get("basis") or "source review"
                lines.append(f"Scope evidence (p. {r['page']}, {basis}): {proof['quotation']}")
        if not review.reason and r["metric"] == "current_ratio":
            lines.append(
                "Year-end asset cover depends on the timing of stock sales, collections and payments."
            )
        if not review.reason and r["metric"] == "operating_margin":
            lines.append(
                "Operating profit measures earnings before financing and tax. Check how much converts to cash during the borrowing period."
            )
        if review.reason:
            lines.append(f"Analyst assessment: {review.reason}")
    if facility.facility_type in {"Overdraft", "Working-capital revolver"}:
        lines.append(
            "Request a monthly cash forecast showing inventory purchases, collections, peak drawings and subsequent repayment against the requested limit."
        )
    lines += [
        "Debt-service coverage is unassessed. Obtain forecast cash available for debt service and the scheduled interest and principal payments across all facilities."
        if not facility.repayment_case or not facility.repayment_case.reviewed
        else "Forecast debt-service coverage and its source limitations are set out in the credit assessment above.",
        "",
        "Analyst recommendation",
        analyst_view or "Pending analyst review.",
    ]
    return "\n".join(lines)
