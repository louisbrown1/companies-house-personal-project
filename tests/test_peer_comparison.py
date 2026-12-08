import asyncio
from copy import deepcopy
from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from agent_ui import peer_comparison as peers
from agent_ui.peer_models import PeerComparison, PeerMeasurement
from agent_ui.validation import EvidenceBundle


def accounts(period="2025-03-31", loans="80", deposits="100", scale=1000000):
    figures = {
        key: dict(
            value=value,
            currency="GBP",
            scale=scale,
            period=period,
            scope="company",
            page=2,
            excerpt=f"{key} {value}",
        )
        for key, value in {
            "customer_loans": loans,
            "customer_deposits": deposits,
            "total_equity": "10",
            "total_assets": "200",
        }.items()
    }
    return {
        "filings": [
            {"period": period, "url": "https://example.com/accounts.pdf", "figures": figures}
        ],
        "gaps": [],
    }


def policy():
    return peers.load_peer_runbook("bank")[0]


def measures(number="12345678", **kwargs):
    return peers.measurements(number, accounts(**kwargs), policy())[0]


def test_scale_normalisation_and_percentage_point_difference():
    data = accounts()
    data["filings"][0]["figures"]["customer_loans"].update(value="80000", scale=1000)
    left, _ = peers.measurements("12345678", data, policy())
    right = measures("87654321", loans="70")
    comparisons, _ = peers.compare_measurements(left, right, policy())
    assert comparisons[0].subject.value == 80
    assert comparisons[0].difference == 10
    assert comparisons[0].difference_unit == "percentage_points"


def test_asset_size_gate_uses_comparison_period_and_rejects_conflicts():
    comparison = peers.compare_measurements(measures(), measures("87654321"), policy())[0][0]
    subject, peer = accounts(), accounts()
    assert peers.size_compatibility(subject, peer, comparison, 10) is None
    peer["filings"][0]["figures"]["total_assets"]["value"] = "2001"
    assert "10" in peers.size_compatibility(subject, peer, comparison, 10)
    peer = accounts(period="2024-03-31")
    assert "could not be validated" in peers.size_compatibility(subject, peer, comparison, 10)
    peer = accounts()
    conflicting = deepcopy(peer["filings"][0])
    conflicting["figures"]["total_assets"]["value"] = "201"
    peer["filings"].append(conflicting)
    assert "could not be validated" in peers.size_compatibility(subject, peer, comparison, 10)


@pytest.mark.parametrize("denominator", ["0", "-100"])
def test_invalid_denominators_withheld(denominator):
    values, gaps = peers.measurements("12345678", accounts(deposits=denominator), policy())
    assert "loans_to_deposits" not in {v.metric for v in values}
    assert gaps


@pytest.mark.parametrize(
    "change",
    [
        {"scope": "group"},
        {"period": "2024-03-31"},
        {"currency": "USD"},
        {"value": "NaN"},
        {"excerpt": ""},
    ],
)
def test_invalid_or_incompatible_source_inputs_rejected(change):
    data = accounts()
    data["filings"][0]["figures"]["customer_loans"].update(change)
    values, _ = peers.measurements("12345678", data, policy())
    assert "loans_to_deposits" not in {v.metric for v in values}


def test_period_window_enforced_and_disclosed():
    values, gaps = peers.compare_measurements(
        measures(), measures("87654321", period="2025-12-31"), policy()
    )
    assert not values and any("withheld" in g for g in gaps)
    values, _ = peers.compare_measurements(
        measures(), measures("87654321", period="2025-06-30"), policy()
    )
    assert values[0].period_gap_days == 91


def test_unknown_regulatory_basis_not_assumed_point_in_time():
    data = accounts()
    data["filings"][0]["banking_notes"] = {
        "metrics": [
            dict(
                metric="lcr",
                value="200",
                scale=1,
                unit="%",
                period="2025-03-31",
                scope="company",
                page=3,
                excerpt="Liquidity coverage ratio 200%",
                reporting_basis="unspecified",
            )
        ]
    }
    values, gaps = peers.measurements("12345678", data, policy())
    assert "lcr" not in {v.metric for v in values}
    assert any("basis" in g for g in gaps)


def test_different_regulatory_averaging_windows_are_not_comparable():
    readings = []
    for number, window in [("12345678", "12 months"), ("87654321", "3 months")]:
        data = accounts()
        data["filings"][0]["banking_notes"] = {
            "metrics": [
                dict(
                    metric="lcr",
                    value="200",
                    scale=1,
                    unit="%",
                    period="2025-03-31",
                    scope="company",
                    page=3,
                    excerpt="Liquidity coverage ratio 200%",
                    reporting_basis="average",
                    averaging_window=window,
                )
            ]
        }
        readings.append(peers.measurements(number, data, policy())[0])
    comparisons, gaps = peers.compare_measurements(*readings, policy())
    assert "lcr" not in {c.subject.metric for c in comparisons}
    assert any("lcr" in g for g in gaps)


def test_schema_rejects_fabricated_arithmetic_and_mixed_source_scope():
    comparisons, _ = peers.compare_measurements(measures(), measures("87654321"), policy())
    raw = comparisons[0].model_dump(mode="json")
    raw["difference"] = "99"
    with pytest.raises(ValidationError):
        PeerComparison.model_validate(raw)
    raw = measures()[0].model_dump(mode="json")
    raw["sources"][0]["scope"] = "group"
    with pytest.raises(ValidationError):
        PeerMeasurement.model_validate(raw)


