import json
from decimal import Decimal

import httpx
import pytest
from fixture_accounts import filing
from fixture_documents import accounts_document as document

from agent_ui import accounts
from agent_ui.financial_health import add_financial_evidence
from agent_ui.validation import EvidenceBundle


def test_latest_distinct_periods_select_amendment_not_duplicate_year():
    old = filing("2024-03-30", "2024-08-01")
    initial = filing("2025-03-29", "2025-08-01")
    amended = filing("2025-03-29", "2026-09-01")
    latest = filing("2026-03-28", "2026-08-01")
    assert accounts.latest_periods(
        [old, initial, amended, latest, filing("bad", "2026-01-01")]
    ) == [latest, amended]


@pytest.mark.parametrize(
    "url",
    [
        "http://document-api.company-information.service.gov.uk/document/a",
        "https://document-api.company-information.service.gov.uk.evil.test/document/a",
        "https://user:password@document-api.company-information.service.gov.uk/document/a",
        "https://127.0.0.1/document/a",
        "https://example.test/document/a",
    ],
)
def test_document_url_rejects_untrusted_targets(url):
    with pytest.raises(ValueError):
        accounts.safe_document_url(url, redirect=True)


@pytest.mark.parametrize(
    "text,expected", [("(1,714)", "-1714"), ("1,040", "1040"), ("-", "0"), ("3.25", "3.25")]
)
def test_number_sign_and_scale(text, expected):
    assert accounts.number(text) == Decimal(expected)


def test_table_preserves_current_and_comparative_columns():
    current, gaps = accounts.extract_figures(document(), "2026-03-28", "EXAMPLE LIMITED")
    prior, _ = accounts.extract_figures(document(), "2025-03-29", "EXAMPLE LIMITED", column=1)
    assert not any("withheld" in gap for gap in gaps)
    assert current["revenue"]["value"] == "4624"
    assert prior["revenue"]["value"] == "4489"
    assert current["revenue"]["scale"] == 1000000
    assert current["revenue"]["currency"] == "GBP"
    assert current["revenue"]["page"] == 56


def test_scope_date_units_and_low_confidence_fail_closed():
    assert not accounts.extract_figures(document(), "2026-03-27", "EXAMPLE LIMITED")[0]
    assert not accounts.extract_figures(document(), "2026-03-28", "DIFFERENT LIMITED")[0]
    group = document()
    group["pages"][0]["boxes"][1]["text"] = "Consolidated Statement of Comprehensive Income"
    assert not accounts.extract_figures(group, "2026-03-28", "EXAMPLE LIMITED")[0]
    unclear = document()
    unclear["pages"][0]["boxes"][6]["text"] = "?"
    assert not accounts.extract_figures(unclear, "2026-03-28", "EXAMPLE LIMITED")[0]
    low = document()
    low["pages"][0]["boxes"][10]["score"] = 0.8
    assert "revenue" not in accounts.extract_figures(low, "2026-03-28", "EXAMPLE LIMITED")[0]


def test_apostrophe_noise_does_not_discard_a_label():
    doc = document()
    doc["pages"][0]["boxes"][8]["text"] = "T'otal assets"
    figures, _ = accounts.extract_figures(doc, "2026-03-28", "EXAMPLE LIMITED")
    assert figures["total_assets"]["value"] == "4624"


@pytest.mark.asyncio
async def test_download_does_not_forward_key_to_storage(monkeypatch, tmp_path):
    monkeypatch.setattr(accounts, "CACHE", tmp_path)
    monkeypatch.setenv("COMPANIES_HOUSE_API_KEY", "test-key")
    seen = []

    def handle(request):
        seen.append(request)
        if request.url.host.startswith("document-api"):
            assert request.headers.get("authorization")
            if request.url.path.endswith("/content"):
                return httpx.Response(
                    302,
                    headers={"location": "https://s3.eu-west-2.amazonaws.com/test/document.pdf"},
                )
            return httpx.Response(200, json={"resources": {"application/pdf": {}}})
        assert "authorization" not in request.headers
        return httpx.Response(200, content=b"%PDF-test")

    client = httpx.AsyncClient
    monkeypatch.setattr(
        accounts.httpx,
        "AsyncClient",
        lambda **kw: client(transport=httpx.MockTransport(handle), **kw),
    )
    path = await accounts.download_document(
        "https://document-api.company-information.service.gov.uk/document/abc"
    )
    assert path.read_bytes() == b"%PDF-test"
    assert len(seen) == 3


@pytest.mark.asyncio
async def test_missing_accounts_explicit_not_fabricated():
    async def registry(*args):
        return {"items": []}

    result = await accounts.collect_accounts("12345678", "Example", registry)
    assert result["filings"] == []
    assert any("Fewer than two" in gap for gap in result["gaps"])


