import pytest
from fixture_documents import cell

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
    assert not codes and "operating geography" in reason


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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "candidate,expected",
    [
        ("The company provides property insurance for commercial customers in the UK.", True),
        ("The company provides life insurance for commercial customers in the UK.", False),
        ("The company purchases property insurance for its commercial business in the UK.", False),
        ("Business model: the company provides property insurance in the UK.", False),
        (
            "The company does not provide property insurance for commercial customers in the UK.",
            False,
        ),
        ("The group provides property insurance for commercial customers in the UK.", False),
        ("Our employees purchase property insurance for their households in the UK.", False),
        (
            "The company previously provided property insurance for commercial customers in the UK.",
            False,
        ),
        ("The company provides property insurance for individuals in the UK.", False),
    ],
)
async def test_insurer_overlap_uses_risk_classes_and_policyholders(
    monkeypatch, candidate, expected
):
    async def model(schema, prompt, **kwargs):
        code = (
            "property_insurance"
            if "Assess only product" in prompt
            else "commercial_policyholders"
            if "Assess only customer" in prompt
            else "uk"
        )
        return schema(code=code, subject=1, candidate=1)

    monkeypatch.setattr(peers, "ask_model", model)
    criteria = []
    result, reason = await peers.validate_business_overlap(
        filing(
            "11111111",
            "The company underwrites property insurance for small businesses in the UK.",
            "insurance_activity",
        ),
        "11111111",
        filing("22222222", candidate, "insurance_activity"),
        "22222222",
        sector="insurance_carrier",
        criteria=criteria,
    )
    assert bool(result) == expected
    assert "retail merchandise" not in reason
    if expected:
        assert result == ["property_insurance", "commercial_policyholders", "uk"]
        assert all(c.subject and c.candidate and c.status == "supported" for c in criteria)


def test_insurer_passage_budget_preserves_customer_and_geography_evidence():
    from agent_ui.insurer_overlap import insurer_cues, retain_insurer_passages

    records = [
        {"page": i + 1, "text": f"Product {i}: the company underwrites property insurance."}
        for i in range(20)
    ]
    records += [
        {"page": 30, "text": "The company insures churches."},
        {"page": 31, "text": "All insurance business is written in the United Kingdom."},
    ]
    records += [
        {"page": 32 + i, "text": f"Example {i} provides insurance for churches."} for i in range(20)
    ]
    commercial = {"page": 52, "text": "The insurer provides insurance for office-based businesses."}
    personal = {
        "page": 53,
        "text": "The insurer provides insurance for individuals and their families.",
    }
    records += [commercial, personal]
    selected = retain_insurer_passages(records)
    assert len(selected) <= 16
    assert all(record in selected for record in [records[20], records[21], commercial, personal])
    assert not insurer_cues(
        "He has over 30 years of experience in the faith sector of the insurance industry.",
        {"charitable_policyholders"},
    )


@pytest.mark.asyncio
async def test_insurer_product_match_does_not_override_missing_shared_policyholders(monkeypatch):
    from pydantic import ValidationError

    async def model(schema, prompt, **kwargs):
        choices = schema.model_json_schema()["properties"]["code"]["enum"]
        assert "" in choices
        with pytest.raises(ValidationError):
            schema(code="invented_code", subject=1, candidate=1)
        with pytest.raises(ValidationError):
            schema(code=choices[1], subject=999, candidate=1)
        return schema(code=choices[1], subject=1, candidate=1)

    monkeypatch.setattr(peers, "ask_model", model)
    criteria = []
    codes, _ = await peers.validate_business_overlap(
        filing(
            "11111111",
            "The company provides property insurance for small businesses in the UK.",
            "insurance_activity",
        ),
        "11111111",
        filing(
            "22222222",
            "The company provides property insurance for churches in the UK.",
            "insurance_activity",
        ),
        "22222222",
        sector="insurance_carrier",
        criteria=criteria,
    )
    assert not codes
    assert [c.status for c in criteria] == ["supported", "unestablished", "supported"]


@pytest.mark.parametrize(
    "text,code",
    [
        pytest.param(
            "During a career in banking John served on UK payment scheme company boards.",
            "uk",
            id="biography",
        ),
        pytest.param(
            "Independent Auditors Temple Quay Bristol United Kingdom Registered and Head Office Gloucester.",
            "uk",
            id="address",
        ),
        pytest.param(
            "The company is incorporated and domiciled in the United Kingdom.",
            "uk",
            id="incorporation",
        ),
        pytest.param("A map of the United Kingdom is shown below.", "uk", id="map"),
        pytest.param(
            "We provide life changing Companies Outstanding and World Class accreditations, alongside further national, international and diversity awards.",
            "international",
            id="awards",
        ),
        pytest.param(
            "For this company, our operations reduce waste through our global network of green teams.",
            "international",
            id="sustainability",
        ),
    ],
)
def test_insurer_geography_excludes_biographies_addresses_and_incorporation(text, code):
    from agent_ui.insurer_overlap import insurer_cues

    assert code not in insurer_cues(text, {code})
    assert "uk" in insurer_cues("The company writes insurance business in the UK.", {"uk"})


@pytest.mark.parametrize(
    "text, expected",
    [
        ("We retail food to individual consumers in the UK.", {"uk"}),
        ("We operate retail stores internationally.", {"international"}),
        ("The company operates stores across the United Kingdom.", {"uk"}),
        (
            "The principal activity of the company is that of discount retailer, based in the UK.",
            {"uk"},
        ),
        ("We sell goods made by UK suppliers.", set()),
        ("We provide services compliant with British standards.", set()),
        ("The company was incorporated in the UK and has a registered office here.", set()),
        ("We previously operated stores in the UK.", set()),
        ("We collaborate with global certification bodies to meet international standards.", set()),
    ],
)
def test_geography_requires_operating_evidence(text, expected):
    from agent_ui.filing_peers import operating_geographies

    assert operating_geographies(text) == expected


@pytest.mark.asyncio
async def test_filed_geography_reaches_overlap_after_activity_cap(monkeypatch):
    import json
    from pathlib import Path

    from agent_ui.filing_peers import operating_geographies

    fixture = json.loads((Path(__file__).parent / "fixtures/retail_geography.json").read_text())
    assert operating_geographies(fixture["irrelevant"]) == set()
    data = []
    for number, key, page in [("11111111", "subject", 92), ("22222222", "candidate", 2)]:
        item = filing(number, "We retail food to individual consumers.", "activity")
        item["filings"][0]["business_passages"].extend(
            [{"page": i + 1, "kind": "activity", "text": fixture["irrelevant"]} for i in range(12)]
        )
        item["filings"][0]["business_passages"].append(
            {"page": page, "kind": "operating_geography", "text": fixture[key]}
        )
        data.append(item)

    async def choose(schema, prompt, **kwargs):
        if "Assess only operating geography" in prompt:
            assert fixture["irrelevant"] not in prompt
            assert "UK" in prompt
            return schema(code="uk", subject=1, candidate=1)
        # Other criteria are independently validated; this test isolates geography.
        return schema(code="", subject=0, candidate=0)

    monkeypatch.setattr(peers, "ask_model", choose)
    criteria = []
    await peers.validate_business_overlap(
        data[0], "11111111", data[1], "22222222", criteria=criteria
    )
    geography = next(c for c in criteria if c.criterion == "operating geography")
    assert geography.status == "supported"
    assert (
        geography.subject.text == fixture["subject"] and geography.subject.url.fragment == "page=92"
    )
    assert (
        geography.candidate.text == fixture["candidate"]
        and geography.candidate.url.fragment == "page=2"
    )
