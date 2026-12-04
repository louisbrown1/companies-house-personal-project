"""Facility terms, source evidence and forecast inputs retain distinct provenance."""

from .campari_coverage import CoverageFinding, FinancialCoverage, SuppliedInput


def facility_coverage(area, section, facility, accepted, calculations, questions):
    provenance = "hypothetical_request" if facility.hypothetical else "applicant_request"
    label = "Hypothetical" if facility.hypothetical else "Applicant-supplied"
    amount = f"£{facility.amount_gbp:,.2f}" if facility.amount_gbp else "Amount unspecified"
    tenor = f"{facility.tenor_months} months" if facility.tenor_months else "tenor unspecified"
    requested = {
        "purpose": f"{label} purpose: {facility.purpose}. Facility: {facility.facility_type}.",
        "amount": f"Requested {amount}; {tenor}; {facility.facility_type}.",
        "repayment": f"Proposed repayment source: {facility.repayment or 'Unspecified'}; {tenor}.",
        "insurance": f"Proposed protection: {facility.security or 'Unspecified'}.",
    }
    inputs = [SuppliedInput(provenance=provenance, summary=requested[area])]
    items = [
        CoverageFinding(
            category="context",
            summary=e.summary,
            evidence_ids=[e.evidence_id],
            scope="company" if e.scope == "company" else "mixed or unconfirmed",
        )
        for e in section.evidence
    ]
    limitations = {
        "purpose": "The intended use is stated, but reviewed historical trading and accounts notes do not verify the commercial justification, use of proceeds or fit of this facility to the operating cycle.",
        "amount": "The requested amount is not a validated funding requirement. Historical balances and cash flow provide scale context; they do not establish the peak funding gap or an appropriate facility limit.",
        "insurance": "Terms, availability, enforceability and ranking have not been verified. Published group funding or guarantees do not establish protection for this borrower and facility. Insurance includes security and other risk mitigants, not only insurance policies.",
        "repayment": section.conclusion,
    }
    judgement = {
        "purpose": "Decide whether the evidenced use of proceeds is appropriate, permitted and consistent with the borrower's operating cycle or investment plan.",
        "amount": "Assess the requested limit against a reconciled funding requirement, borrower contribution, existing facilities and downside headroom. Do not size lending from historical cash-flow multiples alone.",
        "repayment": "Assess the proposed repayment route against reviewed base/downside forecasts, monthly liquidity and all debt service. An analyst conclusion cannot override failed validated repayment checks.",
        "insurance": "Assess the adequacy of verified security, guarantees, covenants and contingency protections. For unsecured lending, document risk acceptance; proposed terms or group membership are not enforceable protection.",
    }
    indexed = {r["id"]: r for r in accepted}
    for calc in calculations:
        if area not in {"amount", "repayment"}:
            continue
        if (
            calc.metric == "Historical operating cash flow / requested facility"
            and calc.evidence_ids
            and all(
                eid in indexed and indexed[eid].get("scope") == "company"
                for eid in calc.evidence_ids
            )
        ):
            items.append(
                CoverageFinding(
                    category="calculation",
                    summary=f"{calc.metric}: {calc.value:.2f}× at {calc.period}. {calc.limitation}",
                    evidence_ids=calc.evidence_ids,
                    scope="company",
                )
            )
        elif (
            area == "repayment"
            and calc.metric in {"Base forecast DSCR", "Downside forecast DSCR"}
            and facility.repayment_case
            and facility.repayment_case.reviewed
        ):
            case = facility.repayment_case
            inputs.append(
                SuppliedInput(
                    provenance="analyst_reviewed_forecast",
                    summary=f"{calc.metric}: {calc.value:.2f}×. {calc.limitation}",
                    source_reference=f"Forecast: {case.forecast_source}; policy: {case.policy_source}",
                )
            )
    return FinancialCoverage(
        supplied_inputs=inputs,
        evidenced_findings=items,
        partial_conclusion=requested[area] + " " + limitations[area],
        unchecked=list(questions),
        analyst_judgement=judgement[area],
    )
