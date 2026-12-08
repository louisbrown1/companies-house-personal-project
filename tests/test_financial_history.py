from decimal import Decimal

from fixture_credit import build, comparative, row

from agent_ui.credit_memo_inputs import EvidenceReview
from agent_ui.financial_history import build_financial_history


def test_three_years_preserve_revisions_and_compute_only_latest_reviewed_basis():
    rows = [
        row("a", "2024-03-30", 100),
        row("b", "2025-03-29", 120),
        row("c", "2026-03-28", 132),
        comparative("b_prior", "2024-03-30", 100, "2025-03-29"),
        comparative("c_prior", "2025-03-29", 125, "2026-03-28"),
    ]
    s = build(rows).series[0]
    assert len(s.points) == 3
    assert s.points[1].value == Decimal("125000000")
    assert s.points[1].status == "revised_comparative"
    assert {v.value for v in s.points[1].versions} == {Decimal("120000000"), Decimal("125000000")}
    assert s.movements[-1].percentage_change == Decimal("5.6")
    assert s.movements[-1].absolute_change == Decimal("7000000")
    assert s.movements[-1].status == "comparable"


def test_conflicting_latest_values_withhold_amount_and_movement():
    rows = [row("a", "2025-03-29", 100), row("b", "2026-03-28", 110), row("c", "2026-03-28", 115)]
    s = build(rows).series[0]
    assert s.points[-1].value is None
    assert s.movements[-1].status == "withheld"
    assert s.movements[-1].absolute_change is None


def test_scope_currency_basis_and_exclusions_cannot_mix():
    a = row("a", "2025-03-29", 100)
    b = row("b", "2026-03-28", 120)
    b["scope"] = "group"
    c = row("c", "2026-03-28", 130)
    c["currency"] = "EUR"
    d = row("d", "2026-03-28", 140)
    d["accounting_basis"] = "adjusted"
    e = row("e", "2026-03-28", 150)
    rows = [a, b, c, d, e]
    reviews = {r["id"]: EvidenceReview(status="confirmed") for r in rows}
    reviews["e"] = EvidenceReview(status="excluded", reason="Unverified")
    result = build_financial_history(rows, reviews)
    assert len(result.series) == 4
    assert not any(s.movements for s in result.series)


def test_zero_negative_missing_comparatives_and_period_lengths_are_explicit():
    for prior in (0, -100):
        s = build(
            [
                row("a", "2025-03-29", prior),
                row("b", "2026-03-28", 50),
                comparative("p", "2025-03-29", prior, "2026-03-28"),
            ]
        ).series[0]
        assert s.movements[0].percentage_change is None
        assert s.movements[0].absolute_change == Decimal(50 - prior) * 1000000
    rows = [row("a", "2025-03-29", 100), row("b", "2026-03-28", 120)]
    assert build(rows).series[0].movements[0].percentage_change is None
    rows[1]["period_days"] = 371
    assert build(rows).series[0].movements[0].status == "withheld"
    rows[1]["period_days"] = 364
    rows[1]["period"] = "2027-03-28"
    assert build(rows).series[0].movements[0].status == "withheld"


def test_margin_uses_percentage_points_and_verified_scaled_liability_signs():
    rows = []
    for period, profit in [("2025-03-29", 10), ("2026-03-28", 15)]:
        for metric, value in [
            ("revenue", 100),
            ("operating_profit", profit),
            ("current_assets", 200),
            ("current_liabilities", -100),
        ]:
            r = row(metric + period, period, value)
            r["metric"] = metric
            if metric == "current_liabilities":
                r.update(
                    source_text="(100)",
                    source_label="current liabilities",
                    excerpt="Current liabilities | (100)",
                )
            rows.append(r)
    result = build(rows)
    margin = next(s for s in result.series if s.metric == "operating_margin")
    assert margin.movements[0].absolute_change == 5
    assert margin.movements[0].unit == "percentage points"
    ratio = next(s for s in result.series if s.metric == "current_ratio")
    assert all(p.value == 2 for p in ratio.points)


def test_period_duration_uses_explicit_range_not_receipt_stamp():
    from agent_ui.reporting_dates import explicit_period_duration

    result = explicit_period_duration(
        "For the period from 26 March 2023 to 30 March 2024", "2024-03-30"
    )
    assert result["period_days"] == 371
    assert result["period_start"] == "2023-03-26"
    assert explicit_period_duration("Received 26 March 2023 to 30 March 2024", "2024-03-30") == {}
    assert (
        explicit_period_duration("For the period from 26 March 2023 to 30 March 2024", "2025-03-29")
        == {}
    )


def test_unknown_flow_duration_withholds_growth_even_with_reconciled_comparative():
    rows = [
        row("a", "2025-03-29", 100),
        row("b", "2026-03-28", 120),
        comparative("p", "2025-03-29", 100, "2026-03-28"),
    ]
    rows[1]["period_days"] = None
    movement = build(rows).series[0].movements[0]
    assert movement.percentage_change is None
    assert movement.status == "qualified"
    assert "durations" in movement.qualification


def test_balance_sheet_ratio_comparison_does_not_depend_on_income_period_length():
    rows = []
    for period, days in [("2025-03-29", 371), ("2026-03-28", 364)]:
        for metric, value in [("current_assets", 200), ("current_liabilities", 100)]:
            r = row(metric + period, period, value)
            r.update(metric=metric, period_days=days)
            rows.append(r)
            if period == "2025-03-29":
                c = comparative(metric + "comp", period, value, "2026-03-28")
                c.update(metric=metric, period_days=days)
                rows.append(c)
    result = build(rows)
    ratio = next(s for s in result.series if s.metric == "current_ratio")
    assert ratio.movements[0].status == "comparable"
    assert ratio.movements[0].absolute_change == 0


def test_each_year_uses_its_own_filing_even_when_later_report_revises_that_year():
    rows = [
        row("a", "2024-03-30", 100),
        row("b", "2025-03-29", 120),
        row("c", "2026-03-28", 132),
        comparative("bp", "2024-03-30", 100, "2025-03-29"),
        comparative("cp", "2025-03-29", 125, "2026-03-28"),
    ]
    s = build(rows).series[0]
    assert s.points[1].value == 125000000  # latest known level remains separately visible
    assert s.movements[0].percentage_change == 20
    assert s.movements[0].latest_value == 120000000
    assert s.movements[0].evidence_ids == ["bp", "b"]
    assert s.movements[1].percentage_change == Decimal("5.6")
    assert s.movements[1].evidence_ids == ["cp", "c"]


def test_same_filing_comparison_does_not_require_an_older_filing():
    s = build(
        [row("new", "2026-03-28", 120), comparative("prior", "2025-03-29", 100, "2026-03-28")]
    ).series[0]
    assert s.movements[0].status == "comparable"
    assert s.movements[0].percentage_change == 20
    assert s.movements[0].source_filing_url == "https://example.com/filing"


def test_statement_week_counts_bind_to_their_own_dated_columns():
    from agent_ui.reporting_dates import statement_period_durations

    def box(text, x, y):
        return {"text": text, "box": [[x, y], [x + 70, y], [x + 70, y + 15], [x, y + 15]]}

    page = {
        "page": 10,
        "boxes": [
            box("52 weeks ended", 200, 100),
            box("53 weeks ended", 400, 100),
            box("29 March", 200, 120),
            box("2025", 200, 140),
            box("30 March", 400, 120),
            box("2024", 400, 140),
        ],
    }
    result = statement_period_durations([page])
    assert result["2025-03-29"]["period_days"] == 364
    assert result["2024-03-30"]["period_days"] == 371
