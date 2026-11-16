import pytest
from test_table_interpretation import cell

from agent_ui import nonbank_peers as peers
from agent_ui.document_context import statement_dates


def test_period_headers_bind_day_and_year_within_column():
    boxes = [
        cell("Statement of Financial Position", 20, 20, 190),
        cell("29March", 300, 100, 90),
        cell("30 March", 470, 99, 90),
        cell("2025", 335, 121),
        cell("2024", 505, 120),
    ]
    document = {"statement_pages": [1], "pages": [{"page": 1, "boxes": boxes}]}
    assert statement_dates(document)[0]["latest_header_date"] == "2025-03-29"


def filing(number, text, kind="peers"):
    return {
        "filings": [
            {
                "document_identity": {
                    "company_number": number,
                    "period": "2025-03-31",
                    "verified": True,
                },
                "period": "2025-03-31",
                "url": "https://example.com/filing",
                "business_passages": [{"page": 8, "kind": kind, "text": text}],
            }
        ]
    }


@pytest.mark.asyncio
async def test_filing_proposals_require_exact_quote_and_unique_registry_identity(monkeypatch):
    quote = "Our competitors include Example Bakery Limited."

    async def model(schema, prompt):
        return schema(
            peers=[
                {"name": n, "quote": q, "source_id": "filing_11111111_peers_0"}
                for n, q in [
                    ("Example Bakery Limited", quote),
                    ("Invented", "Our competitors include Invented."),
                ]
            ]
        )

    async def registry(tool, args):
        if tool == "resolve_company":
            assert args["identifier_or_name"] == "Example Bakery Limited"
            return {
                "candidates": [{"title": "Example Bakery Limited", "company_number": "22222222"}]
            }
        return {
            "items": [
                {
                    "company_number": "22222222",
                    "company_name": "Example Bakery Limited",
                    "sic_codes": ["47240"],
                }
            ]
        }

    monkeypatch.setattr(peers, "ask_model", model)
    result = await peers.discover_filing_peers(
        {"company_number": "11111111", "profile": {"sic_codes": ["47240"]}},
        filing("11111111", quote),
        registry,
    )
    (lead,) = result.candidates
    assert lead.status == "shortlisted" and lead.discovery_evidence.quote == quote
    assert str(result.discovery_sources[0].url).endswith("#page=8")


@pytest.mark.asyncio
async def test_overlap_rejects_joint_claim_with_missing_peer_evidence(monkeypatch):
    quote = "We retail baked goods to individual consumers in the UK."

    async def model(schema, prompt, *, max_output_tokens):
        assert quote in prompt
        code = (
            "retail_goods"
            if "Assess only product" in prompt
            else "individuals"
            if "Assess only customer" in prompt
            else "uk"
        )
        return schema(code=code, subject=1, candidate=1)

    monkeypatch.setattr(peers, "ask_model", model)

    async def check(peer_quote):
        return await peers.validate_business_overlap(
            filing("11111111", quote, "activity"),
            "11111111",
            filing("22222222", peer_quote, "activity"),
            "22222222",
        )

    assert (await check(quote))[0] == ["retail_goods", "individuals", "uk"]
    assert not (await check("We wholesale machinery to German businesses."))[0]


@pytest.mark.parametrize("title_year, verified", [("2026", True), ("2025", False)])
def test_second_leaf_report_title_binds_period_and_dotted_company_suffix(title_year, verified):
    from agent_ui.document_context import bind_document

    document = {
        "pages": [
            {
                "page": 1,
                "boxes": [
                    cell("Example Stores PLC", 10, 10),
                    cell("Registered number: 12345678", 10, 80),
                ],
            },
            {
                "page": 2,
                "boxes": [
                    cell("Annual report and accounts", 10, 10),
                    cell("for the 53 week period ended 31 January " + title_year, 10, 80),
                ],
            },
        ]
    }
    identity = bind_document(document, "Example Stores P.L.C.", "12345678", "2026-01-31")[
        "identity"
    ]
    assert identity["verified"] is verified


