from fixture_credit import FACILITY, assessment, comparative, row


def test_credit_report_explains_divergent_sales_and_profit_without_changing_decision():
    rows = []
    for metric, prior, current in [("revenue", 100, 110), ("operating_profit", 20, 15)]:
        a = row(metric + "a", "2025-03-29", prior)
        a["metric"] = metric
        b = row(metric + "b", "2026-03-28", current)
        b["metric"] = metric
        c = comparative(metric + "p", "2025-03-29", prior, "2026-03-28")
        c["metric"] = metric
        rows += [a, b, c]
    result = assessment(rows)
    report = result.credit_report
    assert "Revenue growth has not translated" in report.credit_view
    assert result.recommendation == "Defer pending information"
    assert "£25,000,000" in report.credit_view
    assert any("25.00%" in p.text for p in report.movements)
    assert all(set(p.evidence_ids) <= {r["id"] for r in rows} for p in report.movements)
    assert all("cause remains unestablished" in p.text for p in report.movements)
    assert result.financial_history.period_limit == 3
    assert report.decision_requirements == result.required_information


def test_group_trend_cannot_drive_borrower_credit_view():
    rows = []
    for metric, values in [("revenue", (100, 110)), ("operating_profit", (20, 15))]:
        for period, value in zip(("2025-03-29", "2026-03-28"), values):
            r = row(metric + period, period, value)
            r.update(scope="group", metric=metric)
            rows.append(r)
    result = assessment(rows, facility=FACILITY)
    assert "Revenue growth has not translated" not in result.credit_report.credit_view
    assert not result.credit_report.movements
    assert all(s.scope == "group" for s in result.financial_history.series)


def test_reviewed_same_filing_comparative_preserves_operating_profit_risk():
    a = row("now", "2026-03-28", 75)
    a["metric"] = "operating_profit"
    b = comparative("prior", "2025-03-29", 100, "2026-03-28")
    b["metric"] = "operating_profit"
    change = {
        "id": "growth",
        "kind": "calculation",
        "metric": "operating_profit_growth",
        "scope": "company",
        "period": "2026-03-28",
        "inputs": ["now", "prior"],
    }
    result = assessment([a, b, change])
    assert result.campari.ability.status == "concern"
    assert any(
        f.evidence_ids == ["now", "prior"] and "-25.00%" in f.reason for f in result.findings
    )
    assert any(e.evidence_id == "prior" for e in result.campari.ability.evidence)


def test_bank_same_filing_ratios_and_income_keep_group_separate():
    rows = []
    for scope, multiplier in [("company", 1), ("group", 2)]:
        for metric, prior, current in [
            ("customer_loans", 80, 90),
            ("customer_deposits", 100, 120),
            ("total_equity", 10, 12),
            ("total_assets", 200, 220),
            ("net_interest_income", 8, 9),
            ("profit_before_tax", 3, 4),
        ]:
            a = row(scope + metric, "2025-12-31", current * multiplier)
            b = comparative(scope + metric + "p", "2024-12-31", prior * multiplier, "2025-12-31")
            for r in (a, b):
                r.update(metric=metric, scope=scope, period_days=None)
            rows += [a, b]
    result = assessment(rows)
    series = {(s.scope, s.metric): s for s in result.financial_history.series}
    loans = series[("company", "loan_deposit_ratio")].movements[-1]
    assert loans.previous_value == 80
    assert loans.latest_value == 75
    assert loans.absolute_change == -5
    assert loans.source_filing_url == "https://example.com/filing"
    equity = series[("company", "equity_assets_ratio")].movements[-1]
    assert str(round(equity.latest_value, 2)) == "5.45"
    assert all(e.startswith("company") for e in equity.evidence_ids)
    report = result.credit_report
    assert any("Net interest income increased" in p.text for p in report.movements)
    assert all(all(e.startswith("company") for e in p.evidence_ids) for p in report.movements)
    assert report.group_movements
    assert all("not the standalone borrower" in p.text for p in report.group_movements)
    assert all(all(e.startswith("group") for e in p.evidence_ids) for p in report.group_movements)
    assert "not LCR or NSFR" in report.liquidity.text
    assert "not CET1" in report.liquidity.text
    income = series[("company", "net_interest_income")].movements[-1]
    assert income.percentage_change is None
    assert income.status == "qualified"


def test_financial_review_without_facility_does_not_invent_request():
    from agent_ui.credit_report import build_credit_report

    result = assessment([])
    report = build_credit_report(result, result.financial_history, None)
    assert "proposed" not in report.credit_view
    assert "£25,000,000" not in report.credit_view
    assert result.summary in report.credit_view


def test_group_income_profit_contrast_requires_same_filing_and_stays_group_context():
    rows = []
    for metric, old, new in [("total_income", 100, 110), ("profit_before_tax", 30, 20)]:
        a = row(metric, "2025-12-31", new)
        b = comparative(metric + "p", "2024-12-31", old, "2025-12-31")
        for r in (a, b):
            r.update(metric=metric, scope="group")
        rows += [a, b]
    report = assessment(rows).credit_report
    assert "Income rose while pre-tax profit fell" in report.group_movements[0].text
    assert "not the standalone borrower" in report.group_movements[0].text
    assert set(report.group_movements[0].evidence_ids) == {r["id"] for r in rows}
    assert "Income rose" not in report.credit_view
    for r in rows:
        if r["metric"] == "profit_before_tax":
            r["url"] = "https://example.com/other-filing"
    assert not any(
        "Income rose while" in p.text for p in assessment(rows).credit_report.group_movements
    )
