import gzip
import json
from decimal import Decimal
from pathlib import Path

import pytest
from fixture_credit import COMPANY, row

from agent_ui import credit_knowledge as knowledge
from agent_ui.credit_memo_evidence import reviewed_facts
from agent_ui.credit_memo_inputs import EvidenceReview


def fact(eid, metric, value, scope="company"):
    r = row(eid, "2025-04-30", value)
    r.update(metric=metric, scale=1, scope=scope, excerpt=metric + " | " + str(value))
    return r


def test_catalogue_and_profiles_keep_bank_metrics_distinct_from_corporate_ratios():
    facts = [fact("loans", "customer_loans", 80), fact("deposits", "customer_deposits", 100)]
    k = knowledge.build_knowledge(COMPANY, facts)
    assert k.selection.profile == "banking" and k.selection.status == "supported"
    result = {r.metric: r for r in k.metrics if r.scope == "company"}
    assert result["loan_deposit_ratio"].value == Decimal("80")
    assert result["current_ratio"].status == "not_applicable"
    assert result["lcr"].status == "missing_inputs"
    assert "not LCR or NSFR" in k.guidance


@pytest.mark.parametrize("change", ["group", "currency", "source", "zero", "duplicate"])
def test_metric_combinations_reject_incompatible_inputs(change):
    facts = [fact("a", "total_equity", 20), fact("b", "total_assets", 100)]
    if change == "group":
        facts[1]["scope"] = "group"
    elif change == "currency":
        facts[1]["currency"] = "USD"
    elif change == "source":
        facts[1]["url"] = "https://example.com/other"
    elif change == "zero":
        facts[1]["value"] = "0"
    else:
        facts.append({**facts[1], "id": "c"})
    k = knowledge.build_knowledge(COMPANY, facts)
    result = next(r for r in k.metrics if r.metric == "equity_to_assets" and r.scope == "company")
    assert result.value is None and result.status in {"missing_inputs", "needs_source_validation"}


def test_sic_and_group_indicators_cannot_establish_borrower_business_model():
    k = knowledge.build_knowledge(
        {**COMPANY, "sic_codes": ["58290"]},
        [fact("a", "customer_loans", 80, "group"), fact("b", "customer_deposits", 100, "group")],
    )
    assert k.selection.status == "unresolved" and k.selection.candidate == "software"
    assert "Provisional research guidance" in k.guidance
    assert next(r for r in k.metrics if r.metric == "arr").status == "applicability_unresolved"


def test_reviewed_insurance_profile_does_not_apply_solvency_to_a_broker():
    number = COMPANY["company_number"]
    r = dict(
        id="profile",
        kind="note",
        metric="business_profile",
        scope="company",
        period="2025-04-30",
        page=4,
        url=f"https://find-and-update.company-information.service.gov.uk/company/{number}/filing-history/example/document",
        excerpt="The company acts as an insurance broker.",
        business_profile=dict(
            profile="insurance_broker",
            status="supported",
            company_number=number,
            period="2025-04-30",
            pdf_sha256="a" * 64,
            evidence=[
                dict(
                    profile="insurance_broker",
                    page=4,
                    quotation="The company acts as an insurance broker.",
                )
            ],
        ),
    )
    k = knowledge.build_knowledge(COMPANY, [], [r], {"profile": EvidenceReview(status="confirmed")})
    assert k.selection.status == "supported" and k.selection.profile == "general_corporate"
    assert next(x for x in k.metrics if x.metric == "scr_coverage").status == "not_applicable"
    assert knowledge.build_knowledge(COMPANY, [], [r], {}).selection.status == "unresolved"


def test_derived_metric_graph_has_source_edges_and_keeps_group_separate(monkeypatch, tmp_path):
    from agent_ui import evidence_graph

    monkeypatch.setattr(evidence_graph, "DEFAULT_PATH", tmp_path / "graph.db")
    rows = [
        fact("a", "total_equity", 20),
        fact("b", "total_assets", 100),
        fact("g", "total_assets", 999, "group"),
    ]
    for r in rows:
        r["url"] = (
            f"https://find-and-update.company-information.service.gov.uk/company/{COMPANY['company_number']}/filing-history/example/document#page=3"
        )
        r.update(page=3, source_pdf_sha256="a" * 64)
    reviews = {r["id"]: EvidenceReview(status="confirmed") for r in rows}
    k = knowledge.build_knowledge(COMPANY, rows)
    knowledge.persist_metrics(k, rows, reviews)
    assert k.graph_snapshot
    with evidence_graph.EvidenceGraph() as graph:
        edges = graph.db.execute(
            "select target from edges where snapshot=? and relation=?",
            (k.graph_snapshot, "calculated_from"),
        ).fetchall()
    assert {e[0] for e in edges} == {"a", "b"}


@pytest.mark.parametrize(
    "case,profile,expected",
    [
        (
            "barclays",
            "banking",
            {("loan_deposit_ratio", "company"): "87.64", ("loan_deposit_ratio", "group"): "88.13"},
        ),
        ("hiscox", "insurance", {("equity_to_assets", "company"): "21.47"}),
        (
            "bm",
            "general_corporate",
            {("current_ratio", "company"): "1.53", ("operating_margin", "company"): "7.07"},
        ),
    ],
)
def test_live_sector_cases_preserve_profile_and_ratio_scope(case, profile, expected):
    with gzip.open(
        Path(__file__).parent / "fixtures/sector_credit_cases.json.gz", "rt", encoding="utf-8"
    ) as stream:
        data = json.load(stream)[case]
    rows = data["rows"]
    reviews = {key: EvidenceReview.model_validate(value) for key, value in data["reviews"].items()}
    result = knowledge.build_knowledge(
        data["company"], reviewed_facts(rows, reviews), rows, reviews
    )
    assert result.selection.profile == profile
    indexed = {row["id"]: row for row in rows}
    metrics = {(m.metric, m.scope): m for m in result.metrics}
    for key, value in expected.items():
        metric = metrics[key]
        assert metric.status == "calculated"
        assert metric.value.quantize(Decimal("0.01")) == Decimal(value)
        assert all(indexed[eid]["scope"] == metric.scope for eid in metric.evidence_ids)
    if case in {"barclays", "hiscox"}:
        assert result.selection.status == "supported"
        assert metrics["current_ratio", "company"].status == "not_applicable"
    if case == "hiscox":
        assert metrics["scr_coverage", "company"].status == "missing_inputs"
        assert metrics["combined_ratio", "company"].status == "applicability_unresolved"
    if case == "bm":
        assert result.selection.status == "unresolved"
        assert metrics["current_ratio", "group"].value is None
