"""Insurer coverage is a sourced calculation, not an inferred underwriting ratio."""

import io
from decimal import Decimal

import httpx
import pytest
from fixture_documents import business_profile_document as document
from pydantic import ValidationError
from reportlab.pdfgen import canvas

from agent_ui import insurance_solvency as sfcr
from agent_ui.business_profiles import classify_document
from agent_ui.validation import EvidenceBundle

NAME = "EXAMPLE INSURANCE COMPANY LIMITED"
PERIOD = "2025-12-31"


def source_pdf(
    *,
    name=NAME,
    period="31 December 2025",
    units="Pounds Sterling rounded to the nearest thousand",
    blank_total=False,
    ratio="136.10%",
    duplicate=False,
    wrong_label=False,
):
    out = io.BytesIO()
    c = canvas.Canvas(out, pagesize=(850, 600))
    c.setFont("Helvetica", 9)
    for y, text in [
        (560, name),
        (540, "Solvency and Financial Condition Report 2025"),
        (520, f"For the year ended {period}"),
        (500, f"All amounts in this SFCR are shown in {units}."),
    ]:
        c.drawString(30, y, text)
    c.showPage()
    c.setFont("Helvetica", 6)
    c.drawString(30, 570, "IR.23.01.01 Own Funds")
    c.drawCentredString(600, 550, "Total")
    c.drawCentredString(650, 550, "Tier 1")
    c.drawCentredString(600, 535, "C0010")
    c.drawCentredString(650, 535, "C0020")
    rows = [
        ("R0540", "Total eligible own funds to meet the SCR", "188,620"),
        ("R0550", "Total eligible own funds to meet the MCR", "188,620"),
        ("R0580", "SCR", "138,589"),
        ("R0600", "MCR", "34,647"),
        ("R0620", "Ratio of Eligible own funds to SCR", ratio),
        ("R0640", "Ratio of Eligible own funds to MCR", "544.40%"),
    ]
    if duplicate:
        rows.append(rows[0])
    for i, (code, label, value) in enumerate(rows):
        y = 510 - i * 18
        c.drawString(20, y, code)
        c.drawString(65, y, "Available funds" if wrong_label and code == "R0540" else label)
        if not (blank_total and code == "R0540"):
            c.drawRightString(620, y, value)
        if code in {"R0540", "R0550"}:
            c.drawRightString(670, y, "188,620")
    c.save()
    return out.getvalue()


def extract(**kwargs):
    return sfcr.extract_sfcr(source_pdf(**kwargs), NAME, "12345678", PERIOD)


def test_qrt_totals_and_reconciled_coverage_with_native_geometry():
    values = extract()
    assert [(r.metric, r.value) for r in values] == [
        ("scr_coverage", Decimal("136.10")),
        ("mcr_coverage", Decimal("544.40")),
    ]
    assert all(
        r.page == 2 and r.scope == "company" and r.eligible_own_funds == 188620 for r in values
    )
    assert all(r.document_sha256 and "R0" in r.excerpt for r in values)
    assert len({r.document_sha256 for r in values}) == 1


@pytest.mark.parametrize(
    "kwargs",
    [
        {"name": "OTHER INSURANCE COMPANY LIMITED"},
        {"name": NAME + " GROUP"},
        {"period": "31 December 2024"},
        {"units": "USD millions"},
        {"duplicate": True},
    ],
)
def test_wrong_identity_period_units_group_and_duplicate_tables_withheld(kwargs):
    assert extract(**kwargs) == []


@pytest.mark.parametrize(
    "kwargs", [{"blank_total": True}, {"ratio": "150.00%"}, {"wrong_label": True}]
)
def test_tier_values_labels_and_published_percentage_cannot_replace_missing_total(kwargs):
    assert [r.metric for r in extract(**kwargs)] == ["mcr_coverage"]


@pytest.mark.parametrize(
    "change",
    [
        {"capital_requirement": "0"},
        {"eligible_own_funds": "-1"},
        {"eligible_own_funds": "NaN"},
        {"scope": "group"},
        {"value": "140"},
        {"published_percent": "140"},
        {"scale": 1000000},
    ],
)
def test_typed_calculations_reject_invalid_or_unreconciled_values(change):
    raw = extract()[0].model_dump()
    with pytest.raises(ValidationError):
        sfcr.SolvencyRatio.model_validate({**raw, **change})


