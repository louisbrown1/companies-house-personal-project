import json
import logging
from decimal import Decimal

import httpx
import pytest
from fixture_accounts import filing
from fixture_documents import accounts_document as document

from agent_ui import (
    accounts,
    accounts_notes,
    banking_notes,
    figure_extraction,
    filing_history,
    filing_lifecycle,
    filing_notes,
    filing_post_extraction,
    filing_reader,
    filing_statements,
    page_selection,
)
from agent_ui.financial_health import add_financial_evidence
from agent_ui.validation import EvidenceBundle


def test_latest_distinct_periods_select_amendment_not_duplicate_year():
    old = filing("2024-03-30", "2024-08-01")
    initial = filing("2025-03-29", "2025-08-01")
    amended = filing("2025-03-29", "2026-09-01")
    latest = filing("2026-03-28", "2026-08-01")
    assert filing_history.latest_periods(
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
        filing_reader.safe_document_url(url, redirect=True)


@pytest.mark.parametrize(
    "text,expected", [("(1,714)", "-1714"), ("1,040", "1040"), ("-", "0"), ("3.25", "3.25")]
)
def test_number_sign_and_scale(text, expected):
    assert figure_extraction.number(text) == Decimal(expected)


def test_table_preserves_current_and_comparative_columns():
    current, gaps = filing_statements.extract_figures(document(), "2026-03-28", "EXAMPLE LIMITED")
    prior, _ = filing_statements.extract_figures(
        document(), "2025-03-29", "EXAMPLE LIMITED", column=1
    )
    assert not any("withheld" in gap for gap in gaps)
    assert current["revenue"]["value"] == "4624"
    assert prior["revenue"]["value"] == "4489"
    assert current["revenue"]["scale"] == 1000000
    assert current["revenue"]["currency"] == "GBP"
    assert current["revenue"]["page"] == 56


def test_scope_date_units_and_low_confidence_fail_closed():
    assert not filing_statements.extract_figures(document(), "2026-03-27", "EXAMPLE LIMITED")[0]
    assert not filing_statements.extract_figures(document(), "2026-03-28", "DIFFERENT LIMITED")[0]
    group = document()
    group["pages"][0]["boxes"][1]["text"] = "Consolidated Statement of Comprehensive Income"
    assert not filing_statements.extract_figures(group, "2026-03-28", "EXAMPLE LIMITED")[0]
    unclear = document()
    unclear["pages"][0]["boxes"][6]["text"] = "?"
    assert not filing_statements.extract_figures(unclear, "2026-03-28", "EXAMPLE LIMITED")[0]
    low = document()
    low["pages"][0]["boxes"][10]["score"] = 0.8
    assert (
        "revenue" not in filing_statements.extract_figures(low, "2026-03-28", "EXAMPLE LIMITED")[0]
    )


def test_apostrophe_noise_does_not_discard_a_label():
    doc = document()
    doc["pages"][0]["boxes"][8]["text"] = "T'otal assets"
    figures, _ = filing_statements.extract_figures(doc, "2026-03-28", "EXAMPLE LIMITED")
    assert figures["total_assets"]["value"] == "4624"


def test_standalone_conflicts_are_returned_for_filing_audit():
    doc = document()
    second_page = document()["pages"][0]
    second_page["page"] = 57
    second_page["boxes"][10]["text"] = "4,625"
    doc["pages"].append(second_page)
    original = json.dumps(doc)
    period = "2026-03-28"

    figures, gaps, conflicts = figure_extraction.extract_figures(doc, period, "EXAMPLE LIMITED")

    assert "revenue" not in figures
    assert figures["operating_profit"]["value"] == "327"
    assert "revenue: conflicting values withheld." in gaps
    assert conflicts == [["company", period, "revenue"]]
    assert json.dumps(doc) == original

    previous = ["group", period, "cash"]
    audit = [previous]
    assert filing_statements.extract_figures(
        doc, period, "EXAMPLE LIMITED", conflict_keys=audit
    ) == (
        figures,
        gaps,
    )
    assert audit == [previous, *conflicts]


@pytest.mark.asyncio
@pytest.mark.parametrize("sector", ["bank", "trading"])
async def test_filing_notes_reextract_selected_pages_after_ocr_retry(monkeypatch, sector):
    source = {"pages": []}
    selected, refined = {"pages": [{"page": 7}]}, {"pages": [{"page": 7, "boxes": []}]}
    selection = {"selected_pages": [7]}
    initial = {"retry_pages": [7], "gaps": ["provisional gap"]}
    final = {"retry_pages": [], "gaps": ["remaining gap"]}
    period, prior = "2026-03-28", "2025-03-29"
    filing, gaps = {"period": period, "banking": sector == "bank", "figures": {"cash": {}}}, []
    path, name = "filing.pdf", "Example Limited"
    extracted = []

    async def select(pdf, doc, company_type, *, evidence_check):
        assert (pdf, doc, company_type) == (path, source, sector)
        return selected, selection

    def retry(pdf, doc, pages):
        assert (pdf, doc, pages) == (path, selected, [7])
        return refined

    sector_args = (period, name) if sector == "bank" else (period, prior, name, sector)

    def extract(doc, *args):
        assert args == sector_args
        extracted.append(doc)
        return initial if doc is selected else final

    monkeypatch.setattr(page_selection, "select_note_pages", select)
    monkeypatch.setattr(filing_reader, "refine_note_pages", retry)
    if sector == "bank":
        monkeypatch.setattr(banking_notes, "extract_banking_notes", extract)
        await filing_notes.collect_scoped_notes(
            path, source, filing, name, gaps, include_notes=True, latest_filing=True
        )
        assert filing["banking_notes"] == final
        assert len(gaps) == 1 and gaps[0].startswith(f"{period}: Targeted note retrieval")
    else:
        monkeypatch.setattr(accounts_notes, "extract_notes", extract)
        await filing_notes.collect_standalone_notes(path, source, filing, name, sector, prior, gaps)
        assert filing["notes"] == final
        assert gaps == [f"{period}: remaining gap"]

    assert extracted == [selected, refined]
    assert filing["page_selection"] == selection
    assert filing["figures"] == {"cash": {}}


@pytest.mark.asyncio
async def test_download_does_not_forward_key_to_storage(monkeypatch, tmp_path):
    monkeypatch.setattr(filing_reader, "CACHE", tmp_path)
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
        filing_reader.httpx,
        "AsyncClient",
        lambda **kw: client(transport=httpx.MockTransport(handle), **kw),
    )
    path = await filing_reader.download_document(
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
    assert len(filing_history.latest_periods(items)) == 2
    selected = filing_history.latest_periods(items, 3)
    assert len(selected) == 3
    assert selected[1]["date"] == "2026-09-01"
    assert selected[-1]["description_values"]["made_up_date"] == "2024-03-30"


@pytest.mark.asyncio
async def test_history_uses_company_type_from_processed_filing_for_comparative_reuse(monkeypatch):
    older = filing("2024-12-31", "2025-06-01", "older")
    latest = filing("2025-12-31", "2026-06-01", "latest")
    processed = []

    async def registry(*args):
        return {"items": [older, latest]}

    async def process(filing, item, company_number, company_name, company_type, result, **options):
        processed.append(item["transaction_id"])
        assert company_type == "trading"
        assert options["latest_filing"] and options["prior_period"] == "2024-12-31"
        filing["document_identity"] = {"verified": True}
        filing["comparatives"] = {
            metric: {"period": "2024-12-31", "scope": "company", "excerpt": "Verified", "page": 5}
            for metric in ("customer_loans", "customer_deposits", "total_assets", "total_equity")
        }
        return "bank"

    monkeypatch.setattr(filing_lifecycle, "run_filing", process)
    result = await accounts.collect_accounts("12345678", "Example", registry, "trading")

    assert processed == ["latest"]
    current, prior = result["filings"]
    assert current["period"] == "2025-12-31" and prior["period"] == "2024-12-31"
    assert prior["covered_by_comparative"] == current["url"]


@pytest.mark.asyncio
@pytest.mark.parametrize("total_count", [100, 101])
async def test_history_coverage_warns_after_selecting_distinct_periods(monkeypatch, total_count):
    initial = filing("2025-12-31", "2026-04-01", "initial")
    amended = filing("2025-12-31", "2026-06-01", "amended")

    async def registry(tool, arguments):
        assert tool == "filing_history"
        assert arguments == {
            "company_number": "12345678",
            "category": "accounts",
            "items_per_page": 100,
        }
        return {"items": [initial, amended], "total_count": total_count}

    async def process(filing, item, company_number, company_name, company_type, result, **options):
        assert item is amended
        return company_type

    monkeypatch.setattr(filing_lifecycle, "run_filing", process)
    result = await accounts.collect_accounts("12345678", "Example", registry)

    assert [record["filed"] for record in result["filings"]] == ["2026-06-01"]
    expected = ["Fewer than two distinct accounts reporting periods are available."]
    if total_count == 101:
        expected.insert(0, "Selection is limited to the latest 100 accounts filing records.")
    assert result["gaps"][:-1] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("transaction", ["", "../other-filing", "filing?download=1"])
async def test_invalid_transaction_id_stops_before_filing_processing(monkeypatch, transaction):
    async def registry(*args):
        return {"items": [filing("2025-12-31", "2026-06-01", transaction)]}

    async def process(*args, **kwargs):
        pytest.fail("An invalid filing identifier must not reach filing processing")

    monkeypatch.setattr(filing_lifecycle, "run_filing", process)
    result = await accounts.collect_accounts("12345678", "Example", registry)
    assert result["filings"] == []
    assert "Accounts filing history unavailable; financial health not assessed." in result["gaps"]


@pytest.mark.asyncio
@pytest.mark.parametrize("registry_fails", [False, True])
async def test_history_failure_preserves_partial_result_and_appends_caveat(
    monkeypatch, caplog, registry_fails
):
    async def registry(*args):
        if registry_fails:
            raise RuntimeError("Registry unavailable")
        return {"items": [filing("2025-12-31", "2026-06-01")]}

    async def process(filing, item, company_number, company_name, company_type, result, **options):
        filing["figures"]["cash"] = {"page": 3}
        raise RuntimeError("Processing interrupted")

    monkeypatch.setattr(filing_lifecycle, "run_filing", process)
    result = await accounts.collect_accounts("12345678", "Example", registry)

    if registry_fails:
        assert result["filings"] == []
    else:
        assert result["filings"][0]["figures"] == {"cash": {"page": 3}}
    assert (
        result["gaps"][-2] == "Accounts filing history unavailable; financial health not assessed."
    )
    assert result["gaps"][-1].startswith("Accounts are historical filings.")
    assert (
        "agent_ui.accounts",
        logging.WARNING,
        "Accounts filing selection failed (RuntimeError)",
    ) in caplog.record_tuples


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
    assert filing_history.comparative_history_complete(filing, "2024-03-30", "retail")
    filing["comparatives"]["cash"]["scope"] = "group"
    assert not filing_history.comparative_history_complete(filing, "2024-03-30", "retail")
    filing["comparatives"]["cash"]["scope"] = "company"
    filing["document_identity"]["verified"] = False
    assert not filing_history.comparative_history_complete(filing, "2024-03-30", "retail")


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
    assert filing_history.comparative_history_complete(filing, "2024-12-31", "bank")
    filing["comparatives"]["total_equity"]["scope"] = "group"
    assert not filing_history.comparative_history_complete(filing, "2024-12-31", "bank")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason",
    [
        "entity scope unsupported or ambiguous",
        "accounting date could not be confirmed",
        "monetary scale unclear",
    ],
)
async def test_recovered_pages_remove_only_their_provisional_failures(reason, monkeypatch):
    from agent_ui.figure_extraction import unresolved_extraction_gaps

    gaps = [
        f"Page 18: {reason}; figures withheld.",
        f"Page 20: {reason}; figures withheld.",
        "No supported financial table could be extracted. No financial conclusion inferred.",
        "Conflicting revenue; withheld.",
    ]
    assert unresolved_extraction_gaps(gaps, {}) == gaps
    period, prior = "2026-03-28", "2025-03-29"
    report_gaps = ["Earlier filing gap"]
    expected = ["Earlier filing gap", f"{period}: {gaps[1]}", f"{period}: {gaps[3]}"]

    async def notes(path, document, filing, name, sector, prior_period, output_gaps):
        assert output_gaps == expected and prior_period == prior
        output_gaps.append("Note gap")

    monkeypatch.setattr(filing_notes, "collect_standalone_notes", notes)
    await filing_post_extraction.handle_filing_statement_outcome(
        "source.pdf",
        {},
        {"period": period, "figures": {"current_assets": {"page": 18}}},
        "Example Limited",
        "trading",
        prior,
        gaps,
        report_gaps,
        coverage_verified=True,
        scoped=False,
        include_notes=True,
        latest_filing=True,
    )
    assert report_gaps == [*expected, "Note gap"]
