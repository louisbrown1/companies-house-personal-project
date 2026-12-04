"""Reviewed historical series with explicit versions and conservative comparability."""

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .evidence_graph import RelatedDisclosure
from .peer_models import ratio_denominator


class SeriesModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class SourceVersion(SeriesModel):
    evidence_id: str
    value: Decimal
    filing_period: date | None = None
    source_url: str
    column_role: str = "current"
    period_days: int | None = Field(default=None, gt=0)
    duration_source_url: str | None = None
    duration_excerpt: str | None = None
    corrected: bool = False
    input_ids: list[str] = Field(default_factory=list)


class PeriodValue(SeriesModel):
    period: date
    value: Decimal | None
    evidence_ids: list[str]
    versions: list[SourceVersion]
    status: Literal["verified", "revised_comparative", "conflict"]
    qualification: str = ""


class Movement(SeriesModel):
    previous: date
    latest: date
    previous_value: Decimal | None = None
    latest_value: Decimal | None = None
    source_filing_url: str | None = None
    absolute_change: Decimal | None = None
    percentage_change: Decimal | None = None
    unit: str
    evidence_ids: list[str]
    status: Literal["comparable", "qualified", "withheld"]
    qualification: str
    explanations: list[str] = Field(default_factory=list)
    explanation_ids: list[str] = Field(default_factory=list)
    implication: str = ""
    related_disclosures: list[RelatedDisclosure] = Field(default_factory=list)
    graph_snapshot: str | None = None
    evidence_retrieval_status: Literal["not_run", "complete", "unavailable"] = "not_run"


class MetricSeries(SeriesModel):
    metric: str
    scope: Literal["company", "group"]
    currency: str
    accounting_basis: str
    unit: Literal["GBP", "%", "times"] = "GBP"
    points: list[PeriodValue]
    movements: list[Movement] = Field(default_factory=list)


class FinancialHistory(SeriesModel):
    series: list[MetricSeries]
    gaps: list[str]
    period_limit: int = 3


METRICS = (
    "net_interest_income",
    "total_income",
    "profit_before_tax",
    "loan_impairment_expense",
    "credit_institution_funding",
    "total_equity",
    "revenue",
    "operating_profit",
    "profit_after_tax",
    "operating_cash_flow",
    "capital_expenditure",
    "cash",
    "current_assets",
    "current_liabilities",
    "total_assets",
    "total_liabilities",
    "equity",
    "customer_loans",
    "customer_deposits",
    "lease_liabilities",
    "dividends_paid",
    "intragroup_investing_cash_flow",
    "intragroup_financing_cash_flow",
)
STOCKS = {
    "total_equity",
    "credit_institution_funding",
    "current_ratio",
    "loan_deposit_ratio",
    "equity_assets_ratio",
    "cash",
    "current_assets",
    "current_liabilities",
    "total_assets",
    "total_liabilities",
    "equity",
    "customer_loans",
    "customer_deposits",
    "lease_liabilities",
}


