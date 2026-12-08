from copy import deepcopy

import pytest
from fixture_documents import bind_identity as bind
from fixture_documents import discovery_box as box
from fixture_documents import identity_document as document

from agent_ui import filing_reader
from agent_ui.document_context import bind_document, canonical_number, section_scope
from agent_ui.document_discovery import contents_entries, discover, heading_matches, title_kind
from agent_ui.filing_identity import verify_filing_identity


def test_compact_ocr_contents_titles_match_only_known_statement_headings():
    assert title_kind("Financialstatements") == "financial_section"
    assert title_kind("Statementoffinancialposition") == "statement"
    assert heading_matches("Financialstatements", "Financial statements")
    assert title_kind("Strategicstatement") is None


@pytest.mark.parametrize("before", [True, False])
def test_multicolumn_contents_and_continuation(before):
    boxes = []
    for row in range(4):
        for col in range(2):
            x = 40 + col * 400
            y = 80 + row * 30
            boxes.extend(
                [
                    box("Company balance sheet", x + (40 if before else 0), y, 230),
                    box(str(20 + row + col * 10), x + (0 if before else 290), y, 25),
                ]
            )
    entries = contents_entries({"page_count": 100, "pages": [{"page": 3, "boxes": boxes}]})
    assert len(entries) == 8
    assert all(e["kind"] == "statement" for e in entries)
    assert {e["printed_page"] for e in entries} == {20, 21, 22, 23, 30, 31, 32, 33}


def test_offsets_are_verified_at_destination_and_scope_is_not_interchangeable():
    sources = {i: [box("Ordinary report text")] for i in range(30)}
    sources[2] = [
        box("IN THIS REPORT"),
        box("Company balance sheet", 40, 100),
        box("20", 400, 100, 25),
        box("1", 500, 800, 20),
    ]
    sources[3] = [box("Ordinary report text"), box("2", 500, 800, 20)]
    sources[19] = [box("Consolidated balance sheet")]
    sources[21] = [box("Company balance sheet")]
    pages = {}

    def read(i, headers_only=False):
        if not headers_only:
            pages[i] = sources[i]
        return sources[i]

    result = discover(pages, read, 30)
    assert result["printed_page_offset"] == 2
    assert result["targets"] == {21}
    assert result["sections"][0]["pdf_page"] == 22
    assert not heading_matches("Company balance sheet", "Consolidated balance sheet")


def test_header_fallback_is_bounded_and_rereads_full_statement():
    pages = {}
    calls = []

    def read(i, headers_only=False):
        calls.append((i, headers_only))
        values = [box("Company income statement" if i == 90 else "Ordinary report text")]
        if not headers_only:
            pages[i] = values
        return values

    result = discover(pages, read, 400)
    assert result["targets"] == {90}
    assert (90, True) in calls and (90, False) in calls
    assert len(result["fallback_header_pages"]) == 200
    assert result["fallback_truncated"]
    assert len(pages) == 9


def test_multiline_name_short_number_and_shared_statement_date():
    identity = bind(document())
    assert identity["verified"]
    assert identity["evidence"]["source_numbers"] == ["00140269"]
    assert not bind(document(), "2025-03-31")["verified"]


def test_number_prefix_is_preserved():
    assert canonical_number("SC123456") == "SC123456"
    assert canonical_number("123456") == "00123456"
    assert not bind(document("SC140269"))["verified"]


def test_registry_provenance_can_resolve_missing_number_but_never_contradictions():
    d = document()
    d["pages"][0]["boxes"].pop(2)
    assert not bind(d)["verified"]
    d["registry_binding"] = {
        "source": "companies_house_filing_history",
        "company_number": "00140269",
        "period": "2026-03-31",
    }
    assert bind(d)["verified"]
    for bad in [
        box("Company registration number 99999999", y=110),
        box("Other Business Limited", y=20),
    ]:
        changed = deepcopy(d)
        changed["pages"][0]["boxes"].append(bad)
        assert not bind(changed)["verified"]
    changed = deepcopy(d)
    changed["pages"][1]["boxes"][2]["text"] = "2027"
    assert not bind(changed)["verified"]


def test_report_year_alone_is_not_a_period_binding():
    d = document()
    d["pages"] = d["pages"][:1]
    assert not bind(d)["verified"]


