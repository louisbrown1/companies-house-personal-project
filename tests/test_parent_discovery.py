"""Automatic discovery must establish parent identity without merging borrower evidence."""

import gzip
import json
from copy import deepcopy
from pathlib import Path

import pytest

from agent_ui import parent_discovery as discovery
from agent_ui import parent_group_benchmark as benchmark
from agent_ui.peer_models import PeerReport


@pytest.fixture
def case(monkeypatch):
    with gzip.open(
        Path(__file__).parent / "fixtures/ms_parent_relationship.json.gz", "rt", encoding="utf-8"
    ) as stream:
        source = json.load(stream)
    monkeypatch.setattr(discovery, "cached_pages", lambda _: {133: source["page"]})
    filing = {
        "period": "2026-03-28",
        "sha256": source["sha256"],
        "url": "https://example.org/borrower.pdf",
        "document_identity": {
            "verified": True,
            "company_number": "00214436",
            "period": "2026-03-28",
        },
    }
    relation = discovery.disclosed_parent(filing, "00214436", "MARKS AND SPENCER P.L.C.")
    profile = {
        "company_number": "04256886",
        "company_name": "MARKS AND SPENCER GROUP P.L.C.",
        "company_status": "active",
    }

    # Small synthetic statement for boundary validation; real relationship text above.
    def fact(value, label):
        return {
            "value": value,
            "scale": 1000000,
            "currency": "GBP",
            "scope": "group",
            "period": "2026-03-28",
            "page": 10,
            "source_text": value,
            "source_label": label,
            "excerpt": label + " | " + value,
        }

    parent_filing = {
        "period": "2026-03-28",
        "sha256": "a" * 64,
        "url": "https://find-and-update.company-information.service.gov.uk/company/04256886/filing-history/test/document?format=pdf&download=0",
        "document_identity": {"verified": True, **profile, "period": "2026-03-28"},
        "figures": {},
        "group_figures": {
            "current_assets": fact("100", "Current assets"),
            "current_liabilities": fact("50", "Current liabilities"),
            "total_assets": fact("300", "Total assets"),
        },
    }
    return relation, profile, {"filings": [parent_filing]}, filing


def test_real_ms_disclosure_identifies_parent_without_promoting_scope(case):
    relation, _, _, filing = case
    assert relation.parent_name == "Marks and Spencer Group plc"
    assert relation.kind == "immediate" and relation.page == 133
    assert "paid a dividend" in relation.excerpt
    assert "group_figures" not in filing


@pytest.mark.parametrize(
    "text",
    [
        "Previously its parent company, Example Group plc was dissolved.",
        "An associate paid a dividend to its parent company, Example Group plc.",
        "The company was an associate of the ultimate parent company, Example Group plc.",
        "The company's parent company is Example Group plc. The company's parent company is Different Group plc.",
    ],
)
def test_ambiguous_or_historical_relationships_are_not_selected(case, monkeypatch, text):
    *_, filing = case
    monkeypatch.setattr(discovery, "cached_pages", lambda _: {1: {"boxes": [{"text": text}]}})
    try:
        assert discovery.disclosed_parent(filing, "00214436", "MARKS AND SPENCER P.L.C.") is None
    except ValueError as exc:
        assert "Conflicting" in str(exc)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, "fuzzy", "ambiguous", "profile", "self"])
async def test_registry_resolution_requires_unique_exact_active_identity(case, failure):
    relation, profile, *_ = case

    async def registry(name, arguments):
        if name == "search_companies":
            item = {"company_number": profile["company_number"], "title": profile["company_name"]}
            if failure == "fuzzy":
                item["title"] = "MARKS AND SPENCER HOLDINGS PLC"
            if failure == "self":
                item["company_number"] = relation.borrower_number
            items = [item]
            if failure == "ambiguous":
                items.append({**item, "company_number": "12345678"})
            return {"items": items}
        return {**profile, "company_status": "dissolved"} if failure == "profile" else profile

    if failure:
        with pytest.raises(ValueError):
            await discovery.resolve_parent(relation, registry)
    else:
        assert await discovery.resolve_parent(relation, registry) == profile