@pytest.mark.asyncio
async def test_sentence_selection_is_checked_against_each_company(monkeypatch):
    subject = filing("11111111", "We retail food to individual consumers in the UK.", "activity")
    candidate = filing(
        "22222222", "We retail food to individual consumers. UK sales were discussed.", "activity"
    )

    async def model(schema, prompt, **kwargs):
        code = (
            "retail_goods"
            if "Assess only product" in prompt
            else "individuals"
            if "Assess only customer" in prompt
            else "uk"
        )
        return schema(code=code, subject=1, candidate=2 if code == "uk" else 1)

    monkeypatch.setattr(peers, "ask_model", model)
    criteria = []
    codes, reason = await peers.validate_business_overlap(
        subject, "11111111", candidate, "22222222", criteria=criteria
    )
    assert [row.status for row in criteria] == ["supported", "supported", "unestablished"]
    assert criteria[0].candidate.url.fragment == "page=8"
    assert not codes and "operating geography match" in reason


@pytest.mark.asyncio
async def test_absent_shared_customer_evidence_skips_model(monkeypatch):
    async def model(*args, **kwargs):
        assert "Assess only customer" not in args[1]
        return args[0](code="", subject=0, candidate=0)

    monkeypatch.setattr(peers, "ask_model", model)
    codes, reason = await peers.validate_business_overlap(
        filing("11111111", "We manufacture pies for individual consumers in the UK.", "activity"),
        "11111111",
        filing("22222222", "We manufacture pies for major UK supermarkets.", "activity"),
        "22222222",
    )
    assert not codes and "customer segment" in reason


@pytest.mark.asyncio
async def test_generic_store_operations_cannot_validate_product_overlap(monkeypatch):
    async def model(schema, prompt, **kwargs):
        code = (
            "retail_goods"
            if "Assess only product" in prompt
            else "individuals"
            if "Assess only customer" in prompt
            else "uk"
        )
        return schema(code=code, subject=1, candidate=1)

    monkeypatch.setattr(peers, "ask_model", model)
    rows = []
    codes, reason = await peers.validate_business_overlap(
        filing("11111111", "We open stores for individual consumers in the UK.", "activity"),
        "11111111",
        filing("22222222", "We retail food for individual consumers in the UK.", "activity"),
        "22222222",
        criteria=rows,
    )
    assert not codes and "merchandise category" in reason
    assert [row.status for row in rows] == ["unestablished", "supported", "supported"]
    from agent_ui.peer_discovery import render_discovery

    lines = render_discovery(
        {
            "filing_discovery": True,
            "candidates": [
                {
                    "name": "Retail peer",
                    "status": "excluded",
                    "reasons": [reason],
                    "criteria": [r.model_dump(mode="json") for r in rows],
                }
            ],
        }
    )
    assert any("Product (unestablished)" in line for line in lines)
    assert any("Candidate:" in line and "#page=8" in line for line in lines)


@pytest.mark.parametrize(
    "passage",
    [
        "For remuneration, our competitors include Example Bakery Limited.",
        "Our supplier says that our competitors include Example Bakery Limited.",
        "Our former competitors included Example Bakery Limited.",
    ],
)
def test_named_peer_shortcut_excludes_nonoperating_relationships(passage):
    assert not peers.explicit_operating_peer("Example Bakery Limited", passage, passage)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "other, passes",
    [
        ("Our stores offer groceries across the UK.", True),
        ("Our director brings grocery retail experience.", False),
        ("We sell clothing in our stores.", False),
    ],
)
async def test_second_product_search_requires_two_filing_citations(monkeypatch, other, passes):
    async def model(schema, prompt, **kwargs):
        code = (
            "retail_goods"
            if "Assess only product" in prompt
            else "individuals"
            if "Assess only customer" in prompt
            else "uk"
        )
        return schema(code=code, subject=1, candidate=1)

    monkeypatch.setattr(peers, "ask_model", model)
    sides = []
    for n, text in [("11111111", "We sell food through our stores."), ("22222222", other)]:
        data = filing(n, "We open stores for individual consumers in the UK.", "activity")
        data["filings"][0]["business_passages"].append(
            {"kind": "merchandise", "page": 27, "text": text}
        )
        sides.append(data)
    criteria = []
    codes, _ = await peers.validate_business_overlap(
        sides[0], "11111111", sides[1], "22222222", criteria=criteria
    )
    assert bool(codes) is passes
    if passes:
        assert criteria[0].subject.text == "We sell food through our stores."
        assert criteria[0].candidate.url.fragment == "page=27"
        assert criteria[0].candidate.text == other


def test_merchandise_in_operating_range_excludes_biographical_mentions():
    from agent_ui.filing_peers import merchandise_categories

    assert merchandise_categories(
        "We improved space allocation in key categories like cleaning, health & beauty, and food."
    ) == {"beauty", "food"}
    assert not merchandise_categories(
        "The director's grocery retail experience includes previous employment at a food retailer."
    )
