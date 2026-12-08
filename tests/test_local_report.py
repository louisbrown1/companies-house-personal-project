import asyncio
import json
from types import SimpleNamespace

import pytest
from fixture_credit import REGISTRY_ARGS as ARGS
from fixture_credit import registry_pack as pack

from agent_ui import local_report as local
from agent_ui import (
    report_accounts,
    report_finalisation,
    report_financial_evidence,
    report_highlights,
    report_research,
    report_reviews,
)
from agent_ui.report_evidence import build_evidence
from agent_ui.report_rendering import render_report
from agent_ui.validation import ReportValidationError, validate_selection


def test_registry_count_uses_total_not_page_length_and_canonical_source():
    bundle, groups = build_evidence(pack(), {"hits": 123, "items": [{}]}, ARGS)
    report = render_report(bundle, groups, ["ev_001"])
    assert '"count": 123' in report
    assert "&#" not in report
    assert "/advanced-search/companies?" in report
    assert "/company/01357507/advanced-search" not in report
    assert "Competition level: unknown" in report
    citations = [line for line in report.splitlines() if " -> " in line]
    assert len(citations) == len(bundle.evidence) == len(set(citations))


@pytest.mark.parametrize("response", [None, {"items": [{}]}, {"hits": True}, {"hits": -1}])
def test_missing_count_is_not_invented_or_inferred_from_items(response):
    bundle, groups = build_evidence(pack(), response, ARGS)
    assert groups["competition"] == []
    assert "count unavailable" in render_report(bundle, groups, [])


def test_zero_count_is_preserved():
    bundle, groups = build_evidence(pack(), {"hits": 0}, ARGS)
    assert '"count": 0' in render_report(bundle, groups, [])


def test_report_capture_keeps_filing_page_and_pdf_hash():
    from fixture_accounts import extract, source

    from agent_ui.credit_memo import report_facts
    from agent_ui.financial_health import add_financial_evidence

    company = pack()
    number = company["company_number"]
    filing = extract("bm", source("bm"))
    url = f"https://find-and-update.company-information.service.gov.uk/company/{number}/filing-history/fixture/document"
    digest = "a" * 64
    filing.update(
        url=url,
        sha256=digest,
        filed="2026-08-07",
        description="full accounts",
        document_identity={"verified": True},
        issuer_website_candidates=[
            {"url": "https://example.com/issuer", "page": 1, "document_sha256": digest}
        ],
    )
    bundle, groups = build_evidence(company, None, ARGS)
    accounts = {"filings": [filing], "gaps": []}
    add_financial_evidence(bundle, groups, accounts)
    captured = [{"id": "previous"}]
    token = report_facts.set(captured)
    try:
        report_finalisation.capture_review_facts(bundle, accounts, number)
        assert report_facts.get() is captured
    finally:
        report_facts.reset(token)

    assert all(row["source_pdf_sha256"] == digest for row in captured)
    revenue = next(row for row in captured if row["metric"] == "revenue")
    assert revenue["url"] == url + "#page=56"
    assert captured[-1]["metric"] == "issuer_website_candidate"
    assert captured[-1]["url"] == url + "#page=1"


@pytest.mark.parametrize(
    "selection",
    [
        {"selected_ids": ["ev_999"]},
        {"selected_ids": ["ev_001"], "claim": "fabricated"},
        {"selected_ids": "ev_001"},
    ],
)
def test_model_cannot_supply_claims_or_unknown_citations(selection):
    with pytest.raises(ReportValidationError):
        validate_selection(json.dumps(selection), ["ev_001"])


def test_duplicate_highlights_are_collapsed_without_inventing_ids():
    assert validate_selection('{"selected_ids":["ev_001","ev_001"]}', ["ev_001"]) == ["ev_001"]
    bundle, groups = build_evidence(pack(), None, ARGS)
    report = render_report(bundle, groups, ["ev_001", "ev_001"])
    assert report.count("- ev_001 ->") == 1