@pytest.mark.asyncio
async def test_discovery_follows_issuer_links_without_search_key(monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    calls = []

    async def fetch(client, url, host):
        calls.append(url)
        if url.endswith(".pdf"):
            return source_pdf(), url
        return (
            b'<a href="/disclosures/sfcr.pdf">Solvency and Financial Condition Report 2025</a>',
            url,
        )

    async def no_browser(*a, **k):
        raise AssertionError("Known filing website needs no browser/search")

    monkeypatch.setattr(sfcr, "fetch_public", fetch)
    monkeypatch.setattr("agent_ui.browser_research.discover", no_browser)
    result, gap = await sfcr.collect_sfcr(NAME, "12345678", PERIOD, ["https://example.com/"])
    assert gap is None and len(result[0]["ratios"]) == 2
    assert calls == ["https://example.com/", "https://example.com/disclosures/sfcr.pdf"]


@pytest.mark.asyncio
async def test_discovery_pdf_limit_and_wrong_sources_do_not_publish(monkeypatch):
    calls = []

    async def fetch(client, url, host):
        calls.append(url)
        if url.endswith(".pdf"):
            return source_pdf(name="OTHER LIMITED"), url
        return "".join(f'<a href="/{i}.pdf">SFCR</a>' for i in range(9)).encode(), url

    monkeypatch.setattr(sfcr, "fetch_public", fetch)
    result, gap = await sfcr.collect_sfcr(NAME, "12345678", PERIOD, ["https://example.com/"])
    assert result == [] and gap and sum(u.endswith(".pdf") for u in calls) == 4


@pytest.mark.asyncio
async def test_quota_failure_uses_bounded_sfcr_browser_discovery(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("TAVILY_API_KEY", "test")

    async def exhausted(*a, **k):
        return httpx.Response(432, request=httpx.Request("POST", "https://api.tavily.com/search"))

    async def discover(*args, **kwargs):
        assert args[2] == "sfcr"
        return SimpleNamespace(pages=[], links=["https://example.com/sfcr.pdf"])

    async def fetch(client, url, host):
        return source_pdf(), url

    monkeypatch.setattr(sfcr, "post_json", exhausted)
    monkeypatch.setattr("agent_ui.browser_research.discover", discover)
    monkeypatch.setattr(sfcr, "fetch_public", fetch)
    result, gap = await sfcr.collect_sfcr(NAME, "12345678", PERIOD)
    assert gap is None and len(result[0]["ratios"]) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "activity",
    [
        "The company acts as an employing entity for the insurance group.",
        "The company is an insurance broker.",
        "The company is a subsidiary of an insurer.",
    ],
)
async def test_service_broker_and_unresolved_profiles_never_request_sfcr(monkeypatch, activity):
    async def fail(*a, **k):
        raise AssertionError("Must not request insurer SFCR")

    monkeypatch.setattr(sfcr, "collect_sfcr", fail)
    d = document(activity)
    accounts = {
        "filings": [
            {
                "period": PERIOD,
                "sha256": d["sha256"],
                "document_identity": d["identity"],
                "business_profile": classify_document(d).model_dump(),
            }
        ]
    }
    await sfcr.supplement_accounts(accounts, NAME, "12345678")
    assert "insurance_supplements" not in accounts


@pytest.mark.asyncio
async def test_carrier_gate_requires_matching_filing_provenance(monkeypatch):
    calls = []

    async def collect(*a, **k):
        calls.append(a)
        return [], "SFCR unavailable"

    monkeypatch.setattr(sfcr, "collect_sfcr", collect)
    d = document("The company is an insurer writing insurance contracts.")
    f = {
        "period": PERIOD,
        "sha256": d["sha256"],
        "document_identity": d["identity"],
        "business_profile": classify_document(d).model_dump(),
    }
    accounts = {"filings": [f]}
    await sfcr.supplement_accounts(accounts, NAME, "12345678")
    assert len(calls) == 1 and accounts["gaps"] == ["SFCR unavailable"]
    f["sha256"] = "b" * 64
    await sfcr.supplement_accounts(accounts, NAME, "12345678")
    assert len(calls) == 1


@pytest.mark.parametrize("selected", [False, True])
def test_solvency_observations_render_with_typed_inputs_and_pdf_citations(selected):
    from fixture_accounts import financial_filing as filing
    from fixture_credit import REGISTRY_ARGS as ARGS
    from fixture_credit import registry_pack as pack

    from agent_ui.financial_health import add_financial_evidence
    from agent_ui.report_evidence import build_evidence
    from agent_ui.report_rendering import render_report

    bundle, groups = build_evidence(pack(), {"hits": 0, "items": []}, ARGS)
    carrier = filing(PERIOD, {"profit_before_tax": 31447, "cash": 24039})
    carrier["business_profile"] = classify_document(
        document("The company is an insurer writing insurance contracts.")
    ).model_dump()
    accounts = {
        "filings": [carrier],
        "gaps": [],
        "insurance_supplements": [
            {
                "url": "https://example.com/sfcr.pdf",
                "ratios": [r.model_dump(mode="json") for r in extract()],
            }
        ],
    }
    add_financial_evidence(bundle, groups, accounts)
    if selected:
        groups["financial_selected"] = list(groups["financial_observations"])
    report = render_report(bundle, groups, [])
    assert "Company activity profile: insurance carrier" in report
    assert "31447" in report
    assert "136.10%" in report and "544.40%" in report
    assert "#page=2" in report and "not a liquidity measure" in report
    assert len(groups["insurance_ratios"]) == 2
    assert all(
        e.typed_fact is not None for e in bundle.evidence if e.claim == "insurance_solvency_ratio"
    )
    EvidenceBundle.model_validate(bundle.model_dump())


def test_explicit_underwriting_risk_through_agents_is_a_carrier_not_a_broker():
    source = document(
        "The Company underwrites insurance risk sold through underwriting agents in eight UK locations."
    )
    assert classify_document(source).profile == "insurance_carrier"
    source = document(
        "The Company underwrites insurance risk on behalf of another insurer as an agent."
    )
    assert classify_document(source).profile is None


def test_sfcr_browser_queries_and_navigation_are_disclosure_specific():
    from agent_ui.browser_research import discovery_queries, shortlist_links

    assert "SFCR" in discovery_queries(NAME, "12345678", "sfcr", PERIOD)[0]
    links = [
        {"url": "https://example.com/solvency", "label": "Solvency reports"},
        {"url": "https://example.com/careers", "label": "Careers"},
    ]
    assert shortlist_links(links, "sfcr", set()) == links[:1]


def test_malformed_pdf_is_a_gap_not_a_report_failure():
    assert sfcr.extract_sfcr(b"%PDF broken", NAME, "12345678", PERIOD) == []
