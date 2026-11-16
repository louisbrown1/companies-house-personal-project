import gzip
import json
from pathlib import Path

import pytest

from agent_ui.hybrid_accounts import candidate_rows


@pytest.fixture
def document():
    with gzip.open(Path(__file__).parent / "fixtures/bank_scope_bands.json.gz") as source:
        return json.load(source)


def test_bank_of_scotland_ratios_use_only_source_verified_bank_cells(document):
    expected = {
        "customer_loans": "306405",
        "customer_deposits": "167586",
        "total_assets": "336117",
        "total_equity": "16963",
    }
    recovered = {}
    for row in candidate_rows(document, "bank"):
        if row["mapping"] in expected:
            (cell,) = row["cells"]
            assert (cell["scope"], cell["period"], cell["scale"], cell["currency"]) == (
                "company",
                "2025-12-31",
                1000000,
                "GBP",
            )
            assert cell["page"] == 25 and cell["source_text"] in row["excerpt"]
            recovered[row["mapping"]] = cell["value"]
    assert recovered == expected


def test_verified_units_keep_two_scope_pairs_distinct(document):
    boxes = document["pages"][0]["boxes"]
    for box in boxes:
        if box["text"] in {"€m", "£m"}:
            box.update(text="£m", score=1)
    row = next(r for r in candidate_rows(document, "bank") if r["mapping"] == "customer_loans")
    assert [(c["scope"], c["period"], c["value"]) for c in row["cells"]] == [
        ("group", "2025-12-31", "312855"),
        ("group", "2024-12-31", "300789"),
        ("company", "2025-12-31", "306405"),
        ("company", "2024-12-31", "294782"),
    ]


@pytest.mark.parametrize("change", ["shifted_band", "wrong_year", "foreign_unit"])
def test_uncertain_bank_header_withholds_cells(document, change):
    boxes = document["pages"][0]["boxes"]
    if change == "shifted_band":
        bank = next(b for b in boxes if b["text"] == "The Bank")
        bank["box"] = [[x - 180, y] for x, y in bank["box"]]
    elif change == "wrong_year":
        next(b for b in boxes if b["text"] == "2025")["text"] = "2023"
    else:
        next(b for b in boxes if b["text"] == "£m" and b["score"] >= 0.96)["text"] = "€m"
    assert not candidate_rows(document, "bank")