def test_week_based_periods_and_separate_equity_comparative_are_not_mixed():
    d = document()
    d["pages"][0]["boxes"][-1]["text"] = "Report and Accounts 2025"
    d["pages"][1]["boxes"][1]["text"] = "AT 27 DECEMBER2025 (2024: 28 DECEMBER 2024)"
    d["pages"][1]["boxes"][2]["text"] = "2025"
    d["pages"][1]["boxes"][3]["text"] = "2024"
    d["statement_pages"].append(21)
    d["pages"].append(
        {
            "page": 21,
            "boxes": [
                box("Statement of changes in equity"),
                box("52 weeks ended 28 December 2024", y=100),
                box("GBP000", y=150),
            ],
        }
    )
    assert bind(d, "2025-12-27")["verified"]
    assert not bind(d, "2024-12-28")["verified"]


def test_cross_reference_does_not_establish_group_scope():
    d = {
        "identity": {"verified": True},
        "pages": [
            {
                "page": 10,
                "boxes": [
                    box("Refer to Note 13 of the", y=100),
                    box("Consolidated Financial Statements", y=120),
                    box("(page 146)", y=140),
                ],
            }
        ],
    }
    assert section_scope(d, 20) is None
    d["pages"] = [{"page": 10, "boxes": [box("Company financial statements")]}]
    assert section_scope(d, 20) == "company"


def test_joined_ocr_legal_name_and_number_keep_exact_entity_matching():
    d = document()
    d["pages"][0]["boxes"] = [
        box("Example TradingLimited", y=40),
        box("CompanyNumber00140269", 400, y=40),
        box("Report and Accounts 2026", y=160),
    ]
    assert bind(d)["verified"]
    d["pages"][0]["boxes"][1]["text"] = "CompanyNumber99999999"
    assert not bind(d)["verified"]


@pytest.mark.asyncio
async def test_real_allica_retry_corrects_source_date_without_assuming_expected_period(monkeypatch):
    import json
    from pathlib import Path

    fixture = json.loads(
        (Path(__file__).parent / "fixtures/allica_identity_ratios.json").read_text()
    )
    original = {**fixture["original"]}
    original.pop("registry_binding")
    retry_calls = []
    path = Path("allica.pdf")

    def refine(pdf, checked, pages):
        assert pdf == path
        assert checked["identity"]["contradictions"] == ["different_statement_period"]
        assert checked["registry_binding"] == {
            "source": "companies_house_filing_history",
            "company_number": "07706156",
            "period": "2024-12-31",
        }
        retry_calls.append(pages)
        return {**checked, "pages": fixture["refined_pages"]}

    monkeypatch.setattr(filing_reader, "refine_note_pages", refine)
    doc = await verify_filing_identity(
        path, original, "ALLICA BANK LIMITED", "07706156", "2024-12-31"
    )
    assert doc["identity"]["verified"]
    assert retry_calls == [[1, 2, 3, 82]]
    assert "identity" not in original and "registry_binding" not in original
    verified = await verify_filing_identity(
        path, doc, "ALLICA BANK LIMITED", "07706156", "2024-12-31"
    )
    assert verified["identity"] == doc["identity"]
    assert retry_calls == [[1, 2, 3, 82]]
    assert not bind_document(doc, "ALLICA BANK LIMITED", "07706156", "2023-12-31")["identity"][
        "verified"
    ]
    assert not bind_document(doc, "OTHER BANK LIMITED", "07706156", "2024-12-31")["identity"][
        "verified"
    ]


def test_other_registration_types_do_not_veto_company_identity():
    d = document()
    d["pages"].append(
        {
            "page": 4,
            "boxes": [
                box(
                    "Regulated by the Financial Conduct Authority under registration number 740551"
                ),
                box("Registered Charity Number: 1003859", y=130),
                box("VAT registration number 12345678", y=170),
            ],
        }
    )
    identity = bind(d)
    assert identity["verified"]
    assert identity["evidence"]["source_numbers"] == ["00140269"]


def test_genuine_company_number_conflict_is_still_rejected():
    d = document()
    d["pages"].append({"page": 4, "boxes": [box("Company registration number 99999999")]})
    assert "different_registration_number" in bind(d)["contradictions"]


