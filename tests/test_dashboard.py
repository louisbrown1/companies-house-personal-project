import gzip
import json
from pathlib import Path

import pytest

from agent_ui.credit_memo_inputs import EvidenceReview
from agent_ui.dashboard import Dashboard, build_dashboard, hydrate_report_dashboard
from agent_ui.financial_history import build_financial_history


def case(name):
    cases = json.loads(
        gzip.decompress(
            (Path(__file__).parent / "fixtures/evidence_graph_cases.json.gz").read_bytes()
        )
    )
    item = next(c for c in cases if c["name"] == name)
    reviews = {k: EvidenceReview.model_validate(v) for k, v in item["reviews"].items()}
    return build_financial_history(item["rows"], reviews), item["rows"]


@pytest.mark.parametrize("name", ["barclays", "bm"])
def test_bank_and_retail_charts_use_exact_same_filing_values_and_scope(name):
    history, rows = case(name)
    dashboard = build_dashboard(history, rows)
    assert dashboard.charts
    Dashboard.model_validate_json(dashboard.model_dump_json())
    for chart in dashboard.charts:
        series = next(
            s
            for s in history.series
            if (s.metric, s.scope, s.currency, s.accounting_basis)
            == (chart.metric, chart.scope, chart.currency, chart.accounting_basis)
        )
        movement = series.movements[-1]
        assert [p.value for p in chart.points] == [movement.previous_value, movement.latest_value]
        assert [p.period for p in chart.points] == [movement.previous, movement.latest]
        assert all(p.evidence_ids == movement.evidence_ids for p in chart.points)
        assert chart.qualification == movement.qualification
        assert all(
            url.split("#")[0] == movement.source_filing_url
            for p in chart.points
            for url in p.source_urls
        )
    if name == "barclays":
        assert any(c.unit == "%" for c in dashboard.charts)
        assert {c.scope for c in dashboard.charts} == {"company", "group"}


@pytest.mark.parametrize("change", ["missing", "withheld", "source"])
def test_unavailable_comparisons_do_not_become_zero_bars(change):
    history, rows = case("barclays")
    for series in history.series:
        for movement in series.movements:
            if change == "missing":
                movement.latest_value = None
            if change == "withheld":
                movement.status = "withheld"
            if change == "source":
                movement.source_filing_url = "https://example.com/unrelated"
    result = build_dashboard(history, rows)
    assert not result.charts
    assert result.gaps


def test_chart_uses_reconciled_amount_not_a_different_filing_point():
    history, rows = case("bm")
    before = build_dashboard(history, rows)
    for series in history.series:
        for point in series.points:
            if point.value is not None:
                point.value *= 2
    assert build_dashboard(history, rows) == before


def test_saved_memo_gets_charts_without_mutating_evidence_reviews():
    history, rows = case("bm")
    original = {
        "memo_workspace": {
            "rows": rows,
            "reviews": {"example": {"status": "excluded"}},
            "revision": 9,
            "draft": {
                "assessment": {
                    "credit_report": {"credit_view": "Existing decision"},
                    "financial_history": history.model_dump(mode="json"),
                }
            },
        }
    }
    result = hydrate_report_dashboard(original)
    assert "dashboard" not in original["memo_workspace"]["draft"]["assessment"]["credit_report"]
    workspace = result["memo_workspace"]
    assert workspace["revision"] == 9
    assert workspace["reviews"] == original["memo_workspace"]["reviews"]
    assert workspace["draft"]["assessment"]["credit_report"]["dashboard"]["charts"]
    assert hydrate_report_dashboard(result) is result