def test_conflicting_duplicate_filings_withheld():
    data = accounts()
    data["filings"].extend(accounts(loans="99")["filings"])
    values, gaps = peers.measurements("12345678", data, policy())
    assert "loans_to_deposits" not in {v.metric for v in values}
    assert any("conflicting" in g for g in gaps)


def test_historical_peer_period_selected_as_whole_not_per_metric():
    data = accounts(period="2026-03-31")
    prior = accounts(loans="50")["filings"][0]
    del prior["figures"]["total_equity"]
    data["filings"].append(prior)
    values, _ = peers.measurements("87654321", data, policy(), date(2025, 3, 31))
    assert [(v.metric, v.value) for v in values] == [("loans_to_deposits", Decimal(50))]


@pytest.mark.parametrize("sector", ["bank", "retail", "trading"])
def test_packaged_runbooks_are_valid_and_bounded(sector):
    p, guidance, digest = peers.load_peer_runbook(sector)
    assert p.max_peers == 2 and p.max_candidates == 20 and guidance and len(digest) == 64


@pytest.mark.asyncio
async def test_discovery_identity_validation_self_exclusion_and_timeout_preservation(monkeypatch):
    monkeypatch.setattr(
        peers,
        "discover_web_peers",
        stub_discovery(["12345678", "11111111", "22222222", "33333333"]),
    )
    calls = []
    pack = {"company_number": "12345678", "profile": {"sic_codes": ["64191"]}}

    async def registry(name, args):
        calls.append((name, args))
        if name == "advanced_company_search":
            assert "location" not in args
            return {
                "items": [
                    {"company_number": n, "company_name": "Example bank"}
                    for n in ["12345678", "11111111", "22222222", "33333333"]
                ]
            }
        n = args["company_number"]
        return {
            "company_number": "99999999" if n == "11111111" else n,
            "company_name": "Example bank",
            "company_status": "active",
            "sic_codes": ["64191"],
            "accounts": {
                "last_accounts": {"made_up_to": "2025-06-30" if n == "22222222" else "2025-03-31"}
            },
        }

    async def collect(number, *args, **kwargs):
        assert number != "11111111"
        if number == "22222222":
            raise TimeoutError()
        return accounts(loans="70")

    monkeypatch.setattr(peers, "collect_accounts", collect)
    report, _ = await peers.collect_peer_comparison(pack, accounts(), registry, "bank")
    assert report.status == "partial"
    assert [p.company_number for p in report.peers] == ["33333333"]
    assert report.comparisons[0].difference == 10
    assert any("budget" in g for g in report.gaps)
    bundle, groups = EvidenceBundle(evidence=[], uncertainty=[]), {}
    peers.add_peer_evidence(bundle, groups, report)
    assert bundle.evidence[0].typed_fact.difference == 10
    assert "Financial peer comparison" in "\n".join(peers.render_peer_snapshot(groups))


@pytest.mark.asyncio
async def test_no_sector_evidence_does_not_trigger_peer_downloads():
    async def registry(*args):
        pytest.fail("No discovery should occur without subject sector evidence")

    report, _ = await peers.collect_peer_comparison(
        {"company_number": "12345678"}, {"filings": []}, registry, "bank"
    )
    assert report.status == "unavailable"


@pytest.mark.asyncio
async def test_peer_stage_respects_remaining_report_deadline():
    async def registry(*args):
        pytest.fail("Peer discovery must not start after its deadline")

    report, _ = await peers.collect_peer_comparison(
        {"company_number": "12345678", "profile": {"sic_codes": ["64191"]}},
        accounts(),
        registry,
        "bank",
        deadline=0,
    )
    assert not report.comparisons
    assert any("remaining report time" in gap for gap in report.gaps)


@pytest.mark.asyncio
async def test_explicit_peers_still_require_registry_and_sector_validation(monkeypatch):
    monkeypatch.setenv("PEER_COMPANY_NUMBERS", "12345678,87654321")

    async def registry(name, args):
        assert name == "company_profile"
        assert args["company_number"] == "87654321"
        return dict(
            company_number="87654321",
            company_name="Peer bank",
            company_status="active",
            sic_codes=["64191"],
            accounts={"last_accounts": {"made_up_to": "2025-03-31"}},
        )

    async def collect(*args, **kwargs):
        return accounts(loans="70")

    monkeypatch.setattr(peers, "collect_accounts", collect)
    report, _ = await peers.collect_peer_comparison(
        {"company_number": "12345678", "profile": {"sic_codes": ["64191"]}},
        accounts(),
        registry,
        "bank",
    )
    assert report.selection_mode == "explicit"
    assert report.candidates_considered == 1
    assert report.comparisons[0].difference == 10


@pytest.mark.parametrize("numbers", [["invalid"], ["11111111", "22222222", "33333333"]])
def test_invalid_explicit_peer_configuration_rejected(numbers):
    from agent_ui.peer_models import PeerSelection

    with pytest.raises(ValidationError):
        PeerSelection(company_numbers=numbers)


