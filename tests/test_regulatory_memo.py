"""Regulatory observations cross the memo boundary without losing source scope."""

import gzip
import json
from decimal import Decimal
from pathlib import Path

import pytest
from fixture_credit import COMPANY, FACILITY

from agent_ui.credit_knowledge import build_knowledge, persist_metrics
from agent_ui.credit_memo_evidence import collect_review_facts
from agent_ui.credit_memo_inputs import EvidenceReview
from agent_ui.evidence_builder import append_evidence
from agent_ui.evidence_graph import EvidenceGraph
from agent_ui.regulatory_evidence import reviewed_observation
from agent_ui.validation import EvidenceBundle


def bank_row(scope="company", external=False, **changes):
    number = COMPANY["company_number"]
    fact = dict(
        metric="lcr",
        value="150",
        scale=1,
        unit="%",
        period="2025-04-30",
        scope=scope,
        page=8,
        reporting_basis="average",
        averaging_window="12-month",
        excerpt="Liquidity coverage ratio 150%, twelve-month average.",
    )
    url = (
        "https://example.com/pillar3.pdf#page=8"
        if external
        else f"https://find-and-update.company-information.service.gov.uk/company/{number}/filing-history/test/document#page=8"
    )
    if external:
        fact.update(
            issuer_company_number=number,
            document_sha256="a" * 64,
            publisher_identity_url="https://example.com/legal",
        )
    fact.update(changes)
    bundle = EvidenceBundle(evidence=[], uncertainty=[])
    append_evidence(
        bundle.evidence,
        claim="banking_regulatory_metric",
        source={"url": url, "kind": "other"},
        verbatim_excerpt=fact["excerpt"],
        structured_fact={"banking_regulatory_metric": fact},
        confidence=0.9,
    )
    return collect_review_facts(bundle, number, {url.partition("#")[0]: "a" * 64})


def bank_facts():
    return [
        dict(
            id="loans",
            metric="customer_loans",
            scope="company",
            period="2025-04-30",
            value="80",
            scale=1,
            currency="GBP",
            url="https://example.com/accounts",
        ),
        dict(
            id="deposits",
            metric="customer_deposits",
            scope="company",
            period="2025-04-30",
            value="100",
            scale=1,
            currency="GBP",
            url="https://example.com/accounts",
        ),
    ]


@pytest.mark.parametrize("external", [False, True])
def test_reviewed_published_ratios_keep_basis_and_group_out_of_borrower(
    external, monkeypatch, tmp_path
):
    from agent_ui import evidence_graph
    from agent_ui.credit_assessment import assess_credit
    from agent_ui.memo_context import build_packages

    rows = bank_row("group", external)
    reviews = {rows[0]["id"]: EvidenceReview(status="confirmed")}
    k = build_knowledge(COMPANY, bank_facts(), rows, reviews)
    own = next(m for m in k.metrics if m.metric == "lcr" and m.scope == "company")
    group = next(m for m in k.metrics if m.metric == "lcr" and m.scope == "group")
    assert own.value is None
    assert group.status == "published" and group.value == Decimal(150)
    assert group.reporting_basis == "average" and group.averaging_window == "12-month"
    assert group.entity_number == COMPANY["company_number"]
    monkeypatch.setattr(evidence_graph, "DEFAULT_PATH", tmp_path / "graph.db")
    persist_metrics(k, rows + bank_facts(), reviews)
    assert k.graph_snapshot
    with EvidenceGraph() as graph:
        record = graph.db.execute(
            "select payload from nodes where snapshot=? and id=?", (k.graph_snapshot, rows[0]["id"])
        ).fetchone()
    assert json.loads(record[0])["kind"] == "regulatory"
    assessment = assess_credit(FACILITY, [], rows, reviews)
    assessment.knowledge = k
    packages = build_packages(COMPANY, FACILITY, assessment, rows, reviews)
    assert all(
        rows[0]["id"] not in p.evidence_ids
        for package in packages
        if package.scope == "company"
        for p in package.points
    )
    assert any(
        rows[0]["id"] in p.evidence_ids
        for package in packages
        if package.scope == "group"
        for p in package.points
    )