def test_growth_uses_same_report_comparative_without_prior_filing_agreement():
    def entry(period, revenue):
        return {
            "period": period,
            "filed": period,
            "description": "full",
            "url": "https://example.com/accounts",
            "figures": {
                "revenue": {
                    "value": str(revenue),
                    "period": period,
                    "scale": 1000000,
                    "currency": "GBP",
                    "scope": "company",
                    "page": 1,
                    "excerpt": str(revenue),
                }
            },
        }

    new, old = entry("2026-03-28", 4624), entry("2025-03-29", 4489)
    new["comparatives"] = {"revenue": dict(old["figures"]["revenue"])}
    bundle, groups = EvidenceBundle(evidence=[], uncertainty=[]), {}
    add_financial_evidence(bundle, groups, {"filings": [new, old], "gaps": []})
    assert "increased 3.01%" in json.dumps(bundle.model_dump(mode="json"))
    new["comparatives"]["revenue"]["value"] = "4000"
    bundle, groups = EvidenceBundle(evidence=[], uncertainty=[]), {}
    add_financial_evidence(bundle, groups, {"filings": [new, old], "gaps": []})
    assert "increased 15.60%" in json.dumps(bundle.model_dump(mode="json"))
    bundle, groups = EvidenceBundle(evidence=[], uncertainty=[]), {}
    add_financial_evidence(bundle, groups, {"filings": [new], "gaps": []})
    assert "increased 15.60%" in json.dumps(bundle.model_dump(mode="json"))


def test_three_filing_selection_is_opt_in_and_keeps_amendments():
    items = [
        filing("2023-03-25", "2023-08-01"),
        filing("2024-03-30", "2024-08-01"),
        filing("2025-03-29", "2025-08-01"),
        filing("2025-03-29", "2026-09-01"),
        filing("2026-03-28", "2026-08-01"),
    ]
    assert len(accounts.latest_periods(items)) == 2
    selected = accounts.latest_periods(items, 3)
    assert len(selected) == 3
    assert selected[1]["date"] == "2026-09-01"
    assert selected[-1]["description_values"]["made_up_date"] == "2024-03-30"


def test_complete_comparatives_avoid_redundant_older_scan_but_gaps_do_not():
    required = (
        "revenue",
        "operating_profit",
        "operating_cash_flow",
        "cash",
        "current_assets",
        "current_liabilities",
    )
    filing = {
        "document_identity": {"verified": True},
        "comparatives": {
            m: {"period": "2024-03-30", "scope": "company", "excerpt": "Verified row", "page": 50}
            for m in required
        },
    }
    assert accounts.comparative_history_complete(filing, "2024-03-30", "retail")
    filing["comparatives"]["cash"]["scope"] = "group"
    assert not accounts.comparative_history_complete(filing, "2024-03-30", "retail")
    filing["comparatives"]["cash"]["scope"] = "company"
    filing["document_identity"]["verified"] = False
    assert not accounts.comparative_history_complete(filing, "2024-03-30", "retail")


def test_profit_bridge_uses_current_and_comparative_columns_in_one_report():
    metrics = (
        "revenue",
        "cost_of_sales",
        "gross_profit",
        "administrative_expenses",
        "operating_profit",
    )

    def values(period, amounts):
        return {
            m: {
                "value": str(v),
                "scale": 1000000,
                "currency": "GBP",
                "scope": "company",
                "period": period,
                "page": 10,
                "excerpt": m + " " + str(v),
            }
            for m, v in zip(metrics, amounts)
        }

    filing = {
        "period": "2026-03-28",
        "filed": "2026-07-01",
        "description": "full",
        "url": "https://example.com/latest",
        "figures": values("2026-03-28", [100, -60, 40, -20, 20]),
        "comparatives": values("2025-03-29", [80, -50, 30, -15, 15]),
    }
    bundle = EvidenceBundle(evidence=[], uncertainty=[])
    add_financial_evidence(bundle, {}, {"filings": [filing], "gaps": []})
    bridges = [
        e
        for e in bundle.evidence
        if e.claim == "financial_observation"
        and e.structured_fact[e.claim].get("category") == "profit_explanation"
    ]
    assert len(bridges) == 1
    assert (
        "total operating-profit movement +5.00"
        in bridges[0].structured_fact["financial_observation"]["observation"]
    )
    ids = bridges[0].structured_fact["financial_observation"]["inputs"]
    assert len(ids) == 10
    assert all(
        str(e.source.url).startswith(filing["url"]) for e in bundle.evidence if e.evidence_id in ids
    )


def test_bank_comparative_reuse_requires_total_equity_in_company_scope():
    metrics = ("customer_loans", "customer_deposits", "total_assets", "total_equity")
    filing = {
        "document_identity": {"verified": True},
        "comparatives": {
            m: {"period": "2024-12-31", "scope": "company", "excerpt": "Source row", "page": 10}
            for m in metrics
        },
    }
    assert accounts.comparative_history_complete(filing, "2024-12-31", "bank")
    filing["comparatives"]["total_equity"]["scope"] = "group"
    assert not accounts.comparative_history_complete(filing, "2024-12-31", "bank")


@pytest.mark.parametrize(
    "reason",
    [
        "entity scope unsupported or ambiguous",
        "accounting date could not be confirmed",
        "monetary scale unclear",
    ],
)
def test_recovered_pages_remove_only_their_provisional_failures(reason):
    from agent_ui.accounts import unresolved_extraction_gaps

    gaps = [
        f"Page 18: {reason}; figures withheld.",
        f"Page 20: {reason}; figures withheld.",
        "No supported financial table could be extracted. No financial conclusion inferred.",
        "Conflicting revenue; withheld.",
    ]
    assert unresolved_extraction_gaps(gaps, {}) == gaps
    assert unresolved_extraction_gaps(gaps, {"current_assets": {"page": 18}}) == [gaps[1], gaps[3]]
