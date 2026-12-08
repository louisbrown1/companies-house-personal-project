"""Collect source-bound evidence for analyst review in credit memos."""

from decimal import Decimal

from .evidence_models import Disclosure, FilingDisclosure, FinancialFact, LeaseMaturity, PairedNote
from .peer_models import ratio_denominator


def collect_review_facts(bundle, number, document_hashes=None):
    rows = []
    by_id = {}
    for item in bundle.evidence:
        if item.claim in {"banking_regulatory_metric", "insurance_solvency_ratio"}:
            from .regulatory_evidence import collect_observation

            observation = collect_observation(item, number, document_hashes or {})
            if observation:
                rows.append(observation)
            continue
        url = str(item.source.url)
        if item.source.url.host != "find-and-update.company-information.service.gov.uk" or not (
            item.source.url.path or ""
        ).startswith(f"/company/{number}/filing-history/"):
            continue
        fact = item.typed_fact
        if item.claim == "financial_observation":
            observation = item.structured_fact[item.claim]
            if observation.get("profile"):
                from .business_profiles import BusinessProfile

                profile = BusinessProfile.model_validate(observation["profile"])
                if profile.status == "supported" and profile.company_number == number:
                    rows.append(
                        dict(
                            id=item.evidence_id,
                            kind="note",
                            metric="business_profile",
                            scope="company",
                            period=profile.period,
                            url=url,
                            page=profile.evidence[0].page,
                            excerpt=profile.evidence[0].quotation,
                            business_profile=profile.model_dump(mode="json"),
                        )
                    )
                continue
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
                in {
                    "As-filed reporting periods; not annualised. Latest comparative agrees with prior filing.",
                    "Current and comparative columns from the same filing; not annualised.",
                }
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
                        "filing_period",
                        "filed",
                        "accounting_basis",
                        "column_role",
                        "series_only",
                        "period_days",
                        "duration_source_url",
                        "duration_excerpt",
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
        if not r.get("kind")
        and not r.get("series_only")
        and (review := reviews.get(r["id"]))
        and review.status != "excluded"
    ]