@pytest.mark.parametrize(
    "change",
    [
        "unreviewed",
        "excluded",
        "value",
        "period",
        "scope",
        "basis",
        "hash",
        "entity",
        "unspecified",
        "conflict",
    ],
)
def test_unreviewed_tampered_or_ambiguous_observations_never_publish(change):
    rows = bank_row()
    r = rows[0]
    reviews = {r["id"]: EvidenceReview(status="confirmed")}
    if change == "unreviewed":
        reviews = {}
    elif change == "excluded":
        reviews[r["id"]] = EvidenceReview(status="excluded", reason="Wrong source")
    elif change == "value":
        r["value"] = "999"
    elif change == "period":
        r["period"] = "2026-04-30"
    elif change == "scope":
        r["scope"] = "group"
    elif change == "basis":
        r["reporting_basis"] = "point_in_time"
    elif change == "hash":
        r["source_pdf_sha256"] = "b" * 64
    elif change == "entity":
        r["company_number"] = "99999999"
    elif change == "unspecified":
        rows = bank_row(reporting_basis="unspecified", averaging_window=None)
    else:
        other = bank_row(value="151")[0]
        other["id"] = "ev_999"
        rows.append(other)
        reviews[other["id"]] = EvidenceReview(status="confirmed")
    k = build_knowledge(COMPANY, bank_facts(), rows, reviews)
    assert all(m.status != "published" for m in k.metrics)


def test_external_parent_or_unresolved_perimeter_cannot_become_borrower_ratios():
    assert not bank_row(external=True, issuer_company_number="99999999")
    assert not bank_row(external=True, related_bank_company_number=COMPANY["company_number"])
    assert not bank_row(scope="bank (regulatory perimeter unspecified)")


def test_sfcr_adapter_preserves_reconciled_coverage_and_rejects_other_entity():
    from agent_ui.insurance_solvency import SolvencyRatio
    from agent_ui.regulatory_evidence import PublishedObservation

    fact = SolvencyRatio(
        metric="scr_coverage",
        company_name="Example insurer",
        company_number=COMPANY["company_number"],
        period="2025-04-30",
        eligible_own_funds=100,
        capital_requirement=50,
        value=200,
        published_percent=200,
        page=2,
        excerpt="Eligible own funds 100; SCR 50; coverage 200%.",
        identity_excerpt="Example insurer legal identity",
        period_excerpt="For year ended 30 April 2025",
        unit_excerpt="All amounts GBP thousands",
        document_sha256="a" * 64,
    )
    observation = PublishedObservation(
        entity_number=COMPANY["company_number"],
        source_url="https://example.com/sfcr.pdf#page=2",
        document_sha256="a" * 64,
        fact=fact,
    )
    r = observation.row("ev_100")
    assert reviewed_observation(r).fact.value == 200
    with pytest.raises(ValueError):
        PublishedObservation(
            entity_number="99999999",
            source_url=observation.source_url,
            document_sha256="a" * 64,
            fact=fact,
        )


def test_hiscox_live_sfcr_reaches_reviewed_catalogue_without_financial_reconstruction():
    from agent_ui.credit_assessment import assess_credit
    from agent_ui.insurance_solvency import add_solvency_evidence
    from agent_ui.memo_context import build_packages, default_selection

    fixtures = Path(__file__).parent / "fixtures"
    with gzip.open(fixtures / "hiscox_reviewed_sfcr.json.gz", "rt", encoding="utf-8") as stream:
        source = json.load(stream)
    with gzip.open(fixtures / "sector_credit_cases.json.gz", "rt", encoding="utf-8") as stream:
        case = json.load(stream)["hiscox"]
    bundle = EvidenceBundle(evidence=[], uncertainty=[])
    add_solvency_evidence(
        bundle, {"financial_observations": []}, {"insurance_supplements": source["sources"]}
    )
    rows = collect_review_facts(bundle, case["company"]["company_number"])
    assert len(rows) == 2
    rows += [r for r in case["rows"] if r.get("business_profile")]
    reviews = {r["id"]: EvidenceReview(status="confirmed") for r in rows}
    k = build_knowledge(case["company"], [], rows, reviews)
    published = {m.metric: m for m in k.metrics if m.status == "published"}
    assert published["scr_coverage"].value == Decimal("136.10")
    assert published["mcr_coverage"].value == Decimal("544.40")
    assert all(m.scope == "company" and m.entity_number == "00070234" for m in published.values())
    assessment = assess_credit(FACILITY, [], rows, reviews)
    assessment.knowledge = k
    means = next(
        p
        for p in build_packages(case["company"], FACILITY, assessment, rows, reviews)
        if p.section == "means"
    )
    selected = [p for p in means.points if p.id in default_selection(means)]
    assert any("scr coverage: 136.10" in p.text for p in selected)
    assert not any(
        m.status == "published" for m in build_knowledge(case["company"], [], rows, {}).metrics
    )
