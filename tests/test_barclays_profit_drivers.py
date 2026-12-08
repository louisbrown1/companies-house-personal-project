import json
import re
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_ui.credit_memo_inputs import EvidenceReview
from agent_ui.credit_report import build_credit_report
from agent_ui.financial_history import build_financial_history
from agent_ui.financial_movements import explain_movements
from agent_ui.verified_notes import carry_verified_notes

FIXTURES = Path(__file__).parent / "fixtures"


def workspace():
    records = json.loads((FIXTURES / "barclays_profit_notes.json").read_text(encoding="utf-8"))
    rows = json.loads((FIXTURES / "barclays_profit_figures.json").read_text())
    return carry_verified_notes(
        {"rows": rows, "reviews": {r["id"]: {"status": "confirmed"} for r in rows}, "revision": 0},
        records,
        {records[0]["document_url"]: records[0]["pdf_sha256"]},
    )


def report(w, tmp_path):
    reviews = {k: EvidenceReview.model_validate(v) for k, v in w["reviews"].items()}
    history = explain_movements(
        build_financial_history(w["rows"], reviews),
        w["rows"],
        reviews,
        graph_path=tmp_path / "graph.db",
    )
    credit = build_credit_report(
        SimpleNamespace(summary="Historical review", findings=[], required_information=[]),
        history,
        None,
        rows=w["rows"],
        reviews=reviews,
    )
    return history, credit


def test_reviewed_profit_reconciliation_and_management_explanations_are_group_only(tmp_path):
    w = workspace()
    history, credit = report(w, tmp_path)
    latest = {s.metric: s.movements[-1] for s in history.series if s.scope == "group"}
    assert latest["profit_before_tax"].absolute_change == Decimal(-235_000_000)
    assert latest["profit_after_tax"].absolute_change == Decimal(-26_000_000)
    lookup = {r["id"]: r for r in w["rows"]}
    for metric in ("profit_before_tax", "profit_after_tax"):
        m = latest[metric]
        assert len(m.explanation_ids) == 2
        assert all(lookup[e]["metric"] == metric + "_drivers" for e in m.explanation_ids)
        assert all(lookup[e]["scope"] == "group" for e in m.explanation_ids)
    assert any(
        "not independently corroborated" in t for t in latest["profit_before_tax"].explanations
    )
    assert any("£133m" in t for t in latest["profit_after_tax"].explanations)
    company = " ".join(p.text for p in credit.movements)
    assert "£85m" in company and "merger reserve" in company
    assert "cannot be substituted" in company
    assert all(
        not m.explanation_ids for s in history.series if s.scope == "company" for m in s.movements
    )
    assert "reviewed profit discussion below" in credit.group_movements[0].text


def test_source_table_arithmetic_reconciles_without_double_counting_acquisition_gain():
    w = workspace()
    statement = next(r["excerpt"] for r in w["rows"] if r.get("kind") and r["page"] == 198)

    def pair(label):
        m = re.search(re.escape(label) + r" (\(?[\d,]+\)?) / (\(?[\d,]+\)?)", statement)
        return [Decimal(v.replace(",", "").replace("(", "-").replace(")", "")) for v in m.groups()]

    income, costs, impairment, profit = (
        pair(k)
        for k in [
            "Total income",
            "Operating expenses",
            "Credit impairment charges",
            "Profit before tax",
        ]
    )
    for i in (0, 1):
        assert income[i] + costs[i] + impairment[i] == profit[i]
    assert (income[0] - income[1]) + (costs[0] - costs[1]) + (impairment[0] - impairment[1]) == -235
    assert -235 - (Decimal(731) - Decimal(940)) == -26
    interpretation = next(
        v["reason"]
        for k, v in w["reviews"].items()
        if k == next(r["id"] for r in w["rows"] if r.get("kind") and r["page"] == 198)
    )
    assert "already within income" in interpretation


@pytest.mark.parametrize("change", ["scope", "hash", "period", "review"])
def test_standalone_limitations_require_matching_source_and_review(tmp_path, change):
    w = deepcopy(workspace())
    notes = [r for r in w["rows"] if r.get("metric") == "profit_disclosure_limitations"]
    for row in notes:
        if change == "scope":
            row["scope"] = "group"
        if change == "hash":
            row["source_pdf_sha256"] = "0" * 64
        if change == "period":
            row["period"] = "2024-12-31"
        if change == "review":
            w["reviews"][row["id"]]["status"] = "excluded"
    _, credit = report(w, tmp_path)
    assert not any(p.title.endswith("profit disclosure and limits") for p in credit.movements)
