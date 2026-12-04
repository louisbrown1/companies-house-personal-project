import pytest
from fixture_documents import extract_notes_fixture as extract
from fixture_documents import maturity_document as maturity
from fixture_documents import note_document as doc


def test_note_columns_and_blank_comparatives():
    d = doc(
        [
            [(800, "2026"), (1000, "2025")],
            [(800, "£'m"), (1000, "£'m")],
            [(140, "Wages and salaries"), (800, "618"), (1000, "591")],
            [(140, "Social security costs"), (800, "65")],
        ]
    )
    result = extract(d)
    assert result["pairs"]["wages_and_salaries"]["current"] == "618"
    assert result["pairs"]["wages_and_salaries"]["previous"] == "591"
    assert "social_security_costs" not in result["pairs"]


def test_notes_reject_wrong_company_years_and_units():
    rows = [
        [(800, "2026"), (1000, "2025")],
        [(800, "£'m"), (1000, "£'m")],
        [(140, "Wages and salaries"), (800, "618"), (1000, "591")],
    ]
    d = doc(rows)
    d["pages"][0]["boxes"][0]["text"] = "Other Limited"
    assert not extract(d)["pairs"]
    rows[0] = [(800, "2025"), (1000, "2025")]
    assert not extract(doc(rows))["pairs"]
    rows[0] = [(800, "2026"), (1000, "2025")]
    rows[1] = [(800, "?"), (1000, "?")]
    assert not extract(doc(rows))["pairs"]


def test_group_table_is_not_company_profit():
    d = doc(
        [
            [(140, "The overall B&M corporate Group position at each period end was as follows")],
            [(800, "2026"), (1000, "2025")],
            [(800, "£'m"), (1000, "£'m")],
            [(140, "Adjusted operating profit"), (800, "500"), (1000, "700")],
        ]
    )
    assert not extract(d)["pairs"]


def test_maturity_total_reconciliation():
    result = extract(maturity(1429))
    assert result["maturities"][0]["within_one_year"] == "219"
    assert result["maturities"][0]["total"] == "1429"
    assert not extract(maturity(1400))["maturities"]


def test_counterparty_balances_preserve_blank_values():
    d = doc(
        [
            [(800, "2026"), (1000, "2025")],
            [(800, "£'m"), (1000, "£'m")],
            [(140, "Non-interest-bearing intercompany loan receivables")],
            [(140, "Parent Limited"), (800, "132")],
        ]
    )
    result = extract(d)["counterparties"][0]
    assert result["current"] == "132"
    assert result["previous"] is None
    assert result["type"] == "receivable"


def test_group_undertaking_balances_preserve_direction_and_current_classification():
    d = doc(
        [
            [(140, "Amounts falling due within one year")],
            [(800, "2026"), (1000, "2025")],
            [(800, "GBP000"), (1000, "GBP000")],
            [(140, "Amounts due from group undertakings"), (800, "53,202"), (1000, "41,000")],
            [(140, "Amounts due to group undertakings"), (800, "1,104"), (1000, "2,456")],
        ]
    )
    notes = extract(d)
    assert notes["pairs"]["intercompany_receivables"]["current"] == "53202"
    assert notes["pairs"]["intercompany_receivables"]["classification"] == "current"
    assert notes["pairs"]["intercompany_payables"]["current"] == "1104"
    assert not any(k.startswith("intergroup_loan") for k in notes["pairs"])
    assert not any("intergroup_loan" in gap for gap in notes["gaps"])


def test_malformed_staff_comparative_requests_ocr_without_guessing():
    d = doc(
        [
            [(800, "2026"), (1000, "2025")],
            [(800, "GBP000"), (1000, "GBP000")],
            [(140, "Social security costs"), (800, "26,196"), (1000, "24;080")],
        ]
    )
    notes = extract(d)
    assert "social_security_costs" not in notes["pairs"]
    assert notes["retry_pages"] == [12]
    d["pages"][0]["boxes"][-1]["text"] = "24,080"
    assert extract(d)["pairs"]["social_security_costs"]["previous"] == "24080"


def test_group_balances_do_not_override_consolidated_scope():
    d = doc(
        [
            [(140, "Consolidated financial statements")],
            [(800, "2026"), (1000, "2025")],
            [(800, "GBP000"), (1000, "GBP000")],
            [(140, "Amounts due from group undertakings"), (800, "53,202"), (1000, "41,000")],
        ]
    )
    assert not extract(d)["pairs"]


def test_funding_coverage_requires_both_directions():
    from agent_ui.accounts_notes import missing_funding_directions

    notes = {"pairs": {"intercompany_payables": {}}, "counterparties": []}
    assert missing_funding_directions(notes) == ["receivable"]
    notes["pairs"]["intercompany_receivables"] = {}
    assert missing_funding_directions(notes) == []


@pytest.mark.parametrize("changed_day", [None, "27", "29"])
def test_separate_day_month_columns_bind_to_their_own_year(changed_day):
    import gzip
    import json
    from pathlib import Path

    from agent_ui.accounts_notes import extract_notes

    document = json.loads(
        gzip.decompress((Path(__file__).parent / "fixtures/split_note_dates.json.gz").read_bytes())
    )
    if changed_day:
        for box in document["pages"][0]["boxes"]:
            box["text"] = (
                box["text"]
                .replace("28 March", changed_day + " March")
                .replace("28March", changed_day + "March")
            )
    notes = extract_notes(document, "2026-03-28", "2025-03-29", "B & M RETAIL LIMITED", "retail")
    if changed_day:
        assert "wages_and_salaries" not in notes["pairs"]
    else:
        expected = {
            "wages_and_salaries": ("618", "591"),
            "social_security_costs": ("65", "40"),
            "share_based_payments": ("3", "3"),
            "pension_costs": ("10", "9"),
            "intergroup_loan_receivables": ("132", "69"),
            "intergroup_loan_payables": ("6", "230"),
        }
        assert {
            k: (notes["pairs"][k]["current"], notes["pairs"][k]["previous"]) for k in expected
        } == expected
        assert all(
            notes["pairs"][k]["scale"] == 1000000 and notes["pairs"][k]["scope"] == "company"
            for k in expected
        )
        assert any(c["current"] is None or c["previous"] is None for c in notes["counterparties"])
