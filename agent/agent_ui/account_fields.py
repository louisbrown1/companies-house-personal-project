"""Typed analysis requirements. These describe evidence sought, not inferred values."""

from pydantic import BaseModel, ConfigDict, Field


class AccountingField(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    field_id: str = Field(description="Stable identifier for the required analysis field.")
    description: str = Field(
        description="Meaning and evidence needed; not a company-specific fact."
    )
    evidence_kind: str = Field(
        description="Published amounts, published ratios, or attributed narrative."
    )
    companion_headings: tuple[str, ...] = Field(
        default=(),
        description="Generic observed note-heading aliases to check alongside the primary note. Candidate retrieval only; no inferred financial findings.",
    )
    scope_rule: str = Field(
        default="Preserve company/group, reporting date, currency and units. Do not infer missing values."
    )


COMMON = [
    AccountingField(
        field_id="profit_explanation",
        description="Profit movements, operating costs, adjustments and management explanations. Find detailed income/cost notes, not only the statement.",
        evidence_kind="amounts and attributed narrative",
    ),
    AccountingField(
        field_id="cash_flow",
        description="Cash equivalents, operating cash flow and changes in cash composition, including deposits maturing.",
        evidence_kind="published amounts",
    ),
    AccountingField(
        field_id="related_parties",
        description="Related-party funding, transfers, balances, terms and guarantees; balances differ from flows. Relevant loans and balances may also appear in other assets, other receivables or other liabilities, not only the dedicated related-party note. Follow explicit note references where available; do not infer a related-party relationship from the heading alone.",
        evidence_kind="amounts and attributed narrative",
        companion_headings=(
            "debtors",
            "creditors",
            "other assets",
            "other receivables",
            "trade and other receivables",
            "other liabilities",
            "other payables",
            "trade and other payables",
        ),
    ),
    AccountingField(
        field_id="guarantees",
        description="Contingent liabilities, commitments and guarantees, including group exposures.",
        evidence_kind="amounts and attributed narrative",
    ),
]
BANK = [
    AccountingField(
        field_id="loan_impairments",
        description="Loan quality and expected credit loss charges, staging and impairment allowances.",
        evidence_kind="published amounts",
    ),
    AccountingField(
        field_id="funding",
        description="Customer deposits, bank funding, debt maturities and funding concentration.",
        evidence_kind="amounts and attributed narrative",
    ),
    AccountingField(
        field_id="cet1",
        description="Published CET1 ratio and capital adequacy disclosures. Capital amounts are not ratios.",
        evidence_kind="published ratio",
        scope_rule="Require explicit regulatory perimeter, date, numerator/denominator basis if given; no compliance inference.",
        companion_headings=(
            "capital risk",
            "capital adequacy",
            "capital resources",
            "regulatory capital",
        ),
    ),
    AccountingField(
        field_id="lcr",
        description="Published liquidity coverage ratio (LCR), not loans/deposits or cash balances.",
        evidence_kind="published ratio",
        scope_rule="Keep regulatory perimeter, date, average versus point-in-time basis and averaging window.",
        companion_headings=("liquidity risk", "liquidity coverage ratio"),
    ),
    AccountingField(
        field_id="nsfr",
        description="Published net stable funding ratio (NSFR); do not substitute other liquidity measures.",
        evidence_kind="published ratio",
        scope_rule="Keep regulatory perimeter, date and reporting basis.",
        companion_headings=("net stable funding ratio", "net stable funding ratio (NSFR)"),
    ),
    AccountingField(
        field_id="securitisation",
        description="Securitisation, transferred assets, retained risks and associated funding.",
        evidence_kind="amounts and attributed narrative",
    ),
]
TRADING = [
    AccountingField(
        field_id="leases",
        description="Undiscounted lease maturity commitments: look in liquidity risk or financial risk management maturity tables. Lease accounting policies and right-of-use asset depreciation do not supply a maturity schedule. Keep lease liabilities and lease cash payments separate.",
        evidence_kind="published amounts",
        companion_headings=("liquidity risk", "financial risk management", "maturity analysis"),
    ),
    AccountingField(
        field_id="working_capital",
        description="Inventory, receivables and payables; movements affecting liquidity.",
        evidence_kind="published amounts",
    ),
    AccountingField(
        field_id="employee_costs",
        description="Employee remuneration: wages and salaries, social security costs, pensions and share-based payment expense. Look for the employee remuneration or staff costs note, separately from the operating-profit reconciliation.",
        evidence_kind="published amounts",
    ),
]


INSURANCE = {
    "insurance_carrier": [
        AccountingField(
            field_id="underwriting_performance",
            description="Published insurance service result, premiums and claims/expense or combined ratios with exact definitions. Separate life/non-life, gross/net and underwriting from investment results; insurance revenue is not written premiums.",
            evidence_kind="published amounts and attributed narrative",
            companion_headings=("insurance revenue", "insurance service result"),
        ),
        AccountingField(
            field_id="claims_and_reinsurance",
            description="Claims development, reserving uncertainty, insurance contract liabilities and reinsurance recoverables, concentration, disputes and collectability. Separate gross and ceded amounts.",
            evidence_kind="amounts and attributed narrative",
            companion_headings=("insurance contracts", "reinsurance contracts"),
        ),
        AccountingField(
            field_id="insurance_capital",
            description="Published solvency own funds, SCR/MCR and coverage with named regulated entity, date and basis. Locate the issuer's dated SFCR if cited; accounts equity and bank CET1 are not substitutes. A missing supplement remains a gap.",
            evidence_kind="published regulatory amounts and ratios",
            companion_headings=("capital management", "solvency"),
        ),
        AccountingField(
            field_id="insurance_liquidity",
            description="Investment concentration, asset/liability durations, liquid asset restrictions, claims and collateral cash requirements. A current ratio does not establish claims-paying capacity.",
            evidence_kind="amounts and attributed narrative",
            companion_headings=("liquidity risk", "investments"),
        ),
    ],
    "insurance_broker": [
        AccountingField(
            field_id="broker_revenue",
            description="Commission and fee income, renewal/recurring income, customer and insurer concentration, clawbacks and revenue recognition. Premiums handled are not the broker's revenue.",
            evidence_kind="amounts and attributed narrative",
            companion_headings=("revenue recognition", "commission income"),
        ),
        AccountingField(
            field_id="client_money",
            description="Client-money arrangements, segregation, risk transfer, trust balances, reconciliation and restrictions. Do not count client money as unrestricted corporate cash or infer CASS compliance.",
            evidence_kind="amounts and attributed narrative",
            companion_headings=("client money", "fiduciary assets"),
        ),
        AccountingField(
            field_id="broker_leverage",
            description="Acquisition debt, earn-outs, goodwill, covenant terms and cash conversion. Separate corporate debt/receivables from settlement balances held for clients or insurers.",
            evidence_kind="amounts and attributed narrative",
            companion_headings=("borrowings", "business combinations"),
        ),
    ],
    "insurance_service": [
        AccountingField(
            field_id="service_cost_recovery",
            description="Staff secondments, expense-processing or administrative services to insurance affiliates, recharge agreements, cost-plus margins, unpaid charges and service concentration. Service fees are not insurance premiums.",
            evidence_kind="amounts and attributed narrative",
            companion_headings=("turnover", "staff costs"),
        ),
        AccountingField(
            field_id="service_group_dependency",
            description="Group receivables and payables separately, repayment terms, cash pooling, support guarantees and restrictions. A balance is not a transfer, support intention is not an enforceable guarantee, and related-party current assets need collection assessment.",
            evidence_kind="amounts and attributed narrative",
        ),
        AccountingField(
            field_id="service_continuity",
            description="Dependence on affiliates, outsourced functions, staff retention, contractual termination and operational continuity. Do not attribute group underwriting risks, solvency or management powers automatically to this company.",
            evidence_kind="attributed narrative",
        ),
    ],
}


def fields_for(company_type):
    if company_type in INSURANCE:
        return (
            COMMON
            + (TRADING if company_type == "insurance_service" else [])
            + INSURANCE[company_type]
        )
    return COMMON + (BANK if company_type == "bank" else TRADING)
