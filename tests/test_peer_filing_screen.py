import json
from types import SimpleNamespace

import pytest
from reportlab.pdfgen import canvas

from agent_ui import accounts
from agent_ui.filing_peers import screen_activity_document


def peer_filing(path, *, contents, statement_date, cover_number):
    pdf = canvas.Canvas(str(path))
    for page in range(1, 19):
        if page == 1:
            pdf.drawString(40, 760, "Example Retail Limited")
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
    monkeypatch.setattr(accounts, "CACHE", cache)
    monkeypatch.setattr(accounts, "_engine", object())  # Native text is sufficient.
    issuer = SimpleNamespace(company_name="Example Retail Limited", company_number="00123456")
    verified, evidence = screen_activity_document(path, issuer, "2026-03-28")
    assert verified["verified"]
    assert verified["evidence"]["statement_dates"] == [
        {"page": 12, "latest_header_date": "2026-03-28", "heading": "Company balance sheet"}
    ]
    assert "We sell clothing" in evidence
    discovery = json.loads(next(cache.glob("*-peer-statements-v1.json")).read_text())["discovery"]
    assert bool(discovery["sections"]) is contents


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
    monkeypatch.setattr(accounts, "CACHE", cache)
    monkeypatch.setattr(accounts, "_engine", object())
    issuer = SimpleNamespace(company_name="Example Retail Limited", company_number="00123456")
    with pytest.raises(ValueError, match="identity or period unverified"):
        screen_activity_document(path, issuer, "2026-03-28")
    assert bool(list(cache.glob("*-peer-statements-v1.json"))) is scan_expected
