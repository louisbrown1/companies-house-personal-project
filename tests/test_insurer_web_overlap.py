import re

import pytest

from agent_ui import insurer_web_overlap as web
from agent_ui.insurer_overlap import INSURER_CUSTOMERS, insurer_cues
from agent_ui.pillar3 import publisher_identity

NAME = "EXAMPLE INSURANCE OFFICE PUBLIC LIMITED COMPANY"
NUMBER = "00024869"
URL = "https://exampleinsurance.com/products/"
FOOTER = (
    "<footer>Example Insurance Office plc (EIO) Reg. No. 24869. Registered in England.</footer>"
)
PRODUCT = (
    "<p>Specialist insurance for office-based businesses across a wide variety of sectors.</p>"
)


def test_abbreviated_footer_binds_full_legal_name_and_unpadded_registration():
    assert publisher_identity(FOOTER, NAME, NUMBER)
    assert publisher_identity(FOOTER.replace("plc", "public limited company"), NAME, NUMBER)
    assert not publisher_identity(FOOTER, NAME, "00006369")
    assert not publisher_identity(FOOTER, "OTHER INSURANCE OFFICE PLC", NUMBER)
    assert not publisher_identity(FOOTER.replace("Reg. No.", "Firm Reference Number"), NAME, NUMBER)
    assert not publisher_identity(FOOTER.replace("plc (EIO)", "Brokers plc"), NAME, NUMBER)


def test_product_page_retains_customer_sentence_not_navigation_or_footer():
    markup = "<nav>Personal insurance for households in the UK.</nav>" + PRODUCT + FOOTER
    rows = web.page_evidence(markup, URL, NAME, NUMBER)
    assert [r.text for r in rows] == [
        "Specialist insurance for office-based businesses across a wide variety of sectors."
    ]
    assert str(rows[0].url) == URL and rows[0].retrieved_at
    assert insurer_cues(rows[0].text, {"commercial_policyholders"}) == {"commercial_policyholders"}


@pytest.mark.parametrize(
    "markup",
    [
        PRODUCT,
        PRODUCT + FOOTER.replace("24869", "6369"),
        "<p>The group provides commercial insurance in the UK.</p>" + FOOTER,
        PRODUCT + "<p>Underwritten by Other Insurer plc.</p>" + FOOTER,
        "<p>Our director worked in the UK commercial insurance market.</p>" + FOOTER,
    ],
)
def test_unbound_group_outsourced_and_biography_evidence_rejected(markup):
    assert web.page_evidence(markup, URL, NAME, NUMBER) == []


def test_policyholder_description_and_operating_geography_are_distinct():
    text = "Example Insurance is a specialist insurer of church, residential property owners, commercial and household risks and offers its products to churches, charities, other voluntary groups and individuals and their families."
    rows = web.page_evidence("<p>" + text + "</p>" + FOOTER, URL, NAME, NUMBER)
    assert rows and "personal_policyholders" in insurer_cues(rows[0].text, INSURER_CUSTOMERS)
    assert not any("United Kingdom" in r.text for r in rows)
    assert not re.search(
        web.INSURER_CUES["personal_policyholders"],
        "We tailor insurance to your individual needs.",
    )
    geo = "Example Insurance is the largest insurer of churches and property in the UK."
    assert "uk" in insurer_cues(geo, {"uk"})


def test_observed_links_prioritise_commercial_products_and_exclude_external_or_quote_pages():
    markup = """<a href='/about/'>About</a><a href='/specialisms/office-professions-insurance/'>Office Professions</a><a href='https://other.com/commercial/'>Commercial</a><a href='/get-quote/'>Quote</a><a href='/commercial.pdf'>Commercial</a>"""
    assert web.overlap_links(markup, URL, NAME) == [
        "https://exampleinsurance.com/specialisms/office-professions-insurance/",
        "https://exampleinsurance.com/about/",
    ]