@pytest.mark.asyncio
async def test_live_search_arguments_and_explicit_failure_gap(monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    calls = []

    async def search(name, args):
        calls.append((name, args))
        raise RuntimeError("Unavailable")

    async def select(bundle, prompt):
        return ["ev_001"]

    async def web(*, args, tool_context):
        assert tool_context is None
        calls.append(("web_search", args))
        return {"status": "not_configured", "results": [], "searches": []}

    monkeypatch.setattr(report_research, "company_web_search_tool", SimpleNamespace(run_async=web))
    monkeypatch.setattr(report_highlights, "select_highlights", select)
    company = pack()
    report = await local.generate_local_report(company, "test", search)
    assert calls[0][0] == "advanced_company_search"
    assert calls[0][1]["size"] == 1
    assert calls[0][1]["sic_codes"] == ["47190"]
    assert calls[1] == (
        "web_search",
        {
            "company_name": company["profile"]["company_name"],
            "company_number": company["company_number"],
        },
    )
    assert "count unavailable" in report
    assert "not a lending recommendation" in report


@pytest.mark.asyncio
async def test_review_research_merges_profiles_before_ratings_and_sentiment(monkeypatch):
    name, number = "Example Limited", "12345678"
    web = {"results": [{"url": "https://example.com/reviews"}]}
    reviews = {"providers": []}
    steps = []

    async def search(*, args, tool_context):
        assert args == {"company_name": name, "company_number": number}
        assert tool_context is None
        steps.append("search")
        return reviews

    def merge(search, candidates, company_name):
        assert search is reviews and candidates is web and company_name == name
        steps.append("merge")

    async def ratings(search, company_name):
        assert search is reviews and company_name == name
        steps.append("ratings")

    async def sentiment(search):
        assert search is reviews
        steps.append("sentiment")

    monkeypatch.setattr(
        report_reviews, "company_review_search_tool", SimpleNamespace(run_async=search)
    )
    monkeypatch.setattr(report_reviews, "merge_discovered_profiles", merge)
    monkeypatch.setattr(report_reviews, "enrich_review_ratings", ratings)
    monkeypatch.setattr(report_reviews, "analyse_review_snippets", sentiment)

    assert await report_reviews.research_company_reviews(name, number, web) is reviews
    assert steps == ["search", "merge", "ratings", "sentiment"]


@pytest.mark.asyncio
async def test_highlight_request_uses_litert_compatible_schema(monkeypatch):
    class Model:
        async def generate_content_async(self, request, stream):
            schema = request.config.response_schema.model_json_schema()
            assert schema["type"] == "object"
            assert schema["properties"]["selected_ids"]["maxItems"] == 5
            assert "ev_001" in schema["properties"]["selected_ids"]["items"]["enum"]
            yield SimpleNamespace(
                error_code=None,
                content=SimpleNamespace(
                    parts=[SimpleNamespace(text='{"selected_ids":["ev_001"]}')]
                ),
            )

    monkeypatch.setattr(report_highlights, "agent_model", lambda: Model())
    bundle, _ = build_evidence(pack(), None, ARGS)
    assert await report_highlights.select_highlights(bundle, "test") == ["ev_001"]


@pytest.mark.asyncio
@pytest.mark.parametrize("initial_peer_failure", [False, True])
async def test_workflow_runs_gap_followup_before_building_financial_evidence(
    monkeypatch, initial_peer_failure
):
    from agent_ui import (
        evidence_gap_planner,
        parent_group_benchmark,
        peer_comparison,
        report_harness,
    )
    from agent_ui.peer_models import PeerReport

    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.setenv("EVIDENCE_GAP_PLANNER_ENABLED", "1")
    seen = []
    report_deadline = asyncio.get_running_loop().time() + 600
    audit = evidence_gap_planner.PlannerAudit(stop_reason="actions_exhausted")

    async def registry(*args):
        raise RuntimeError("Unavailable optional source")

    async def select(*args):
        return ["ev_001"]

    async def peers(pack, accounts, registry, sector, *, deadline):
        assert deadline < report_deadline - 30
        seen.append("peers")
        if initial_peer_failure:
            raise RuntimeError("Initial peer research unavailable")
        return PeerReport(sector=sector, runbook_sha256="fixture"), "Fixture guidance"

    async def planner(pack, accounts, peers, registry, sector, *, deadline):
        assert deadline == report_deadline - 30
        assert peers.gaps == (
            ["Initial peer comparison unavailable."] if initial_peer_failure else []
        )
        accounts["planner_checked"] = True
        seen.append("planner")
        return accounts, peers, audit

    def record(planner_audit):
        assert planner_audit is audit
        seen.append("record")

    async def benchmark(company_number, company_name, accounts, peers, *, deadline, registry_tool):
        assert deadline == report_deadline - 30 and registry_tool is registry
        assert accounts["planner_checked"]
        seen.append("benchmark")

    original = report_financial_evidence.add_financial_evidence

    def add(bundle, groups, accounts):
        assert accounts["planner_checked"]
        assert groups["gap_planner"]["stop_reason"] == "actions_exhausted"
        seen.append("evidence")
        return original(bundle, groups, accounts)

    monkeypatch.setattr(report_highlights, "select_highlights", select)
    monkeypatch.setattr(peer_comparison, "collect_peer_comparison", peers)
    monkeypatch.setattr(evidence_gap_planner, "run_gap_planner", planner)
    monkeypatch.setattr(report_harness, "record_planner", record)
    monkeypatch.setattr(parent_group_benchmark, "collect_parent_benchmark", benchmark)
    monkeypatch.setattr(report_financial_evidence, "add_financial_evidence", add)
    report = await local.generate_local_report(pack(), "test", registry, deadline=report_deadline)
    assert seen == ["peers", "planner", "record", "benchmark", "evidence"]
    assert "## Evidence follow-up" in report


@pytest.mark.asyncio
async def test_report_accounts_use_resolved_bank_type_and_limit_gap_recovery(monkeypatch):
    from agent_ui import evidence_models, insurance_solvency, pillar3

    company = pack()
    name, number = company["profile"]["company_name"], company["company_number"]
    web_url, issuer_url = "https://example.com/news", "https://example.com/issuer"
    notes = {"gaps": ["CET1 missing"]}
    result = {
        "company_type": "bank",
        "filings": [
            {
                "period": "2026-03-31",
                "banking_notes": notes,
                "issuer_website_candidates": [{"url": issuer_url}],
            },
            {"period": "2025-03-31", "banking_notes": {"gaps": ["Earlier CET1 missing"]}},
        ],
        "gaps": [],
    }
    company_metric = {"metric": "cet1"}
    supplements = [
        {"banking_notes": {"metrics": [company_metric]}},
        {"parent_group_disclosure": True, "banking_notes": {"metrics": [{"metric": "lcr"}]}},
    ]
    calls = []

    async def registry(*args):
        pytest.fail("Unexpected registry request")

    async def collect(company_number, company_name, registry_tool, company_type, **options):
        assert (company_number, company_name, registry_tool, company_type) == (
            number,
            name,
            registry,
            "retail",
        )
        assert options == {"period_limit": 3, "deadline": 1234}
        calls.append("accounts")
        return result

    async def regulatory(company_name, company_number, period, *, known_sources):
        assert (company_name, company_number, period) == (name, number, "2026-03-31")
        assert known_sources == [web_url, issuer_url]
        calls.append("pillar3")
        return supplements, None

    def resolve(banking_notes, metrics):
        assert banking_notes is notes and metrics == [company_metric]
        calls.append("resolve")

    async def insurance(accounts, company_name, company_number, sources, *, deadline):
        assert accounts is result and accounts["supplemental_filings"] is supplements
        assert (company_name, company_number, sources, deadline) == (name, number, [web_url], 1234)
        calls.append("insurance")

    monkeypatch.setattr(report_accounts, "collect_accounts", collect)
    monkeypatch.setattr(pillar3, "collect_pillar3", regulatory)
    monkeypatch.setattr(evidence_models, "resolve_metric_gaps", resolve)
    monkeypatch.setattr(insurance_solvency, "supplement_accounts", insurance)

    accounts, company_type = await report_accounts.collect_report_accounts(
        company, {"results": [{"url": web_url}]}, registry, deadline=1234
    )
    assert accounts is result and company_type == "bank"
    assert calls == ["accounts", "pillar3", "resolve", "insurance"]
    assert result["pillar3_attempt"] == {"sources": [web_url, issuer_url]}


@pytest.mark.asyncio
@pytest.mark.parametrize("financial_selection_fails", [False, True])
async def test_financial_observations_render_even_when_not_selected(
    monkeypatch, financial_selection_fails
):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)

    async def registry(*args):
        return {"hits": 1}

    async def accounts(*args, period_limit=2, deadline=None):
        assert period_limit == 3
        assert deadline is not None
        filings = []
        for period, revenue, profit in [("2026-03-28", "200", "10"), ("2025-03-29", "100", "20")]:
            figures = {
                k: {
                    "value": v,
                    "scale": 1000000,
                    "currency": "GBP",
                    "scope": "company",
                    "period": period,
                    "page": 1,
                    "excerpt": k + " " + v,
                }
                for k, v in [("revenue", revenue), ("operating_profit", profit)]
            }
            filings.append(
                {
                    "period": period,
                    "filed": period,
                    "description": "full",
                    "url": "https://example.com/accounts",
                    "figures": figures,
                }
            )
        filings[0]["comparatives"] = filings[1]["figures"]
        return {"filings": filings, "gaps": []}

    calls = []
    prompts = []

    async def select(bundle, prompt):
        calls.append(bundle)
        prompts.append(prompt)
        if len(calls) == 2 and financial_selection_fails:
            raise RuntimeError("Financial model selection unavailable")
        return [bundle.evidence[0].evidence_id]

    monkeypatch.setattr(report_accounts, "collect_accounts", accounts)
    monkeypatch.setattr(report_highlights, "select_highlights", select)
    report = await local.generate_local_report(pack(), "test", registry)
    assert len(calls) == 2
    assert "Retail accounts interpretation" in prompts[1]
    assert "Banking accounts interpretation" not in prompts[1]
    assert "not company evidence" in prompts[1]
    assert all(item.claim == "financial_observation" for item in calls[1].evidence)
    assert "## Financial Health" in report
    assert "Other calculated observations" in report
    assert ("Model financial observation selection failed" in report) is financial_selection_fails
    assert "Operating profit decreased 50.00%" in report
    assert "operating margin 5.00%" in report
    assert "#page=1" in report
