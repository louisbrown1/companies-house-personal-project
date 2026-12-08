import json
from types import SimpleNamespace

import pytest
from reportlab.pdfgen import canvas

from agent_ui import filing_peers, filing_reader
from agent_ui.filing_peers import screen_activity_document, screen_filing


def peer_filing(
    path, *, contents, statement_date, cover_number, cover_name="Example Retail Limited"
):
    pdf = canvas.Canvas(str(path))
    for page in range(1, 19):
        if page == 1:
            pdf.drawString(40, 760, cover_name)
            pdf.drawString(40, 730, "Financial statements 2026")
            pdf.drawString(40, 700, f"Company registration number {cover_number}")
        elif page == 2 and contents:
            pdf.drawString(40, 760, "Table of contents")
            pdf.drawString(40, 730, "Company balance sheet")
            pdf.drawString(480, 730, "12")
        elif page == 3:
            pdf.drawString(40, 740, "We sell clothing to customers in our shops.")
        elif page == 12:
            pdf.drawString(40, 760, "Company balance sheet")
            pdf.drawString(40, 730, f"As at {statement_date}")
        pdf.drawString(40, 580, "Additional text for the searchable annual financial report.")
        pdf.drawString(40, 550, "This page forms part of the statutory accounts of the retailer.")
        pdf.showPage()
    pdf.save()


@pytest.mark.parametrize("contents", [True, False], ids=["contents", "no-contents"])
def test_cold_peer_screen_verifies_dated_statement_before_using_activity(
    tmp_path, monkeypatch, contents
):
    path = tmp_path / "accounts.pdf"
    peer_filing(path, contents=contents, statement_date="28 March 2026", cover_number="00123456")
    cache = tmp_path / "cache"
    monkeypatch.setattr(filing_reader, "CACHE", cache)
    monkeypatch.setattr(filing_reader, "_engine", object())  # Native text is sufficient.
    issuer = SimpleNamespace(company_name="Example Retail Limited", company_number="00123456")
    verified, evidence = screen_activity_document(path, issuer, "2026-03-28")
    assert verified["verified"]
    assert verified["evidence"]["statement_dates"] == [
        {"page": 12, "latest_header_date": "2026-03-28", "heading": "Company balance sheet"}
    ]
    assert any("We sell clothing" in item["text"] and item["page"] == 3 for item in evidence)
    discovery = json.loads(next(cache.glob("*-peer-statements-v1.json")).read_text())["discovery"]
    assert bool(discovery["sections"]) is contents


