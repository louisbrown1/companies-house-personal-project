"""Typed CAMPARI interpretations of validated historical calculations, not lending limits."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class CapacityFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str
    classification: Literal["supported_concern", "supported_strength", "capacity_not_established"]
    interpretation: str
    limitation: str
    decision_implication: str
    evidence_ids: list[str] = Field(default_factory=list)
    calculation_metrics: list[str] = Field(default_factory=list)
    guidance_reference: str = "EBA/GL/2020/06 §§128–131, 150–154; Annex 3"
    guidance_url: str = "https://www.eba.europa.eu/sites/default/files/document_library/Publications/Guidelines/2020/Guidelines%20on%20loan%20origination%20and%20monitoring/884283/EBA%20GL%202020%2006%20Final%20Report%20on%20GL%20on%20loan%20origination%20and%20monitoring.pdf"

    def narrative(self):
        label = self.classification.replace("_", " ").capitalize()
        return f"{label}: {self.interpretation} {self.limitation} {self.decision_implication}"


def capacity_findings(area, calculations, findings, facility):
    """Inputs have already passed borrower, review, period and source validation."""
    indexed = {c.metric: c for c in calculations}
    result = []
    if area == "means" and (c := indexed.get("Net working capital")):
        result.append(
            CapacityFinding(
                question="Do historical current resources cover current obligations?",
                classification="supported_concern" if c.value < 0 else "supported_strength",
                interpretation=f"At {c.period}, current assets {'fell short of' if c.value < 0 else 'covered'} current liabilities by £{abs(c.value):,.2f}.",
                limitation="Year-end working capital is not available cash. Interpret inventory, collection timing and supplier terms for this business; a deficit alone does not establish insolvency.",
                decision_implication="Reconcile the operating cycle and resources available at peak borrowing before supporting the facility.",
                evidence_ids=c.evidence_ids,
                calculation_metrics=[c.metric],
            )
        )
    if area == "amount" and (c := indexed.get("Requested facility / current assets")):
        result.append(
            CapacityFinding(
                question="Is the requested limit justified by the demonstrated funding requirement?",
                classification="capacity_not_established",
                interpretation=f"The requested £{facility.amount_gbp:,.2f} is {c.value:.2f} times company current assets at {c.period}.",
                limitation="This measures historical scale, not a maximum lending limit or a policy breach. Current assets are not the same as the funding requirement.",
                decision_implication="Reconcile the requested amount to evidenced peak funding needs and available facilities; this comparison alone cannot justify approval or decline.",
                evidence_ids=c.evidence_ids,
                calculation_metrics=[c.metric],
            )
        )
    if area == "repayment":
        cash = next((f for f in findings if f.reason.startswith("Operating cash flow was")), None)
        if cash:
            result.append(
                CapacityFinding(
                    question="Does historical cash generation support the repayment case?",
                    classification="supported_concern"
                    if cash.category == "risk"
                    else "supported_strength",
                    interpretation=cash.reason,
                    limitation="Operating cash flow precedes some competing uses of cash and does not establish total debt-service coverage.",
                    decision_implication="Assess existing and proposed debt service, capital expenditure and distributions, plus base and downside cash flows over the facility tenor.",
                    evidence_ids=cash.evidence_ids,
                )
            )
        else:
            result.append(
                CapacityFinding(
                    question="Does historical cash generation support the repayment case?",
                    classification="capacity_not_established",
                    interpretation="Reviewed borrower operating cash flow is unavailable or ambiguous for the assessment period. Balance-sheet cash and revenue do not establish repayment capacity.",
                    limitation="Missing cash-flow evidence is not proof of negative cash generation.",
                    decision_implication="The historical evidence cannot substantiate repayment capacity; obtain reconciled cash flows and assess the proposed repayment schedule.",
                )
            )
    return result