@pytest.mark.asyncio
@pytest.mark.parametrize("include_notes", [True, False])
@pytest.mark.parametrize("sector", ["bank", "trading"])
@pytest.mark.parametrize("identity_conflict", [False, True])
async def test_accounts_can_skip_note_search_without_skipping_identity_or_figures(
    monkeypatch, tmp_path, include_notes, sector, identity_conflict
):
    from agent_ui import accounts as extractor
    from agent_ui import (
        banking_notes,
        document_context,
        filing_reader,
        filing_statements,
        hybrid_accounts,
        metric_coverage,
        page_selection,
        scoped_accounts,
        table_interpretation,
    )

    monkeypatch.setenv("DOCUMENT_MEMORY_ENABLED", "0")
    calls = []
    document = {
        "sha256": "test",
        "pages": [],
        "page_count": 1,
        "discovery": {"fallback_truncated": True},
    }
    figures = {
        name: {}
        for name in [
            "profit_before_tax",
            "profit_after_tax",
            "total_assets",
            "interest_income",
            "customer_deposits",
            "revenue",
            "operating_profit",
        ]
    }

    async def registry(*args):
        return {
            "items": [
                dict(
                    category="accounts",
                    transaction_id="abc",
                    date="2025-04-01",
                    description="full",
                    description_values={"made_up_date": "2025-03-31"},
                    links={"document_metadata": "https://example.com/document"},
                )
            ]
        }

    async def download(url):
        assert url == "https://example.com/document"
        return tmp_path / "source.pdf"

    def read(path, *, peer_scan=False):
        assert path == tmp_path / "source.pdf"
        assert peer_scan is (sector == "trading" and not include_notes)
        return document

    def bind(doc, *args):
        if doc.get("refined"):
            calls.append("retry_identity")
            return {**doc, "identity": {"verified": False}}
        calls.append("identity")
        return {**doc, "identity": {"verified": True}}

    async def enrich(*args):
        calls.append("validated_mapping")

    async def select(*args, **kwargs):
        calls.append("notes")
        return document, {"selected_pages": []}

    def refine(path, doc, pages):
        assert pages == [7]
        calls.append("retry_ocr")
        return {**doc, "refined": True}

    monkeypatch.setattr(filing_reader, "download_document", download)
    monkeypatch.setattr(filing_reader, "read_statement_pages", read)
    monkeypatch.setattr(document_context, "bind_document", bind)
    monkeypatch.setattr(table_interpretation, "prepare_context", lambda path, doc: doc)
    monkeypatch.setattr(hybrid_accounts, "enrich_filing", enrich)
    monkeypatch.setattr(scoped_accounts, "extract_scoped_figures", lambda *args: (figures, []))
    monkeypatch.setattr(filing_statements, "extract_figures", lambda *args: (figures, []))
    monkeypatch.setattr(page_selection, "select_note_pages", select)
    monkeypatch.setattr(
        banking_notes, "extract_banking_notes", lambda *args: {"metrics": [], "retry_pages": []}
    )
    if identity_conflict:
        monkeypatch.setattr(metric_coverage, "retry_statement_pages", lambda *args: [7])
        monkeypatch.setattr(filing_reader, "refine_note_pages", refine)
    result = await extractor.collect_accounts(
        "12345678", "Example", registry, sector, include_notes=include_notes
    )
    assert calls[:2] == ["identity", "validated_mapping"]
    assert ("notes" in calls) is (include_notes and not identity_conflict)
    filing = result["filings"][0]
    assert filing["sha256"] == "test"
    assert filing["document_discovery"] == {
        "statement_pages": [],
        "verified_sections": [],
        "fallback_truncated": True,
    }
    if identity_conflict:
        assert calls == ["identity", "validated_mapping", "retry_ocr", "retry_identity"]
        assert not any(filing[key] for key in ("figures", "group_figures", "metric_coverage"))
        assert filing["document_identity"] == filing["refined_document_identity"]
        assert (
            "2025-03-31: higher-resolution source identity/period conflicts; financial extraction withheld."
            in result["gaps"]
        )
    else:
        assert filing["figures"] == figures


@pytest.mark.asyncio
async def test_historical_benchmark_is_explicit_and_dormant_peer_excluded(monkeypatch):
    monkeypatch.setattr(peers, "discover_web_peers", stub_discovery(["11111111", "22222222"]))
    pack = {"company_number": "12345678", "profile": {"sic_codes": ["64191"]}}
    data = accounts(period="2026-06-30")
    data["filings"].extend(accounts(period="2025-06-30")["filings"])

    async def registry(name, args):
        if name == "advanced_company_search":
            return {
                "items": [
                    {"company_number": n, "company_name": "Test bank"}
                    for n in ["11111111", "22222222"]
                ]
            }
        n = args["company_number"]
        return {
            "company_number": n,
            "company_name": "Test bank",
            "company_status": "active",
            "sic_codes": ["64191"],
            "accounts": {
                "last_accounts": {
                    "made_up_to": "2025-03-31",
                    "type": "dormant" if n == "11111111" else "full",
                }
            },
        }

    async def collect(number, *args, **kwargs):
        assert number == "22222222"
        return accounts()

    monkeypatch.setattr(peers, "collect_accounts", collect)
    report, _ = await peers.collect_peer_comparison(pack, data, registry, "bank")
    assert report.comparisons
    assert all(c.subject.period == date(2025, 6, 30) for c in report.comparisons)
    assert any("historical subject period" in g for g in report.gaps)