@pytest.mark.parametrize(
    "failure",
    [
        None,
        "company_scope",
        "wrong_identity",
        "wrong_date",
        "wrong_url",
        "conflict",
        "negative_assets",
        "missing",
    ],
)
def test_parent_facts_require_validated_group_period_and_identity(case, failure):
    relation, profile, data, _ = case
    filing = data["filings"][0]
    if failure == "company_scope":
        filing["group_figures"]["current_assets"]["scope"] = "company"
    elif failure == "wrong_identity":
        filing["document_identity"]["company_number"] = relation.borrower_number
    elif failure == "wrong_date":
        filing["period"] = "2025-03-28"
    elif failure == "wrong_url":
        filing["url"] = filing["url"].replace("04256886", "00214436")
    elif failure == "conflict":
        filing["extraction_conflicts"] = [["group", "2026-03-28", "current_assets"]]
    elif failure == "negative_assets":
        filing["group_figures"]["total_assets"]["value"] = "-300"
    elif failure == "missing":
        filing["group_figures"] = {}
    if failure:
        with pytest.raises(ValueError):
            discovery.benchmark_from_accounts(relation, profile, data)
    else:
        before = deepcopy(data)
        result = discovery.benchmark_from_accounts(relation, profile, data)
        assert result.current_ratio == 2
        assert (
            result.source.company_number == "04256886"
            and result.relationship.borrower_number == "00214436"
        )
        assert data == before
        text = "\n".join(
            benchmark.render_parent_benchmark(
                {
                    "parent_group_benchmark": {
                        "benchmark": result.model_dump(mode="json"),
                        "comparisons": [],
                    }
                }
            )
        )
        assert "company 04256886" in text and "#page=10" in text
        assert "immediate parent" in text


@pytest.mark.asyncio
@pytest.mark.parametrize("unverified_newer", [False, True])
async def test_automatic_route_without_mapping_preserves_borrower(
    case, monkeypatch, tmp_path, unverified_newer
):
    relation, profile, data, filing = case
    monkeypatch.setenv("PARENT_GROUP_SOURCES_FILE", str(tmp_path / "absent.json"))
    before = deepcopy(filing)

    async def registry(name, arguments):
        if name == "search_companies":
            return {
                "items": [
                    {"company_number": profile["company_number"], "title": profile["company_name"]}
                ]
            }
        return profile

    async def collect(number, name, registry, sector, **kwargs):
        assert number == profile["company_number"] != relation.borrower_number
        assert kwargs["include_notes"] is False
        assert kwargs.get("period_limit", 2) in {2, 3, 4, 5}
        return data

    monkeypatch.setattr(discovery, "collect_accounts", collect)
    filings = [filing]
    if unverified_newer:
        filings.insert(0, {"period": "2027-03-31", "document_identity": {"verified": False}})
    result = await benchmark.collect_parent_benchmark(
        "00214436",
        "MARKS AND SPENCER P.L.C.",
        {"filings": filings},
        PeerReport(sector="retail", runbook_sha256="test"),
        registry_tool=registry,
        deadline=discovery.asyncio.get_running_loop().time() + 30,
    )
    assert result["discovery"]["mode"] == "automatic_companies_house"
    assert result["benchmark"]["current_ratio"] == "2"
    assert filing == before


@pytest.mark.asyncio
async def test_verified_parent_identity_survives_unreadable_accounts(case, monkeypatch):
    relation, profile, data, filing = case
    before = deepcopy(filing)

    async def resolve(*args):
        return profile

    async def collect(*args, **kwargs):
        return {
            "filings": [{"period": "2026-03-28", "document_identity": {"verified": False}}],
            "gaps": ["Statement identity could not be read"],
        }

    monkeypatch.setattr(discovery, "resolve_parent", resolve)
    monkeypatch.setattr(discovery, "collect_accounts", collect)
    result = await discovery.discover_parent_benchmark(
        "00214436",
        "MARKS AND SPENCER P.L.C.",
        {"filings": [filing]},
        PeerReport(sector="retail", runbook_sha256="test"),
        None,
        deadline=discovery.asyncio.get_running_loop().time() + 30,
    )
    assert result["discovery"]["status"] == "identity_verified"
    assert result["discovery"]["parent_company_number"] == "04256886"
    assert result["discovery"]["source_gaps"] == ["Statement identity could not be read"]
    assert "benchmark" not in result and "ratio withheld" in result["gap"]
    assert filing == before
    text = "\n".join(benchmark.render_parent_benchmark({"parent_group_benchmark": result}))
    assert "04256886" in text and "Marks and Spencer Group plc" in text
    assert "financial figures remain unvalidated" in text