@pytest.mark.asyncio
async def test_retrieval_preserves_completed_pages_and_obeys_six_page_cap(monkeypatch):
    from agent_ui import browser_research

    monkeypatch.setattr(browser_research, "issuer_seeds", lambda *a: [URL])
    calls = []

    async def fetch(client, url, host):
        calls.append(url)
        if len(calls) == 2:
            raise ValueError("blocked")
        links = "".join(f'<a href="/about/{i}">About {i}</a>' for i in range(20))
        return (PRODUCT + FOOTER + links).encode(), url

    monkeypatch.setattr(web, "fetch_public", fetch)
    result = await web.collect_website_overlap(NAME, NUMBER, {})
    assert len(calls) == 6 and len(result.visited) == 6
    assert result.sources and result.gaps
    assert len({r.text for r in result.sources}) == len(result.sources)


def test_real_issuer_pages_establish_ecclesiastical_commercial_customers_and_methodist_uk():
    import gzip
    import json
    from pathlib import Path

    cases = json.loads(
        gzip.decompress(
            (Path(__file__).parent / "fixtures/insurer_issuer_overlap.json.gz").read_bytes()
        )
    )
    for case in cases:
        rows = web.page_evidence(case["html"], case["url"], case["name"], case["number"])
        assert rows
        if case["number"] == "00024869":
            assert any(
                "Specialist insurance for office-based businesses across a wide variety of sectors."
                == r.text
                for r in rows
            )
        else:
            assert any(
                "largest insurer of Methodist Churches and property in the UK" in r.text
                for r in rows
            )
        assert not web.page_evidence(case["html"], case["url"], case["name"], "99999999")


@pytest.mark.asyncio
async def test_gap_retry_preserves_revalidated_successes_but_rejects_fabricated_citations(
    monkeypatch,
):
    from agent_ui import nonbank_peers
    from agent_ui.peer_discovery_models import PageSource

    def filing(number, text):
        return {
            "filings": [
                {
                    "document_identity": {
                        "verified": True,
                        "company_number": number,
                        "period": "2025-12-31",
                    },
                    "period": "2025-12-31",
                    "url": "https://example.com/accounts",
                    "business_passages": [{"page": 4, "kind": "insurance_activity", "text": text}],
                }
            ]
        }

    a = "The company provides property insurance for small businesses in the UK."
    b = "The company provides property insurance in the UK."
    calls = []

    async def model(schema, prompt, **kwargs):
        calls.append(prompt)
        code = schema.model_json_schema()["properties"]["code"]["enum"][1]
        return schema(code=code, subject=1, candidate=1)

    monkeypatch.setattr(nonbank_peers, "ask_model", model)
    source = PageSource(
        source_id="web",
        url=URL,
        text="Insurance for office-based businesses across a wide variety of sectors.",
        kind="page_content",
        retrieved_at="2026-11-22T00:00:00Z",
    )
    # Establish the initial assessment, then supplement/retry its validated results.
    criteria = []
    codes, _ = await nonbank_peers.validate_business_overlap(
        filing("11111111", a),
        "11111111",
        filing(NUMBER, b),
        NUMBER,
        sector="insurance_carrier",
        candidate_sources=[source],
        criteria=criteria,
    )
    assert codes == ["property_insurance", "commercial_policyholders", "uk"]
    assert len(calls) == 3
    assert str(criteria[1].candidate.url) == URL
    assert "current activity at retrieval" in criteria[1].explanation
    previous = [criteria[0], criteria[2]]
    for tamper in (False, True):
        if tamper:
            previous[0].candidate.text = "Invented property insurance statement."
        criteria = []
        calls.clear()
        result, _ = await nonbank_peers.validate_business_overlap(
            filing("11111111", a),
            "11111111",
            filing(NUMBER, b),
            NUMBER,
            sector="insurance_carrier",
            criteria=criteria,
            candidate_sources=[source],
            prior_criteria=previous,
        )
        assert result == ["property_insurance", "commercial_policyholders", "uk"]
        assert len(calls) == (2 if tamper else 1)
        assert criteria[2] == previous[1]
        if tamper:
            assert criteria[0].candidate.text == b