@pytest.mark.asyncio
async def test_peer_filing_is_selected_before_ocr_and_metadata_preserved():
    history = {
        "items": [
            dict(
                category="accounts",
                date=p,
                description_values={"made_up_date": p},
                links={"document_metadata": f"https://example.com/{p}"},
            )
            for p in ["2026-03-31", "2025-03-31"]
        ]
    }

    async def registry(*args):
        return history

    call = peers.benchmark_registry(registry, "87654321", {date(2025, 3, 31)}, 93)
    result = await call("filing_history", {"company_number": "87654321"})
    assert result["items"] == [history["items"][1]]
    assert len(history["items"]) == 2
    # Other calls pass through unchanged.
    assert await call("company_profile", {"company_number": "87654321"}) is history


@pytest.mark.asyncio
async def test_incompatible_filing_dates_are_explained_without_relaxing_window():
    async def registry(*args):
        return {
            "items": [
                {
                    "category": "accounts",
                    "date": "2026-04-01",
                    "description_values": {"made_up_date": "2025-12-31"},
                    "links": {"document_metadata": "https://example.com/document"},
                }
            ]
        }

    audit = {}
    wrapped = peers.benchmark_registry(
        registry, "87654321", {date(2025, 6, 30), date(2026, 6, 30)}, 93, audit
    )
    result = await wrapped("filing_history", {"company_number": "87654321"})
    assert result["items"] == []
    assert audit == {"available_periods": ["2025-12-31"], "selected_periods": []}


@pytest.mark.asyncio
async def test_date_rejection_does_not_consume_extraction_attempt(monkeypatch):
    monkeypatch.delenv("PEER_COMPANY_NUMBERS", raising=False)
    monkeypatch.setattr(peers, "discover_web_peers", stub_discovery(["11111111", "22222222"]))
    p, guidance, digest = peers.load_peer_runbook("bank")
    monkeypatch.setattr(
        peers,
        "load_peer_runbook",
        lambda sector: (p.model_copy(update={"max_attempts": 1}), guidance, digest),
    )

    async def registry(name, args):
        number = args["company_number"]
        period = "2025-12-31" if number == "11111111" else "2025-03-31"
        if name == "filing_history":
            return {
                "items": [
                    {
                        "category": "accounts",
                        "date": "2026-04-01",
                        "description_values": {"made_up_date": period},
                        "links": {"document_metadata": "https://example.com/document"},
                    }
                ]
            }
        return {
            "company_number": number,
            "company_name": "Example Bank",
            "company_status": "active",
            "sic_codes": ["64191"],
            "accounts": {"last_accounts": {"made_up_to": "2025-03-31"}},
        }

    downloads = []

    async def collect(number, name, wrapped, *args, **kwargs):
        history = await wrapped("filing_history", {"company_number": number})
        if not history["items"]:
            return {"filings": [], "gaps": []}
        downloads.append(number)
        return accounts(period="2025-03-31")

    monkeypatch.setattr(peers, "collect_accounts", collect)
    report, _ = await peers.collect_peer_comparison(
        {"company_number": "12345678", "profile": {"sic_codes": ["64191"]}},
        accounts(period="2025-06-30"),
        registry,
        "bank",
    )
    assert downloads == ["22222222"]
    assert report.comparisons
    assert "No filed accounts within 93 days" in report.discovery.candidates[0].reasons[-1]


def test_retail_current_ratio_uses_times_not_percentage_points():
    data = accounts()
    figures = data["filings"][0]["figures"]
    for key, value in [("revenue", "300"), ("current_assets", "60"), ("current_liabilities", "30")]:
        figures[key] = {**figures["total_assets"], "value": value}
    p, _, _ = peers.load_peer_runbook("retail")
    assert peers.sector_accounts_verified(data, "retail")
    a, _ = peers.measurements("12345678", data, p)
    b, _ = peers.measurements("87654321", data, p)
    comparisons, _ = peers.compare_measurements(a, b, p)
    current = next(c for c in comparisons if c.subject.metric == "current_ratio")
    assert current.subject.value == 2
    assert current.difference_unit == "times"