def build_financial_history(rows, reviews, period_limit=3):
    if period_limit not in {3, 4, 5}:
        raise ValueError("History requires three to five periods")
    grouped = {}
    gaps = []
    for row in rows:
        review = reviews.get(row["id"])
        if (
            row.get("kind")
            or row.get("metric") not in METRICS
            or row.get("scope") not in {"company", "group"}
            or not review
            or review.status == "excluded"
        ):
            continue
        value = Decimal(
            str(review.corrected_value if review.status == "corrected" else row["value"])
        ) * Decimal(str(row["scale"]))
        if not value.is_finite() or Decimal(str(row["scale"])) <= 0:
            raise ValueError("Invalid historical amount or scale")
        period = date.fromisoformat(row["period"])
        basis = row.get("accounting_basis", "unspecified")
        metric = "total_equity" if row["metric"] == "equity" else row["metric"]
        key = (metric, row["scope"], row["currency"], basis)
        grouped.setdefault(key, {}).setdefault(period, []).append(
            SourceVersion(
                evidence_id=row["id"],
                value=value,
                filing_period=row.get("filing_period"),
                source_url=row["url"],
                column_role=row.get("column_role", "current"),
                period_days=row.get("period_days"),
                duration_source_url=row.get("duration_source_url"),
                duration_excerpt=row.get("duration_excerpt"),
                corrected=review.status == "corrected",
            )
        )
    series = []
    for key, periods in grouped.items():
        points = []
        for period in sorted(periods)[-period_limit:]:
            versions = periods[period]
            newest = max((v.filing_period or period for v in versions))
            selected = [v for v in versions if (v.filing_period or period) == newest]
            values = {v.value for v in selected}
            conflict = len(values) != 1
            revised = not conflict and any(v.value != selected[0].value for v in versions)
            # A later comparative is an explicit source version, not an inferred correction.
            if revised and not all(v.column_role == "comparative" for v in selected):
                conflict = True
            points.append(
                PeriodValue(
                    period=period,
                    value=None if conflict else selected[0].value,
                    evidence_ids=[v.evidence_id for v in selected],
                    versions=versions,
                    status="conflict"
                    if conflict
                    else "revised_comparative"
                    if revised
                    else "verified",
                    qualification="Conflicting values; no amount selected."
                    if conflict
                    else "Latest reviewed comparative differs from the earlier filing; both source versions retained."
                    if revised
                    else "",
                )
            )
        series.append(
            MetricSeries(
                metric=key[0], scope=key[1], currency=key[2], accounting_basis=key[3], points=points
            )
        )
    _ratios(series, rows)
    for item in series:
        for old, new in zip(item.points, item.points[1:]):
            item.movements.append(_movement(item, old, new))
        if len(item.points) < period_limit:
            gaps.append(
                f"{item.scope} {item.metric}: {len(item.points)} of {period_limit} historical periods available; missing values are not zero."
            )
    return FinancialHistory(series=series, gaps=gaps, period_limit=period_limit)


def _ratios(series, rows):
    index = {(s.metric, s.scope, s.currency, s.accounting_basis): s for s in series}
    raw = {r["id"]: r for r in rows}
    for scope in ("company", "group"):
        for metric, a, b, multiplier, unit in (
            ("operating_margin", "operating_profit", "revenue", 100, "%"),
            ("current_ratio", "current_assets", "current_liabilities", 1, "times"),
            ("loan_deposit_ratio", "customer_loans", "customer_deposits", 100, "%"),
            ("equity_assets_ratio", "total_equity", "total_assets", 100, "%"),
        ):
            for key, left in list(index.items()):
                if key[0] != a or key[1] != scope:
                    continue
                right = index.get((b, *key[1:]))
                if not right:
                    continue
                points = []
                for x in left.points:
                    y = next((p for p in right.points if p.period == x.period), None)
                    if y is None or x.value is None or y.value is None:
                        continue
                    ratio_versions = []
                    for xv in x.versions:
                        matches = [
                            v
                            for v in y.versions
                            if v.filing_period == xv.filing_period
                            and v.source_url.partition("#")[0] == xv.source_url.partition("#")[0]
                            and v.column_role == xv.column_role
                        ]
                        if not matches or len({v.value for v in matches}) != 1:
                            continue
                        yv = matches[0]
                        den = yv.value
                        if b == "current_liabilities":
                            row = raw[yv.evidence_id]
                            try:
                                den = ratio_denominator(
                                    b,
                                    den / Decimal(str(row["scale"])),
                                    row.get("source_text"),
                                    row.get("source_label"),
                                    row["excerpt"],
                                ) * Decimal(str(row["scale"]))
                            except ValueError:
                                continue
                        if den <= 0:
                            continue
                        ratio_versions.append(
                            xv.model_copy(
                                update={
                                    "value": xv.value / den * multiplier,
                                    "input_ids": [xv.evidence_id, yv.evidence_id],
                                    "corrected": xv.corrected or yv.corrected,
                                }
                            )
                        )
                    if not ratio_versions:
                        continue
                    newest = max(v.filing_period or x.period for v in ratio_versions)
                    chosen = [v for v in ratio_versions if (v.filing_period or x.period) == newest]
                    if len({v.value for v in chosen}) != 1:
                        continue
                    points.append(
                        PeriodValue(
                            period=x.period,
                            value=chosen[0].value,
                            evidence_ids=list(
                                dict.fromkeys(e for v in chosen for e in v.input_ids)
                            ),
                            versions=ratio_versions,
                            status="revised_comparative"
                            if "revised_comparative" in {x.status, y.status}
                            else "verified",
                            qualification="Calculated from reviewed same-filing, same-scope inputs.",
                        )
                    )
                if points:
                    series.append(
                        MetricSeries(
                            metric=metric,
                            scope=scope,
                            currency=key[2],
                            accounting_basis=key[3],
                            unit=unit,
                            points=points,
                        )
                    )