@pytest.mark.asyncio
async def test_peer_screen_returns_bounded_cited_records_without_bundle(tmp_path, monkeypatch):
    from agent_ui.document_bundle import DocumentBundle

    path = tmp_path / "accounts.pdf"
    peer_filing(path, contents=True, statement_date="28 March 2026", cover_number="00123456")
    monkeypatch.setattr(filing_reader, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(filing_reader, "_engine", object())
    passages = [{"kind": "activity", "page": 3, "text": f"Activity {i}"} for i in range(12)]
    merchandise = {"kind": "merchandise", "page": 3, "text": "We sell food and clothing."}
    passages += [merchandise, {"kind": "peers", "page": 3, "text": "A named peer"}]
    monkeypatch.setattr(filing_peers, "disclosure_passages", lambda *args: passages)

    def reject_bundle(*args):
        raise AssertionError("Peer activity screening created a temporary bundle")

    monkeypatch.setattr(DocumentBundle, "__enter__", reject_bundle)

    async def download(url):
        return path

    monkeypatch.setattr(filing_reader, "download_document", download)
    issuer = SimpleNamespace(company_name="Example Retail Limited", company_number="00123456")
    result = await screen_filing(
        issuer,
        {
            "description_values": {"made_up_date": "2026-03-28"},
            "transaction_id": "example-filing",
            "links": {"document_metadata": "https://example.com/metadata"},
        },
    )
    filing = result["filings"][0]
    assert filing["document_identity"]["verified"]
    assert filing["period"] == "2026-03-28"
    assert "/00123456/filing-history/example-filing/" in filing["url"]
    assert filing["business_passages"] == [
        {**item, "source_id": f"filing_00123456_activity_{i}"}
        for i, item in enumerate(passages[:10])
    ] + [merchandise]
    assert "source_id" not in passages[0]


@pytest.mark.parametrize(
    ("cover_number", "statement_date", "scan_expected"),
    [
        ("00123456", "30 March 2026", True),
        ("00123456", "2026", True),
        ("00999999", "28 March 2026", False),
    ],
)
def test_cold_peer_screen_rejects_unverified_or_conflicting_source(
    tmp_path, monkeypatch, cover_number, statement_date, scan_expected
):
    path = tmp_path / "accounts.pdf"
    peer_filing(path, contents=True, statement_date=statement_date, cover_number=cover_number)
    cache = tmp_path / "cache"
    monkeypatch.setattr(filing_reader, "CACHE", cache)
    monkeypatch.setattr(filing_reader, "_engine", object())
    issuer = SimpleNamespace(company_name="Example Retail Limited", company_number="00123456")
    with pytest.raises(ValueError, match="identity or period unverified"):
        screen_activity_document(path, issuer, "2026-03-28")
    assert bool(list(cache.glob("*-peer-statements-v1.json"))) is scan_expected


@pytest.mark.parametrize(
    "name,number,period,valid",
    [
        ("Example Insurance PLC", "00123456", "28 March 2026", True),
        ("Other Insurance PLC", "00123456", "28 March 2026", False),
        ("Example Insurance Limited", "00123456", "28 March 2026", False),
        ("Example Insurance PLC", "00876543", "28 March 2026", False),
        ("Example Insurance PLC", "00123456", "28 March 2025", False),
    ],
)
def test_public_limited_suffix_follows_contents_without_weakening_identity(
    tmp_path, monkeypatch, name, number, period, valid
):
    path = tmp_path / "insurer.pdf"
    peer_filing(path, contents=True, statement_date=period, cover_number=number, cover_name=name)
    monkeypatch.setattr(filing_reader, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(filing_reader, "_engine", object())
    issuer = SimpleNamespace(
        company_name="Example Insurance Public Limited Company", company_number="00123456"
    )
    if valid:
        identity, _ = screen_activity_document(path, issuer, "2026-03-28")
        assert identity["verified"] and identity["evidence"]["statement_dates"][0]["page"] == 12
    else:
        with pytest.raises(ValueError, match="identity or period"):
            screen_activity_document(path, issuer, "2026-03-28")


@pytest.mark.parametrize("period,valid", [("2025-12-31", True), ("2024-12-31", False)])
def test_methodist_source_verifies_suffix_number_and_current_statement(period, valid):
    import gzip
    from pathlib import Path

    from agent_ui.document_context import bind_document

    with gzip.open(
        Path(__file__).parent / "fixtures/methodist_identity.json.gz", "rt", encoding="utf-8"
    ) as stream:
        document = json.load(stream)
    result = bind_document(
        document, "METHODIST INSURANCE PUBLIC LIMITED COMPANY", "00006369", period
    )["identity"]
    assert result["verified"] == valid
    assert result["checks"]["cover_name"] and result["checks"]["company_number"]
    assert result["evidence"]["statement_dates"][0]["latest_header_date"] == "2025-12-31"


def test_insurer_risk_class_passages_survive_introductory_clutter(tmp_path):
    path = tmp_path / "insurer.pdf"
    pdf = canvas.Canvas(str(path))
    for i in range(20):
        pdf.drawString(
            30,
            780 - i * 30,
            f"Director {i} has a career in commercial insurance for UK businesses.",
        )
    pdf.showPage()
    quote = "The company underwrites property insurance for commercial customers in the UK."
    pdf.drawString(30, 760, quote)
    pdf.drawString(
        30, 730, "These are the principal activities of the insurance company in the period."
    )
    pdf.save()
    records = filing_peers.disclosure_passages(path, {"identity": {"verified": True}, "pages": []})
    insurance = [r for r in records if r["kind"] == "insurance_activity"]
    assert insurance and insurance[0]["text"] == quote and insurance[0]["page"] == 2
    assert not any("career" in r["text"] for r in insurance)


@pytest.mark.parametrize(
    "change,valid", [("none", True), ("cover", False), ("number", False), ("period", False)]
)
def test_ecclesiastical_multiline_title_keeps_identity_and_date_checks(change, valid):
    import gzip
    from pathlib import Path

    from agent_ui.document_context import bind_document, cover_entities

    with gzip.open(
        Path(__file__).parent / "fixtures/ecclesiastical_identity.json.gz", "rt", encoding="utf-8"
    ) as stream:
        document = json.load(stream)
    assert cover_entities(document["pages"][0]) == {"ecclesiastical insurance office plc"}
    for page in document["pages"]:
        for box in page["boxes"]:
            if change == "cover" and page["page"] == 1:
                box["text"] = box["text"].replace("Ecclesiastical", "Different")
            if change == "number":
                box["text"] = box["text"].replace("00024869", "00024860")
    result = bind_document(
        document,
        "ECCLESIASTICAL INSURANCE OFFICE PUBLIC LIMITED COMPANY",
        "00024869",
        "2024-12-31" if change == "period" else "2025-12-31",
    )["identity"]
    assert result["verified"] is valid
    if valid:
        assert not result["contradictions"]
        assert result["evidence"]["statement_dates"][0]["latest_header_date"] == "2025-12-31"
    else:
        assert result["contradictions"]


def test_geography_is_scanned_beyond_opening_activity_budget(tmp_path, monkeypatch):
    from pathlib import Path

    fixture = json.loads((Path(__file__).parent / "fixtures/retail_geography.json").read_text())
    path = tmp_path / "geography.pdf"
    pdf = canvas.Canvas(str(path))
    for _ in range(13):
        pdf.drawString(40, 760, "We serve customers and follow international standards.")
        pdf.drawString(
            40, 740, "Our annual report describes policies for the current financial year."
        )
        pdf.showPage()
    # Native text: line wrapping is source layout, not a company-specific location rule.
    text = pdf.beginText(40, 760)
    import textwrap

    for line in textwrap.wrap(fixture["subject"], 95):
        text.textLine(line)
    pdf.drawText(text)
    pdf.save()
    monkeypatch.setattr(filing_reader, "CACHE", tmp_path / "cache")
    records = filing_peers.disclosure_passages(path, {"identity": {"verified": True}, "pages": []})
    geography = [r for r in records if r["kind"] == "operating_geography"]
    assert geography == [{"page": 14, "kind": "operating_geography", "text": fixture["subject"]}]
    assert len([r for r in records if r["kind"] == "activity"]) == 12
