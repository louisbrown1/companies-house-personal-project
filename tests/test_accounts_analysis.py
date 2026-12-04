from fixture_accounts import analyse
from fixture_accounts import financial_filing as filing


def pair():
    new = filing(
        "2026-03-28",
        {
            "revenue": 4624,
            "cost_of_sales": -2966,
            "gross_profit": 1658,
            "administrative_expenses": -1331,
            "operating_profit": 327,
        },
    )
    old = filing(
        "2025-03-29",
        {
            "revenue": 4489,
            "cost_of_sales": -2813,
            "gross_profit": 1676,
            "administrative_expenses": -1184,
            "operating_profit": 492,
        },
    )
    new["comparatives"] = {k: dict(v) for k, v in old["figures"].items()}
    return new, old


def test_profit_bridge_reconciles_without_inventing_business_cause():
    text, _ = analyse(*pair())
    assert "cost-of-sales impact -153.00" in text
    assert "gross-profit movement -18.00" in text
    assert "administrative-expense impact -147.00" in text
    assert "total operating-profit movement -165.00" in text
    assert "does not establish their underlying business causes" in text


def test_inconsistent_bridge_is_withheld():
    new, old = pair()
    new["figures"]["operating_profit"]["value"] = "328"
    text, bundle = analyse(new, old)
    assert "Operating profit bridge (" not in text
    assert any("arithmetic does not reconcile" in gap for gap in bundle.uncertainty)


def test_inconsistent_comparative_cost_line_withholds_bridge():
    new, old = pair()
    new["comparatives"]["cost_of_sales"]["value"] = "-2800"
    text, bundle = analyse(new, old)
    assert "Operating profit bridge (" not in text
    assert any("arithmetic does not reconcile" in gap for gap in bundle.uncertainty)


def test_reconciled_restatement_uses_same_filing_instead_of_older_original():
    new, old = pair()
    new["comparatives"]["cost_of_sales"]["value"] = "-2800"
    new["comparatives"]["gross_profit"]["value"] = "1689"
    new["comparatives"]["operating_profit"]["value"] = "505"
    text, _ = analyse(new, old)
    assert "cost-of-sales impact -166.00" in text
    assert "total operating-profit movement -178.00" in text


def test_lease_and_group_flows_are_not_double_counted_or_called_debt_cover():
    new = filing(
        "2026-03-28",
        {
            "current_liabilities_leases": -172,
            "non_current_liabilities_leases": -997,
            "lease_principal_paid": -153,
            "lease_interest_paid": -56,
            "operating_cash_flow": 628,
            "intragroup_investing_cash_flow": 74,
            "intragroup_financing_cash_flow": -360,
            "dividends_paid": -75,
        },
    )
    text, _ = analyse(new)
    assert "lease liabilities total 1,169.00" in text
    assert "combined 209.00" in text
    assert "combined -286.00" in text
    assert "Dividends paid 75.00, shown separately" in text
    assert "not a debt-service coverage ratio" in text
    assert "not undiscounted future payments" in text


def test_missing_transfers_are_not_treated_as_zero():
    text, _ = analyse(filing("2026-03-28", {"dividends_paid": 75}))
    assert "combined" not in text
    assert "does not identify the recipient" in text


def test_current_intercompany_receivable_is_not_rendered_as_noncurrent_loan():
    new = filing("2025-12-31", {"current_assets": 112.463, "current_liabilities": 104.509})
    new["notes"] = {
        "pairs": {
            "intercompany_receivables": {
                "current": "53202",
                "previous": "41000",
                "period": "2025-12-31",
                "prior_period": "2024-12-31",
                "currency": "GBP",
                "scale": 1000,
                "page": 28,
                "excerpt": "Amounts due from group undertakings",
                "classification": "current",
                "scope": "company",
            }
        },
        "excerpts": [],
        "maturities": [],
        "counterparties": [],
        "gaps": [],
    }
    text, _ = analyse(new)
    assert "current classification; not necessarily loans" in text
    assert "53.202m" in text
    assert "non-current funding receivable" not in text
