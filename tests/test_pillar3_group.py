import pytest

from agent_ui.banking_notes import add_banking_note_evidence
from agent_ui.peer_comparison import load_peer_runbook, measurements
from agent_ui.pillar3_group import parent_group_metrics
from agent_ui.report_evidence import build_evidence
from agent_ui.report_rendering import render_report

BANK = "Example Bank Limited"
PARENT = "Example Group Holdings Limited"
PERIOD = "2026-03-31"


def pages():
    return [
        f"Pillar 3 disclosures on capital and risk management for {PARENT} (the Group) as at 31 March 2026. The Group's principal subsidiary is {BANK} (the Bank). This report is published as {PARENT}.",
        "4.1. Key metrics\n31 March 2026 31 March 2025\nCommon Equity Tier 1 ratio (%) 28.58 % 31.55 %\nTotal capital ratio (%) 28.58 % 31.55 %",
        "31 March 2026 31 March 2025\nLiquidity Coverage Ratio(b)\nLiquidity Coverage Ratio (%) 569.01 % 515.73 %\nNet Stable Funding Ratio(b)\nNet stable funding ratio (%) 246.87 % 242.10 %\n(b) The LCR and NSFR represent averages over the year.",
    ]


def test_group_ratio_provenance_and_averaging_basis():
    rows = parent_group_metrics(pages(), BANK, PERIOD)
    assert len(rows) == 8
    assert all(
        r["scope"] == "group" and r["reporting_entity"] == PARENT and r["related_bank"] == BANK
        for r in rows
    )
    lcr = next(r for r in rows if r["metric"] == "lcr" and r["period"] == PERIOD)
    assert (lcr["value"], lcr["page"], lcr["reporting_basis"], lcr["averaging_window"]) == (
        "569.01",
        3,
        "average",
        "year",
    )
    source = pages()
    source[2] = source[2].replace("averages over the year", "disclosed ratios")
    assert all(
        r["reporting_basis"] == "unspecified"
        for r in parent_group_metrics(source, BANK, PERIOD)
        if r["metric"] == "lcr"
    )


@pytest.mark.parametrize(
    "before,after",
    [
        (
            "principal subsidiary is Example Bank Limited",
            "principal subsidiary is Another Bank Limited",
        ),
        ("published as Example Group Holdings Limited", "published as Another Group Limited"),
        ("as at 31 March 2026", "as at 30 March 2026"),
        ("31 March 2026 31 March 2025", "31 March 2025 31 March 2026"),
    ],
)
def test_group_binding_fails_closed(before, after):
    assert not parent_group_metrics([p.replace(before, after) for p in pages()], BANK, PERIOD)


def test_group_figures_are_separate_in_report_and_peer_inputs():
    bundle, groups = build_evidence(
        {
            "company_number": "12345678",
            "profile": {"company_name": BANK, "company_number": "12345678"},
        },
        None,
        {},
    )
    groups["banking"] = True
    group = {
        "parent_group_disclosure": True,
        "period": PERIOD,
        "url": "https://example.com/group.pdf",
        "source_kind": "other",
        "banking_notes": {
            "metrics": parent_group_metrics(pages(), BANK, PERIOD),
            "disclosures": [],
            "gaps": [],
        },
    }
    add_banking_note_evidence(bundle, groups, [group])
    assert not groups["regulatory_metrics"] and not groups["banking_note_observations"]
    report = render_report(bundle, groups, [])
    bank, parent = report.split("### Parent-group Pillar 3 disclosures")
    assert "569.01%" not in bank and "LCR): unavailable" in bank
    assert f"{PARENT} (group), {PERIOD} — LCR 569.01% (average over the year)" in parent
    accounts = {"filings": [{"period": PERIOD, "figures": {}}], "supplemental_filings": [group]}
    assert not measurements("12345678", accounts, load_peer_runbook("bank")[0])[0]


def test_parent_group_cannot_close_bank_gaps_or_use_bank_columns():
    from agent_ui.evidence_models import resolve_metric_gaps

    rows = parent_group_metrics(pages(), BANK, PERIOD)
    notes = {
        "gap_records": [
            {"code": "missing_metric", "metric": "lcr", "period": PERIOD, "message": "LCR missing"}
        ],
        "gaps": ["LCR missing"],
    }
    resolve_metric_gaps(notes, rows)
    assert notes["gap_records"][0]["status"] == "open" and notes["gaps"] == ["LCR missing"]
    source = pages()
    source[1] = source[1].replace("Common Equity", "Bank\nCommon Equity")
    assert not parent_group_metrics(source, BANK, PERIOD)