def _movement(item, old, new):
    # Each movement belongs to the report for its latest year, not a later
    # restatement of that year pulled from another report.
    candidates = [
        v for v in new.versions if v.column_role == "current" and v.filing_period == new.period
    ]
    pairs = []
    for current in candidates:
        previous = [
            v
            for v in old.versions
            if v.column_role == "comparative"
            and v.filing_period == new.period
            and v.source_url.partition("#")[0] == current.source_url.partition("#")[0]
        ]
        if previous:
            pairs.extend((v, current) for v in previous)
    source_url = None
    if pairs and len({(a.value, b.value) for a, b in pairs}) == 1:
        previous, current = pairs[0]
        old = old.model_copy(
            update={
                "value": previous.value,
                "versions": [previous],
                "evidence_ids": previous.input_ids or [previous.evidence_id],
            }
        )
        new = new.model_copy(
            update={
                "value": current.value,
                "versions": [current],
                "evidence_ids": current.input_ids or [current.evidence_id],
            }
        )
        source_url = current.source_url.partition("#")[0]
    elif pairs:
        old = old.model_copy(update={"value": None})
    ids = list(dict.fromkeys(old.evidence_ids + new.evidence_ids))
    versions = [
        v
        for p in (old, new)
        for v in p.versions
        if v.evidence_id in p.evidence_ids
        or set(v.input_ids).issubset(p.evidence_ids)
        and v.input_ids
    ]
    reasons = []
    if old.value is None or new.value is None:
        reasons.append("Conflicting source values.")
    if item.accounting_basis == "unspecified":
        reasons.append("Accounting basis unverified.")
    if not 350 <= (new.period - old.period).days <= 380:
        reasons.append("Non-adjacent annual reporting dates; year-on-year comparison withheld.")
    durations = {v.period_days for v in versions if v.period_days is not None}
    if len(durations) > 1 and item.metric not in STOCKS:
        reasons.append("Unequal reporting-period lengths; no annualised growth inferred.")
    if any(v.corrected for v in old.versions):
        reasons.append("Prior-period analyst correction needs comparative reconciliation.")
    if reasons:
        return Movement(
            previous=old.period,
            latest=new.period,
            unit=item.unit,
            evidence_ids=ids,
            status="withheld",
            qualification=" ".join(reasons),
        )
    reconciled = source_url is not None
    qualification = (
        "Current and comparative columns from the same filing; not annualised."
        if reconciled
        else "No complete same-filing pair; cross-filing levels only, not a verified year-on-year comparison."
    )
    status = "comparable"
    if item.metric not in STOCKS and any(v.period_days is None for v in versions):
        status = "qualified"
        qualification += " Reporting durations are not independently established."
    if not reconciled:
        status = "qualified"
        qualification += " Latest comparative reconciliation is unavailable."
    delta = new.value - old.value
    duration_verified = item.metric in STOCKS or (
        all(v.period_days is not None for v in versions) and len(durations) == 1
    )
    percent = (
        (new.value / old.value - 1) * 100
        if old.value > 0 and item.unit == "GBP" and reconciled and duration_verified
        else None
    )
    if item.unit == "GBP" and old.value <= 0:
        qualification += " Percentage change withheld for zero or negative prior amount."
    return Movement(
        previous=old.period,
        latest=new.period,
        previous_value=old.value,
        latest_value=new.value,
        source_filing_url=source_url,
        absolute_change=delta,
        percentage_change=percent,
        unit="percentage points" if item.unit == "%" else item.unit,
        evidence_ids=ids,
        status=status,
        qualification=qualification,
    )