@pytest.mark.asyncio
@pytest.mark.parametrize("selection_fails", [False, True])
async def test_peer_evidence_survives_full_report_citation_validation(monkeypatch, selection_fails):
    from agent_ui import report_highlights, report_peer_evidence
    from agent_ui.peer_models import PeerIdentity, PeerReport
    from agent_ui.report_evidence import build_evidence
    from agent_ui.report_rendering import render_report

    bundle, groups = build_evidence(
        {
            "company_number": "12345678",
            "profile": {"company_name": "Subject", "company_number": "12345678"},
        },
        None,
        {},
    )
    numbers = ("87654321", "87654322", "87654323")
    comparisons = [
        comparison
        for number in numbers
        for comparison in peers.compare_measurements(measures(), measures(number), policy())[0]
    ]
    result = PeerReport(
        sector="bank",
        runbook_sha256="test",
        status="partial",
        comparisons=comparisons,
        peers=[
            PeerIdentity(
                company_number=number,
                company_name="Peer",
                sic_codes=["64191"],
                registry_url="https://example.com/registry",
            )
            for number in numbers
        ],
    )
    selected = []

    async def select(candidates, guidance):
        assert guidance == "Fixture peer guidance"
        assert all(item.claim == "peer_comparison" for item in candidates.evidence)
        selected.extend(item.evidence_id for item in candidates.evidence)
        if selection_fails:
            raise RuntimeError("Peer highlights unavailable")
        return selected[:1]

    monkeypatch.setattr(report_highlights, "select_highlights", select)
    await report_peer_evidence.build_report_peer_evidence(
        bundle,
        groups,
        result,
        "Fixture peer guidance",
        deadline=asyncio.get_running_loop().time() + 30,
    )
    assert len(groups["peer_comparisons"]) > 4
    assert selected == groups["peer_comparisons"][:4]
    assert groups.get("peer_highlights", []) == ([] if selection_fails else selected[:1])
    rendered = render_report(bundle, groups, [])
    assert "Financial peer comparison" in rendered
    assert rendered.index("## Financial peer comparison") < rendered.index(
        "## Business Model Summary"
    )
    assert "| Peer \u00b7" in rendered
    assert "subject minus peer" in rendered
    assert ("Peer highlight selection failed" in rendered) is selection_fails
    for eid in groups["peer_comparisons"]:
        assert f"- {eid} -> https://example.com/accounts.pdf" in rendered


def test_average_windows_and_self_comparisons_rejected():
    a = measures()[0]
    with pytest.raises(ValidationError, match="itself"):
        PeerComparison(
            subject=a, peer=a, difference=0, difference_unit="percentage_points", period_gap_days=0
        )
    # Different scopes never match, even if numbers happen to coincide.
    raw = deepcopy(measures("87654321")[0].model_dump())
    raw["scope"] = "group"
    for s in raw["sources"]:
        s["scope"] = "group"
    values, _ = peers.compare_measurements([a], [PeerMeasurement.model_validate(raw)], policy())
    assert not values


def stub_discovery(numbers):
    from agent_ui.peer_discovery_models import CandidateDecision, DiscoveryAudit

    async def discover(*args, **kwargs):
        return DiscoveryAudit(
            status="partial",
            candidates=[
                CandidateDecision(
                    name="Example bank",
                    company_number=n,
                    status="shortlisted",
                    reasons=["Source-backed profile checked by discovery boundary"],
                )
                for n in numbers
            ],
        )

    return discover


@pytest.mark.asyncio
async def test_partial_discovery_returns_before_outer_timeout_and_reaches_financials(monkeypatch):
    import asyncio

    policy, guidance, digest = peers.load_peer_runbook("bank")
    monkeypatch.setattr(
        peers,
        "load_peer_runbook",
        lambda _: (policy.model_copy(update={"budget_seconds": 1}), guidance, digest),
    )
    monkeypatch.delenv("PEER_COMPANY_NUMBERS", raising=False)

    async def discovery(*args, deadline, **kwargs):
        try:
            async with asyncio.timeout_at(deadline):
                await asyncio.sleep(10)
        except TimeoutError:
            return await stub_discovery(["11111111"])()

    async def registry(name, args):
        return {
            "company_number": args["company_number"],
            "company_name": "Example bank",
            "company_status": "active",
            "sic_codes": ["64191"],
            "accounts": {"last_accounts": {"made_up_to": "2025-03-31"}},
        }

    async def collect(*args, **kwargs):
        return accounts(loans="70")

    monkeypatch.setattr(peers, "discover_web_peers", discovery)
    monkeypatch.setattr(peers, "collect_accounts", collect)
    report, _ = await peers.collect_peer_comparison(
        {"company_number": "12345678", "profile": {"sic_codes": ["64191"]}},
        accounts(),
        registry,
        "bank",
        deadline=asyncio.get_running_loop().time() + 3,
    )
    assert report.discovery.candidates[0].status == "included"
    assert {c.peer.metric for c in report.comparisons} == {"loans_to_deposits", "equity_to_assets"}


@pytest.mark.parametrize("printed", ["(1,250)", "-1,250"])
def test_signed_current_ratio_preserves_source_and_revalidates_formula(printed):
    data = accounts()
    f = data["filings"][0]["figures"]
    f["current_assets"] = {**f["total_assets"], "value": "2500"}
    f["current_liabilities"] = {
        **f["total_assets"],
        "value": "-1250",
        "excerpt": f"{printed} | (900)",
        "source_text": printed,
        "source_label": "Current liabilities",
    }
    policy = peers.load_peer_runbook("trading")[0]
    result = peers.measurements("12345678", data, policy)[0]
    ratio = next(r for r in result if r.metric == "current_ratio")
    assert ratio.value == 2 and ratio.sources[1].value == -1250
    assert "abs(current_liabilities)" in ratio.formula
    for changes in (
        {"source_text": "(900)"},
        {"source_label": "Non-current liabilities"},
        {"source_text": None},
        {"excerpt": "1,250 | (900)"},
    ):
        raw = ratio.model_dump()
        raw["sources"][1].update(changes)
        with pytest.raises(ValidationError):
            PeerMeasurement.model_validate(raw)


