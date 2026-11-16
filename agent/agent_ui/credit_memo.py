"""Facility terms and analyst-reviewed filing evidence for a draft credit memo."""

import asyncio
from contextvars import ContextVar
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .evidence_models import Disclosure, FilingDisclosure, FinancialFact, LeaseMaturity, PairedNote
from .peer_models import ratio_denominator
from .validation import EvidenceBundle, EvidenceItem

report_facts: ContextVar[list | None] = ContextVar("report_facts", default=None)
ShortText = Annotated[str, Field(min_length=1, max_length=500)]
Money = Annotated[Decimal, Field(max_digits=18, decimal_places=2)]


class MemoInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class FacilityRequest(MemoInput):
    facility_type: Literal["Working-capital revolver", "Term loan", "Overdraft"]
    amount_gbp: Money | None = Field(default=None, gt=0)
    purpose: ShortText
    tenor_months: int | None = Field(default=None, gt=0, le=600, strict=True)
    repayment: ShortText | None = None
    security: ShortText | None = None
    hypothetical: bool = False


class EvidenceReview(MemoInput):
    status: Literal["confirmed", "excluded", "corrected"]
    reason: ShortText | None = None
    corrected_value: Money | None = None

    @model_validator(mode="after")
    def check_change(self):
        if self.status != "confirmed" and not self.reason:
            raise ValueError("A change or exclusion requires a reason")
        if (self.status == "corrected") != (self.corrected_value is not None):
            raise ValueError("Only a correction supplies a replacement amount in the printed units")
        return self


def collect_review_facts(bundle, number):
    rows = []
    by_id = {}
    for item in bundle.evidence:
        url = str(item.source.url)
        if item.source.url.host != "find-and-update.company-information.service.gov.uk" or not (
            item.source.url.path or ""
        ).startswith(f"/company/{number}/filing-history/"):
            continue
        fact = item.typed_fact
        if item.claim == "financial_observation":
            observation = item.structured_fact[item.claim]
            ids = observation.get("inputs", [])
            if len(ids) != 2 or any(i not in by_id for i in ids):
                continue
            inputs = [by_id[i] for i in ids]
            left, right = inputs
            spec = CALCULATIONS.get((left["metric"], right["metric"]))
            growth = (
                left["metric"] == right["metric"] == observation.get("metric")
                and observation.get("formula") == "(latest / previous - 1) × 100"
                and left["period"] > right["period"]
                and observation.get("comparison")
                == "As-filed reporting periods; not annualised. Latest comparative agrees with prior filing."
            )
            if growth:
                spec = (left["metric"] + "_growth", observation["formula"])
            if not spec or (
                observation.get("formula") != spec[1]
                and not (spec[0] == "loan_deposit_ratio" and observation.get("metric") == spec[0])
            ):
                continue
            if (
                url != left["url"]
                or left["scope"] != right["scope"]
                or left["currency"] != right["currency"]
            ):
                continue
            if not growth and (
                left["period"] != right["period"]
                or url.partition("#")[0] != right["url"].partition("#")[0]
            ):
                continue
            value = calculated_value(spec[0], inputs)
            if value is None:
                continue
            rows.append(
                {
                    "kind": "calculation",
                    "id": item.evidence_id,
                    "metric": spec[0],
                    "period": left["period"],
                    "scope": left["scope"],
                    "page": left["page"],
                    "url": url,
                    "inputs": ids,
                    "formula": spec[1],
                    "value": value,
                    "excerpt": spec[1] + " · " + ", ".join(ids),
                }
            )
            continue
        if isinstance(fact, (FilingDisclosure, Disclosure, PairedNote, LeaseMaturity)):
            if not fact.excerpt.strip() or item.source.url.fragment != f"page={fact.page}":
                continue
            data = fact.model_dump(mode="json")
            topic = data.get("topic", item.claim)
            rows.append(
                {
                    "kind": "management" if topic == "management_explanation" else "note",
                    "id": item.evidence_id,
                    "metric": topic,
                    "url": url,
                    "page": fact.page,
                    "excerpt": fact.excerpt,
                    "scope": data.get("scope") or "scope unconfirmed",
                    "period": data.get("period")
                    or data.get("filing_period")
                    or "period unconfirmed",
                    "scope_evidence": data.get("scope_evidence"),
                    "attribution": data.get("attribution") or "Filed accounts note",
                }
            )
            continue
        if not isinstance(fact, FinancialFact) or fact.scope not in {"company", "group"}:
            continue
        if not fact.excerpt.strip() or item.source.url.fragment != f"page={fact.page}":
            continue
        rows.append(
            {
                "id": item.evidence_id,
                "metric": item.claim,
                "url": url,
                **fact.model_dump(
                    mode="json",
                    include={
                        "value",
                        "scale",
                        "currency",
                        "period",
                        "scope",
                        "page",
                        "excerpt",
                        "source_text",
                        "source_label",
                    },
                ),
            }
        )
        by_id[item.evidence_id] = rows[-1]
    return rows