def test_peer_title_scan_requires_full_page_scope_and_falls_back_for_missing_scope():
    statements = {
        11: "Consolidated income statement",
        12: "Consolidated balance sheet",
        24: "Company balance sheet",
    }
    for company_in_band in (True, False):
        pages = {}
        broad = []

        def read(index, headers_only=False):
            values = [box(statements.get(index, "Ordinary report text"))]
            if headers_only:
                broad.append(index)
            else:
                pages[index] = values
            return values

        def narrow(index):
            return (
                [box("Ordinary report text")]
                if index == 24 and not company_in_band
                else [box(statements.get(index, "Ordinary report text"))]
            )

        result = discover(pages, read, 30, peer_headers=narrow)
        assert result["targets"] == set(statements)
        assert result["peer_title_scan"] == company_in_band
        assert bool(broad) != company_in_band
        assert all(i in pages for i in statements)


@pytest.mark.parametrize(
    "title",
    [
        "Statement of financial position as at 31 December 2025",
        "Statement of cash flows for the year ended 31 December 2025",
        "Statement of changes in equity for the year ended 31.December 2025",
        "Statement of profit or loss and other comprehensive income for the .",
        "Company balance sheet as at 2025-12-31",
        "Consolidated income statement for the period ended 30/06/2025",
    ],
)
def test_reporting_date_suffixes_locate_statements_without_changing_scope(title):
    assert title_kind(title) == "statement"
    assert not heading_matches(
        "Company balance sheet", "Consolidated balance sheet as at 31 December 2025"
    )


@pytest.mark.parametrize(
    "title",
    [
        "Statement of financial position as at an assumed date",
        "Statement of financial position as at 31 February 2025",
        "Statement of cash flows for the year ended 31 December 2025 is included below",
        "Refer to the company balance sheet as at 31 December 2025",
    ],
)
def test_prose_and_invalid_date_suffixes_are_not_statement_headings(title):
    assert title_kind(title) is None


def test_dated_contents_destinations_do_not_trigger_whole_document_fallback():
    # Same layout pattern as the Hiscox failure, with a one-page cover offset.
    sources = {i: [box("Ordinary report text")] for i in range(85)}
    titles = [
        "Statement of profit or loss and other comprehensive income",
        "Statement of financial position",
        "Statement of changes in equity",
        "Statement of cash flows",
    ]
    sources[1] = [box("Contents")]
    for i, title in enumerate(titles):
        sources[1] += [box(title, 40, 100 + i * 30, 330), box(str(21 + i), 450, 100 + i * 30, 25)]
        suffix = " as at 31 December 2025" if i == 1 else " for the year ended 31 December 2025"
        sources[21 + i] = [box(title + suffix, width=650)]
    pages, header_calls = {}, []

    def read(i, headers_only=False):
        if headers_only:
            header_calls.append(i)
        else:
            pages[i] = sources[i]
        return sources[i]

    result = discover(pages, read, 85)
    assert result["targets"] == {21, 22, 23, 24}
    assert not header_calls and not result["fallback_header_pages"]
    assert len(pages) <= 15


def test_dated_heading_still_requires_matching_source_period():
    d = document()
    d["pages"][1]["boxes"][0]["text"] = "Company income statement for the year ended 31 March 2026"
    assert bind(d)["verified"]
    assert not bind(d, "2025-03-31")["verified"]


@pytest.mark.parametrize("range_text", ["14 to 20", "14-20", "14–20"])
def test_contents_page_ranges_retain_auditor_and_note_destinations(range_text):
    source = {
        "page_count": 85,
        "pages": [
            {
                "page": 2,
                "boxes": [
                    box("Contents"),
                    box("Independent auditors report", 40, 100),
                    box(range_text, 450, 100, 80),
                    box("Notes to the financial statements", 40, 130),
                    box("25 to 84", 450, 130, 80),
                ],
            }
        ],
    }
    entries = contents_entries(source)
    assert [e["printed_page"] for e in entries] == [14, 25]
    assert entries[1]["kind"] == "notes"
    source["pages"][0]["boxes"][2]["text"] = "20 to 14"
    assert len(contents_entries(source)) == 1


@pytest.mark.parametrize(
    "extra_boxes",
    [
        pytest.param(
            [box("Profit and loss account", y=800), box("Approved on 13 October 2026", y=900)],
            id="equity-label-and-approval",
        ),
        pytest.param(
            [box("Approved by the Board on 26 May 2026", 600, 100, 300)],
            id="adjacent-approval-column",
        ),
        pytest.param([box("Approved on 20/05/2026", 600, 100, 300)], id="numeric-approval-date"),
    ],
)
def test_approval_dates_do_not_override_statement_period(extra_boxes):
    d = document()
    d["pages"][1]["boxes"].extend(deepcopy(extra_boxes))
    assert bind(d)["verified"]