def test_group_qualification_and_size_cannot_borrow_company_figures():
    data = accounts()
    f = data["filings"][0]
    f["group_figures"] = {k: {**v, "scope": "group"} for k, v in f["figures"].items()}
    f["group_figures"]["revenue"] = f["group_figures"]["total_assets"].copy()
    peer = deepcopy(data)
    policy = peers.load_peer_runbook("retail")[0]
    left, _ = peers.eligible_measurements("12345678", data, policy)
    right, _ = peers.eligible_measurements("87654321", peer, policy)
    comparisons, _ = peers.compare_measurements(left, right, policy)
    comparison = next(c for c in comparisons if c.subject.scope == "group")
    assert comparison.subject.scope == comparison.peer.scope == "group"
    assert peers.size_compatibility(data, peer, comparison, 10) is None
    peer["filings"][0]["group_figures"]["total_assets"]["value"] = "2001"
    assert "Group asset sizes" in peers.size_compatibility(data, peer, comparison, 10)
    del peer["filings"][0]["group_figures"]["revenue"]
    peer["filings"][0]["figures"]["revenue"] = f["figures"]["total_assets"]
    without_revenue, gaps = peers.eligible_measurements("87654321", peer, policy)
    assert any(
        c.peer.scope == "group"
        for c in peers.compare_measurements(left, without_revenue, policy)[0]
    )
    assert any("group revenue not validated" in gap for gap in gaps)
    del peer["filings"][0]["group_figures"]["total_assets"]
    assert "could not be validated" in peers.size_compatibility(data, peer, comparison, 10)


@pytest.mark.asyncio
async def test_filing_screen_rejection_preserves_only_financial_attempt(monkeypatch):
    from agent_ui import filing_peers, nonbank_peers
    from agent_ui.peer_discovery_models import CandidateDecision, DiscoveryAudit

    monkeypatch.delenv("PEER_COMPANY_NUMBERS", raising=False)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    policy, guidance, digest = peers.load_peer_runbook("retail")
    monkeypatch.setattr(
        peers,
        "load_peer_runbook",
        lambda sector: (policy.model_copy(update={"max_attempts": 1}), guidance, digest),
    )
    numbers = ["11111111", "22222222"]
    events = []

    async def discover(*args):
        return DiscoveryAudit(
            candidates=[
                CandidateDecision(
                    name=n, company_number=n, status="lead", reasons=["Registry lead"]
                )
                for n in numbers
            ]
        )

    async def registry(name, args):
        n = args["company_number"]
        if name == "filing_history":
            events.append(("history", n))
            return {
                "items": [
                    {
                        "category": "accounts",
                        "date": "2025-09-01",
                        "description_values": {"made_up_date": "2025-03-31"},
                        "links": {"document_metadata": "source"},
                    }
                ]
            }
        return {
            "company_number": n,
            "company_name": n,
            "company_status": "active",
            "sic_codes": ["47190"],
            "accounts": {"last_accounts": {"made_up_to": "2025-03-31"}},
        }

    async def screen(identity, item):
        events.append(("screen", identity.company_number))
        return {}

    async def validate(subject, number, preview, candidate, **kwargs):
        return (
            ([], "Evidence insufficient")
            if candidate == numbers[0]
            else (["uk"], "Business overlap verified")
        )

    data = accounts()
    figures = data["filings"][0]["figures"]
    figures["revenue"] = figures["total_assets"].copy()

    async def collect(number, name, registry, *args, **kwargs):
        await registry("filing_history", {"company_number": number})
        events.append(("extract", number))
        return data

    monkeypatch.setattr(nonbank_peers, "discover_filing_peers", discover)
    monkeypatch.setattr(filing_peers, "screen_filing", screen)
    monkeypatch.setattr(nonbank_peers, "validate_business_overlap", validate)
    monkeypatch.setattr(peers, "collect_accounts", collect)
    report, _ = await peers.collect_peer_comparison(
        {"company_number": "12345678", "profile": {"sic_codes": ["47190"]}},
        data,
        registry,
        "retail",
    )
    assert report.comparisons
    assert events == [
        ("history", numbers[0]),
        ("screen", numbers[0]),
        ("history", numbers[1]),
        ("screen", numbers[1]),
        ("extract", numbers[1]),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("report_seconds,expected_peers", [(4, 2), (0.1, 0)])
async def test_candidates_share_remaining_report_time_after_discovery_budget(
    monkeypatch, report_seconds, expected_peers
):
    import asyncio

    policy, guidance, digest = peers.load_peer_runbook("bank")
    monkeypatch.setattr(
        peers,
        "load_peer_runbook",
        lambda _: (policy.model_copy(update={"budget_seconds": 1}), guidance, digest),
    )
    monkeypatch.setenv("PEER_COMPANY_NUMBERS", "11111111,22222222")
    started = []

    async def registry(name, args):
        return {
            "company_number": args["company_number"],
            "company_name": "Example bank",
            "company_status": "active",
            "sic_codes": ["64191"],
            "accounts": {"last_accounts": {"made_up_to": "2025-03-31"}},
        }

    async def collect(number, *args, **kwargs):
        started.append(number)
        await asyncio.sleep(1.1)
        return accounts(loans="70")

    monkeypatch.setattr(peers, "collect_accounts", collect)
    deadline = asyncio.get_running_loop().time() + report_seconds
    report, _ = await peers.collect_peer_comparison(
        {"company_number": "12345678", "profile": {"sic_codes": ["64191"]}},
        accounts(),
        registry,
        "bank",
        deadline=deadline,
    )
    assert len(report.peers) == expected_peers
    assert started == ["11111111", "22222222"]


@pytest.mark.asyncio
async def test_reporting_dates_rank_peers_without_rewarding_extra_facets(monkeypatch):
    numbers = ["33333333", "22222222", "11111111"]

    async def discover(*args, **kwargs):
        audit = await stub_discovery(numbers)()
        audit.candidates[2].shared_facets = [
            "current_accounts",
            "savings",
            "mortgages",
            "individuals",
            "uk",
        ]
        return audit

    monkeypatch.delenv("PEER_COMPANY_NUMBERS", raising=False)
    monkeypatch.setattr(peers, "discover_web_peers", discover)
    started = []

    async def registry(name, args):
        number = args["company_number"]
        return {
            "company_number": number,
            "company_name": "Example bank",
            "company_status": "active",
            "sic_codes": ["64191"],
            "accounts": {
                "last_accounts": {
                    "made_up_to": "2024-03-31" if number == "22222222" else "2025-03-31"
                }
            },
        }

    async def collect(number, *args, **kwargs):
        started.append(number)
        return {"filings": [], "gaps": []}

    monkeypatch.setattr(peers, "collect_accounts", collect)
    subject = accounts()
    subject["filings"].extend(accounts(period="2024-03-31")["filings"])
    report, _ = await peers.collect_peer_comparison(
        {"company_number": "12345678", "profile": {"sic_codes": ["64191"]}},
        subject,
        registry,
        "bank",
    )
    assert started == ["33333333", "11111111", "22222222"]
    assert "Financial collection position 1" in " ".join(report.discovery.candidates[0].reasons)
    assert "365 days" in " ".join(report.discovery.candidates[1].reasons)
    assert not report.comparisons


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["timeout", "error"])
async def test_failed_candidate_leaves_time_for_next_validated_peer(monkeypatch, failure):
    import asyncio

    monkeypatch.setenv("PEER_COMPANY_NUMBERS", "11111111,22222222")
    started, cancelled = [], []

    async def registry(name, args):
        return {
            "company_number": args["company_number"],
            "company_name": "Example bank",
            "company_status": "active",
            "sic_codes": ["64191"],
            "accounts": {"last_accounts": {"made_up_to": "2025-03-31"}},
        }

    async def collect(number, *args, **kwargs):
        started.append(number)
        if number == "11111111":
            if failure == "error":
                raise RuntimeError("Candidate download failed")
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                cancelled.append(number)
                raise
        return accounts(loans="70")

    monkeypatch.setattr(peers, "collect_accounts", collect)
    report, _ = await peers.collect_peer_comparison(
        {"company_number": "12345678", "profile": {"sic_codes": ["64191"]}},
        accounts(),
        registry,
        "bank",
        deadline=asyncio.get_running_loop().time() + 1,
    )
    assert started == ["11111111", "22222222"]
    assert cancelled == (["11111111"] if failure == "timeout" else [])
    assert [p.company_number for p in report.peers] == ["22222222"]
    assert {c.peer.metric for c in report.comparisons} == {"loans_to_deposits", "equity_to_assets"}
    assert any(gap.startswith("11111111: Candidate") for gap in report.gaps)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["size", "scope", "period"])
