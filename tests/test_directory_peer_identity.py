import pytest

from agent_ui import peer_directory, peer_discovery
from agent_ui.peer_discovery_models import DiscoveryAudit, ProfileDraft
from agent_ui.pillar3 import publisher_identity


@pytest.mark.parametrize("legal_link", [False, True], ids=["product-page", "legal-page"])
@pytest.mark.asyncio
async def test_directory_preserves_candidate_declaration_before_compaction(monkeypatch, legal_link):
    home = "https://www.bankofscotland.co.uk/"
    legal = home + "legal"
    declaration = "Bank of Scotland plc. Registered in Scotland No. SC327000."
    body = "Product information. " * 300 + declaration + " Further information." * 300
    landing = f'<a href="{legal}">Legal information</a>'
    fetched = []

    async def fetch(client, url, host):
        fetched.append(url)
        return ((landing if legal_link and url != legal else body).encode(), url)

    monkeypatch.setattr(peer_directory, "fetch_public", fetch)
    web = peer_discovery.TavilyResearch(None, DiscoveryAudit())
    web.identity_number = "09740322"
    pages = await peer_directory.issuer_sources(
        web, "Bank of Scotland", [home + "bankaccounts"], "BANK OF SCOTLAND PLC", "SC327000"
    )
    profile = peer_discovery.validated_profile(
        ProfileDraft(facets=[]), "BANK OF SCOTLAND PLC", "SC327000", pages
    )
    quote = profile.identity_quotes[0]
    source = next(p for p in profile.sources if p.source_id == quote.source_id)
    assert quote.quote == declaration.rstrip(".")
    assert quote.quote in source.text and len(source.text) <= 6000
    assert (legal in fetched) == legal_link
    assert str(source.url) == (legal if legal_link else home + "bankaccounts")


@pytest.mark.parametrize(
    "text",
    [
        "Bank of Scotland plc. Bank of Scotland Nominees Limited. Registered in Scotland No. SC327000.",
        "Bank of Scotland plc. Financial Services Register No. SC327000.",
        "Bank of Scotland plc. Registered in Scotland No. 00327000.",
    ],
)
def test_candidate_number_must_belong_to_the_named_issuer(text):
    assert not publisher_identity(text, "BANK OF SCOTLAND PLC", "SC327000")


@pytest.mark.parametrize("verified", [True, False])
@pytest.mark.asyncio
async def test_directory_retries_exact_registry_candidate_and_requires_issuer_proof(
    monkeypatch, verified
):
    audit = DiscoveryAudit()
    web = peer_discovery.TavilyResearch(None, audit)
    audit.subject = peer_discovery.validated_profile(
        ProfileDraft(facets=[]),
        "Subject Bank",
        "12345678",
        [
            web.source(
                "https://subject.example/", "Subject Bank Company Number 12345678", "page_content"
            )
        ],
    )
    url = "https://www.bankofscotland.co.uk/"
    name, number = "BANK OF SCOTLAND PLC", "SC327000"
    directory = web.source(
        peer_directory.DIRECTORY, "Personal account switching: Bank of Scotland", "page_content"
    )
    lead = peer_discovery.grounded_candidate("Bank of Scotland", directory.source_id, [directory])
    calls = []

    async def registry(tool, args):
        calls.append(tool)
        if tool == "resolve_company":
            return {
                "candidates": [
                    {"title": name, "company_number": number},
                    {"title": "BANK OF SCOTLAND NOMINEES LIMITED", "company_number": "SC012345"},
                ]
            }
        assert args == {"company_number": number}
        return {"company_name": name, "company_number": number, "company_status": "active"}

    async def unavailable(*args):
        return []

    async def lookup(candidate, crn):
        assert (candidate, crn) == (name, number)
        entity = name if verified else "Example Bank PLC"
        return [web.source(url, f"{entity}. Registered in Scotland No. {number}.", "page_content")]

    async def profile(web, name, number, pages, *args):
        return peer_discovery.validated_profile(ProfileDraft(facets=[]), name, number, pages)

    monkeypatch.setattr(peer_directory, "issuer_sources", unavailable)
    monkeypatch.setattr(web, "issuer_pages", lookup)
    monkeypatch.setattr(peer_discovery, "complete_profile", profile)
    await peer_discovery.verify_proposals(
        [lead],
        [directory],
        {"Bank of Scotland": [url]},
        web=web,
        audit=audit,
        registry_tool=registry,
        aliases=set(),
        brand="subject",
        seen={"12345678"},
        guidance="",
        sector="bank",
    )
    (decision,) = audit.candidates
    # With no business facets, even a verified legal entity cannot become a financial peer.
    assert decision.status == "excluded"
    assert ("company_profile" in calls) == verified
    assert decision.company_number == (number if verified else None)


def test_trading_name_can_precede_parenthesised_registered_number():
    text = "Starling Bank Limited (trading as Starling) is registered in England and Wales (No. 09092149)."
    assert publisher_identity(text, "STARLING BANK LIMITED", "09092149")
    assert not publisher_identity(text, "STARLING BANK LIMITED", "SC327000")
