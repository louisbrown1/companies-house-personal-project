"""Deterministic chart specifications from reviewed same-filing comparisons."""

from copy import deepcopy
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .financial_history import FinancialHistory


class ChartPoint(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    period: date
    value: Decimal
    evidence_ids: list[str]
    source_urls: list[str]
    excerpts: dict[str, str] = Field(default_factory=dict)


class ChartSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    kind: Literal["period_bars"] = "period_bars"
    metric: str
    scope: Literal["company", "group"]
    currency: str
    unit: Literal["GBP", "%", "times"]
    accounting_basis: str
    qualification: str
    status: Literal["comparable", "qualified"]
    points: list[ChartPoint] = Field(min_length=2, max_length=2)


class Dashboard(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    charts: list[ChartSpec] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)


def hydrate_report_dashboard(record):
    """Add presentation data to older saved assessments without changing reviews."""
    workspace = record.get("memo_workspace") or {}
    assessment = (workspace.get("draft") or {}).get("assessment") or {}
    credit = assessment.get("credit_report")
    if not credit or credit.get("dashboard") or not assessment.get("financial_history"):
        return record
    try:
        history = FinancialHistory.model_validate(assessment["financial_history"])
    except ValidationError:
        return record  # Preserve readable legacy reports even if history cannot be charted.
    updated = deepcopy(record)
    updated["memo_workspace"]["draft"]["assessment"]["credit_report"]["dashboard"] = (
        build_dashboard(history, workspace.get("rows", [])).model_dump(mode="json")
    )
    return updated


def build_dashboard(history: FinancialHistory, rows=()) -> Dashboard:
    result = Dashboard(gaps=list(history.gaps))
    indexed = {row["id"]: row for row in rows}
    for series in history.series:
        title = f"{series.scope} {series.metric.replace('_', ' ')}"
        if not series.movements:
            result.gaps.append(f"{title}: no same-filing comparison available.")
            continue
        movement = series.movements[-1]
        if (
            movement.status == "withheld"
            or movement.previous_value is None
            or movement.latest_value is None
            or not movement.source_filing_url
            or not movement.evidence_ids
        ):
            result.gaps.append(f"{title}: {movement.qualification or 'comparison withheld'}")
            continue
        versions = [
            v
            for p in series.points
            for v in p.versions
            if set(v.input_ids or [v.evidence_id]) & set(movement.evidence_ids)
            and v.source_url.split("#")[0] == movement.source_filing_url
        ]
        if (
            not versions
            or any(v.source_url.split("#")[0] != movement.source_filing_url for v in versions)
            or not set(movement.evidence_ids)
            <= {eid for v in versions for eid in (v.input_ids or [v.evidence_id])}
        ):
            result.gaps.append(f"{title}: chart source bindings are incomplete.")
            continue
        # Use the comparison's amounts, not possibly restated point values from another filing.
        result.charts.append(
            ChartSpec(
                metric=series.metric,
                scope=series.scope,
                currency=series.currency,
                unit=series.unit,
                accounting_basis=series.accounting_basis,
                status=movement.status,
                qualification=movement.qualification,
                points=[
                    ChartPoint(
                        period=period,
                        value=value,
                        evidence_ids=movement.evidence_ids,
                        source_urls=list(dict.fromkeys(v.source_url for v in versions)),
                        excerpts={
                            eid: indexed[eid]["excerpt"]
                            for eid in movement.evidence_ids
                            if indexed.get(eid, {}).get("excerpt")
                        },
                    )
                    for period, value in [
                        (movement.previous, movement.previous_value),
                        (movement.latest, movement.latest_value),
                    ]
                ],
            )
        )
    return result