CALCULATIONS = {
    ("operating_profit", "revenue"): ("operating_margin", "operating_profit / revenue × 100"),
    ("current_assets", "current_liabilities"): (
        "current_ratio",
        "current_assets / abs(current_liabilities) × 1",
    ),
    ("total_assets", "total_liabilities"): ("net_assets", "total_assets - abs(total_liabilities)"),
    ("customer_loans", "customer_deposits"): (
        "loan_deposit_ratio",
        "customer_loans / customer_deposits × 100",
    ),
}


def calculated_value(metric, inputs):
    left, right = inputs
    a, b = (Decimal(r["value"]) * r["scale"] for r in inputs)
    if metric.endswith("_growth"):
        return f"{(a / b - 1) * 100:+.2f}%" if b > 0 else None
    if metric == "net_assets":
        return f"£{a - abs(b):,.2f}"
    if metric == "current_ratio":
        try:
            b = (
                ratio_denominator(
                    "current_liabilities",
                    Decimal(right["value"]),
                    right.get("source_text"),
                    right.get("source_label"),
                    right["excerpt"],
                )
                * right["scale"]
            )
        except ValueError:
            return None
        return f"{a / b:.2f}×"
    return f"{100 * a / b:.2f}%" if b > 0 else None


def reviewed_facts(rows, reviews):
    unknown = reviews.keys() - {r["id"] for r in rows}
    if unknown:
        raise ValueError("Evidence selections belong to another report")
    for row in rows:
        review = reviews.get(row["id"])
        if review and row.get("kind") and review.status == "corrected":
            raise ValueError(
                "Only printed financial figures can be corrected. Review the source or the calculation inputs."
            )
    return [
        {**r, "value": str(review.corrected_value) if review.status == "corrected" else r["value"]}
        for r in rows
        if not r.get("kind") and (review := reviews.get(r["id"])) and review.status != "excluded"
    ]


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


async def draft_memo(company, facility, rows, reviews, analyst_view):
    facts = reviewed_facts(rows, reviews)
    focus = []
    if facts:
        from .local_report import select_highlights
        from .model_config import model_provider

        if model_provider() == "gemma":
            candidates = [
                EvidenceItem(
                    evidence_id=r["id"],
                    claim=r["metric"],
                    source={"kind": "companies_house_api", "url": r["url"]},
                    structured_fact={r["metric"]: r},
                    verbatim_excerpt=r["excerpt"],
                    confidence=1,
                )
                for r in facts
                if r["scope"] == "company"
            ]
            if candidates:
                try:
                    async with asyncio.timeout(40):
                        focus = await select_highlights(
                            EvidenceBundle(evidence=candidates, uncertainty=[]),
                            f"Prioritise borrower liquidity, profitability and cash generation for a {facility.facility_type}.",
                        )
                except Exception:
                    focus = []
    rank = {eid: index for index, eid in enumerate(focus)}
    facts.sort(key=lambda r: (r["scope"] != "company", rank.get(r["id"], len(rank))))
    amount = f"£{facility.amount_gbp:,.2f}" if facility.amount_gbp else "Amount unspecified"
    lines = [
        "Draft credit memo",
        f"{company['company_name']} ({company['company_number']})",
        "",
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
            source = "Management explanation" if r["kind"] == "management" else "Accounts note"
            lines.append(
                f"{source} · {r['scope']} · {r['period']} · p. {r['page']}: “{r['excerpt']}” {citation}"
            )
            if proof := r.get("scope_evidence"):
                lines.append(
                    f"Scope evidence (p. {r['page']}, {proof['issuer_header']}): {proof['quotation']}"
                )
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
        "Debt-service coverage is unassessed. Obtain forecast cash available for debt service and the scheduled interest and principal payments across all facilities.",
        "",
        "Analyst recommendation",
        analyst_view or "Pending analyst review.",
    ]
    return {"text": "\n".join(lines), "highlight_ids": focus}