async def test_planner_shortlist_cannot_bypass_financial_gates(monkeypatch, failure):
    monkeypatch.delenv("PEER_COMPANY_NUMBERS", raising=False)
    candidate = accounts(loans="70")
    if failure == "size":
        candidate["filings"][0]["figures"]["total_assets"]["value"] = "20000"
    elif failure == "scope":
        for fact in candidate["filings"][0]["figures"].values():
            fact["scope"] = "group"
    else:
        candidate = accounts(period="2020-03-31")

    async def registry(name, args):
        return {
            "company_number": args["company_number"],
            "company_name": "Example bank",
            "company_status": "active",
            "sic_codes": ["64191"],
            "accounts": {"last_accounts": {"made_up_to": "2025-03-31"}},
        }

    async def collect(*args, **kwargs):
        return candidate

    monkeypatch.setattr(peers, "collect_accounts", collect)
    report, _ = await peers.collect_peer_comparison(
        {"company_number": "12345678", "profile": {"sic_codes": ["64191"]}},
        accounts(),
        registry,
        "bank",
        discovery_override=await stub_discovery(["11111111"])(),
    )
    assert not report.comparisons
    assert report.discovery.candidates[0].status == "excluded"


def test_planner_merge_preserves_accepted_comparison_on_conflicting_retry():
    from agent_ui.gap_actions import merge_peers
    from agent_ui.peer_models import PeerIdentity, PeerReport

    identity = PeerIdentity(
        company_number="87654321",
        company_name="Example Bank",
        sic_codes=["64191"],
        registry_url="https://find-and-update.company-information.service.gov.uk/company/87654321",
    )
    original, _ = peers.compare_measurements(measures(), measures("87654321"), policy())
    changed, _ = peers.compare_measurements(measures(), measures("87654321", loans="70"), policy())
    old = PeerReport(sector="bank", runbook_sha256="old", peers=[identity], comparisons=original)
    new = PeerReport(sector="bank", runbook_sha256="new", peers=[identity], comparisons=changed)
    merged = merge_peers(old, new)
    assert merged.comparisons == original
    assert merged.peers == [identity]
    assert old.runbook_sha256 == "old"


@pytest.mark.parametrize("change", ["none", "missing_input", "wrong_scope", "wrong_period"])
def test_current_ratio_comparison_does_not_require_revenue(change):
    def retail(number, assets, liabilities):
        data = accounts(period="2026-03-28")
        f = data["filings"][0]
        f["figures"] = {
            k: {**f["figures"]["total_assets"], "value": v}
            for k, v in {
                "current_assets": assets,
                "current_liabilities": liabilities,
                "total_assets": "11000",
            }.items()
        }
        return data

    subject = retail("01357507", "1040", "681")
    peer = retail("00214436", "1966.5", "4812.0")
    figures = peer["filings"][0]["figures"]
    if change == "missing_input":
        del figures["current_liabilities"]
    if change == "wrong_scope":
        figures["current_liabilities"]["scope"] = "group"
    if change == "wrong_period":
        figures["current_liabilities"]["period"] = "2025-03-29"
    p = peers.load_peer_runbook("retail")[0]
    left, _ = peers.eligible_measurements("01357507", subject, p)
    right, gaps = peers.eligible_measurements("00214436", peer, p)
    comparisons, _ = peers.compare_measurements(left, right, p)
    ratios = [c for c in comparisons if c.peer.metric == "current_ratio"]
    assert bool(ratios) == (change == "none")
    if ratios:
        c = ratios[0]
        assert c.subject.scope == c.peer.scope == "company"
        assert round(c.subject.value, 2) == Decimal("1.53")
        assert round(c.peer.value, 2) == Decimal("0.41")
        assert peers.size_compatibility(subject, peer, c, p.max_asset_multiple) is None
        text = "\n".join(
            peers.render_peer_snapshot(
                {
                    "peer_report": {
                        "comparisons": [c.model_dump(mode="json")],
                        "peers": [{"company_number": "00214436", "company_name": "M&S"}],
                        "standalone_measurements": [
                            {
                                **c.peer.model_dump(mode="json"),
                                "company_name": "M&S",
                                "withholding_reason": "Outdated planner gap",
                            }
                        ],
                        "gaps": gaps,
                    },
                    "peer_comparisons": ["ev_peer"],
                }
            )
        )
        assert "turnover-based size matching unavailable" in text
        assert "current ratio (company" in text
        assert "Outdated planner gap" not in text and "Comparison withheld" not in text


def test_bm_parent_disclosure_does_not_create_borrower_group_figures():
    import gzip
    import json
    from pathlib import Path

    from agent_ui.filing_statements import extract_figures
    from agent_ui.scoped_accounts import extract_scoped_figures

    with gzip.open(
        Path(__file__).parent / "fixtures/bm_company_parent_scope.json.gz", "rt", encoding="utf-8"
    ) as stream:
        document = json.load(stream)
    text = " ".join(b["text"] for p in document["pages"] for b in p["boxes"])
    assert "Company financial statements" in text
    assert "ultimate parent company and controlling party is B&M European Value Retail plc" in text
    group, _ = extract_scoped_figures(document, "2026-03-28", "B & M Retail Limited", "group")
    assert not group
    company, _ = extract_figures(document, "2026-03-28", "B & M Retail Limited")
    filing = {
        "period": "2026-03-28",
        "url": "https://example.org/borrower.pdf",
        "figures": company,
        "group_figures": group,
    }
    data = {"filings": [filing]}
    p = peers.load_peer_runbook("retail")[0]
    before, _ = peers.measurements("01357507", data, p)
    ratio = next(m for m in before if m.metric == "current_ratio")
    assert ratio.scope == "company" and round(ratio.value, 2) == Decimal("1.53")

    # A separately obtained parent consolidation must remain outside borrower facts.
    def parent_fact(metric, value):
        return dict(
            value=value,
            currency="GBP",
            scale=1000000,
            scope="group",
            period="2026-03-28",
            page=111,
            source_label=metric.replace("_", " "),
            source_text=value,
            excerpt=f"{metric.replace('_', ' ')} | {value}",
        )

    parent = {
        "period": "2026-03-28",
        "parent_group_disclosure": True,
        "url": "https://example.org/parent.pdf",
        "figures": {},
        "group_figures": {
            k: parent_fact(k, v)
            for k, v in {
                "current_assets": "1286",
                "current_liabilities": "903",
                "total_assets": "3973",
            }.items()
        },
    }
    data["filings"].append(parent)
    data["supplemental_filings"] = [parent]
    after, _ = peers.measurements("01357507", data, p)
    assert after == before and all(m.scope == "company" for m in after)
    from agent_ui.peer_models import PeerIdentity

    identity = PeerIdentity(
        company_number="01357507",
        company_name="B & M Retail Limited",
        sic_codes=[],
        registry_url="https://example.org/profile",
    )
    snapshot = peers.financial_snapshot(identity, data)
    assert all(s.scope == "company" for s in snapshot.sources)
    assert not peers.sector_accounts_verified(data, "retail", scope="group")
