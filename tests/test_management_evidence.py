from types import SimpleNamespace

import httpx
import pytest
from fixture_credit import assessment, bm_evidence
from fixture_credit import management_pack as pack

from agent_ui.browser_research import (
    BrowserDiscovery,
    BrowserPage,
    discovery_queries,
    shortlist_links,
)
from agent_ui.management_evidence import management_web_rows, registry_rows


def test_management_merge_preserves_financial_reviews_and_resets_changed_evidence():
    from agent_ui.management_evidence import merge_management_rows

    existing = {
        "rows": [{"id": "financial", "metric": "cash"}],
        "reviews": {"financial": {"status": "corrected", "corrected_value": "20"}},
        "revision": 3,
        "draft": {"text": "old"},
        "facility": {"campari_reviews": {"character": {"reviewed": True}}},
    }
    new = registry_rows(pack())
    merged = merge_management_rows(existing, new)
    assert merged["reviews"] == existing["reviews"] and merged["revision"] == 4
    assert (
        merged["draft"] is None
        and not merged["facility"]["campari_reviews"]["character"]["reviewed"]
    )
    assert existing["draft"] == {"text": "old"}
    assert merge_management_rows(merged, new) == merged
    merged["reviews"][new[0]["id"]] = {"status": "confirmed"}
    changed = [{**new[0], "excerpt": "Changed registry statement"}]
    assert new[0]["id"] not in merge_management_rows(merged, changed)["reviews"]


def test_reviewed_website_roles_remain_separate_from_borrower_directors():
    rows = (
        bm_evidence()
        + registry_rows(pack())
        + [
            {
                "id": "website",
                "kind": "research",
                "metric": "management_background",
                "scope": "scope unconfirmed",
                "period": "2026-11-21",
                "url": "https://example.com/board",
                "excerpt": "Alex Smith — Group Chief Executive",
            }
        ]
    )
    result = assessment(rows)
    assert result.recommendation == "Defer pending information"
    assert "corporate/group experience are distinguished" in result.campari.character.conclusion
    web = next(e for e in result.campari.character.evidence if e.evidence_id == "website")
    assert web.scope == "scope unconfirmed" and "borrower appointments unverified" in web.summary


def test_registry_filters_private_details_and_resigned_officers_and_reports_truncation():
    rows = registry_rows(pack())
    assert len(rows) == 2
    assert "2020-01-01" in rows[0]["excerpt"]
    assert "Private detail" not in str(rows) and "1960" not in str(rows)
    assert "Collection complete" in rows[-1]["excerpt"]
    partial = pack()
    partial["officers"]["total_results"] = 10
    assert "may be incomplete" in registry_rows(partial)[-1]["excerpt"]


def test_registry_facts_inform_character_without_approving_management():
    rows = bm_evidence() + registry_rows(pack())
    result = assessment(rows)
    assert any(
        "Registered officer" in e.summary
        for e in result.campari.character.character_coverage.evidenced
    )
    assert result.campari.character.status == "insufficient_evidence"
    assert result.recommendation == "Defer pending information"
    assert not assessment(rows, reviews={}).campari.character.evidence


@pytest.mark.asyncio
async def test_targeted_research_deduplicates_and_never_promotes_snippets():
    class Research:
        calls = 0

        async def search(self, query, pages):
            self.calls += 1
            assert "EXAMPLE" in query or "leadership" in query
            return [
                SimpleNamespace(
                    url="https://example.com/board",
                    text="Group CEO biography",
                    kind="page_content",
                    retrieved_at="2026-11-20",
                ),
                SimpleNamespace(
                    url="https://example.com/snippet",
                    text="Unsupported claim",
                    kind="search_snippet",
                ),
            ]

        async def extract_pages(self, sources):
            return sources

    web = Research()
    rows = await management_web_rows("Example", "01357507", registry_rows(pack()), researcher=web)
    assert web.calls == 2 and len(rows) == 1
    assert rows[0]["scope"] == "scope unconfirmed"
    assert "External page claims" in rows[0]["excerpt"]


@pytest.mark.asyncio
async def test_research_failure_preserves_visible_gap():
    class Research:
        async def search(self, *args, **kwargs):
            raise ValueError("Quota unavailable")

    rows = await management_web_rows("Example", "01357507", [], researcher=Research())
    assert rows[0]["metric"] == "management_research_gap"


@pytest.mark.asyncio
async def test_second_search_failure_preserves_first_page():
    class Research:
        calls = 0

        async def search(self, *args, **kwargs):
            self.calls += 1
            if self.calls == 2:
                raise TimeoutError()
            return [
                SimpleNamespace(
                    url="https://example.com/team",
                    text="Published leadership biography",
                    kind="page_content",
                    retrieved_at="2026-11-20",
                )
            ]

        async def extract_pages(self, sources):
            return sources

    rows = await management_web_rows("Example", "01357507", [], researcher=Research())
    assert [r["metric"] for r in rows] == ["management_background", "management_research_gap"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 432, 433])
async def test_quota_falls_back_once_and_keeps_group_roles_unconfirmed(status):
    class Research:
        calls = 0

        async def search(self, *args, **kwargs):
            self.calls += 1
            response = httpx.Response(
                status, request=httpx.Request("POST", "https://api.tavily.com/search")
            )
            response.raise_for_status()

    calls = []

    async def discover(name, number, purpose):
        calls.append(purpose)
        return BrowserDiscovery(
            status="partial",
            pages=[
                BrowserPage(
                    url="https://www.bmstores.co.uk/board",
                    text="Group chief executive appointed to the board. Company number 01357507.",
                    retrieved_at="2026-11-21",
                ),
                BrowserPage(
                    url="https://unrelated.example/board",
                    text="Chief executive appointed to board",
                    retrieved_at="2026-11-21",
                ),
            ],
        )

    web = Research()
    rows = await management_web_rows(
        "B & M RETAIL LIMITED", "01357507", [], researcher=web, discoverer=discover
    )
    assert calls == ["management"] and web.calls == 1
    assert len(rows) == 2
    assert rows[0]["metric"] == "management_background"
    assert rows[0]["scope"] == "scope unconfirmed"
    assert "1 management pages recovered" in rows[-1]["excerpt"]


@pytest.mark.asyncio
async def test_browser_limit_is_visible_and_not_retried():
    class Research:
        async def search(self, *args, **kwargs):
            httpx.Response(
                432, request=httpx.Request("POST", "https://api.tavily.com/search")
            ).raise_for_status()

    async def discover(*args):
        return BrowserDiscovery(
            status="limit_reached", reason="Per-report browser-run limit reached"
        )

    rows = await management_web_rows(
        "Example", "01357507", [], researcher=Research(), discoverer=discover
    )
    assert len(rows) == 1 and "limit_reached" in rows[0]["excerpt"]


def test_management_navigation_allows_leadership_without_changing_issuer_navigation():
    links = [
        {"id": "one", "url": "https://example.com/leadership", "label": "Leadership"},
        {"id": "two", "url": "https://example.com/login", "label": "Login"},
    ]
    assert shortlist_links(links, "management", set()) == links[:1]
    assert shortlist_links(links, "issuer", set()) == []
    assert "leadership" in discovery_queries("Example Limited", "01357507", "management", "")[0]


def test_blocked_retail_switches_to_corporate_search_without_retrying_host():
    from agent_ui.browser_research import blocked_publisher, management_recovery

    searches = ["https://www.bing.com/search?q=corporate", "https://www.bing.com/search?q=investor"]
    blocked = set()
    assert (
        management_recovery("https://www.example.com/", "management", searches, blocked)
        == "https://www.bing.com/search?q=corporate"
    )
    assert blocked == {"example.com"}
    assert blocked_publisher("https://www.example.com/leadership", blocked)
    assert blocked_publisher("https://shop.example.com/", blocked)
    assert not blocked_publisher("https://examplecorporate.com/", blocked)
    assert len(searches) == 1
    assert (
        management_recovery(
            "https://www.bing.com/search?q=investor", "management", searches, blocked
        )
        is None
    )
    assert management_recovery("https://example.com/", "pillar3", searches, blocked) is None
    assert len(searches) == 1
    assert management_recovery("https://examplecorporate.com/", "management", [], blocked) is None


def test_corporate_queries_and_links_do_not_require_company_specific_domains():
    from agent_ui.browser_research import management_content, management_publisher_candidate

    queries = discovery_queries("Example Retail Limited", "01234567", "management", "")
    assert "corporate investor" in queries[1] and "governance" in queries[2]
    assert management_publisher_candidate("https://aandbcorporate.com/", "A & B Retail Limited")
    assert management_publisher_candidate("https://abstores.com/", "A & B Retail Limited")
    assert not management_publisher_candidate("https://unrelated.com/", "A & B Retail Limited")
    links = [
        {
            "id": "corp",
            "url": "https://examplecorporate.com/",
            "label": "Corporate investor relations",
        },
        {"id": "shop", "url": "https://example.com/", "label": "Shop"},
    ]
    assert shortlist_links(links, "management", set()) == links[:1]
    assert not management_content("Home Board Leadership Directors Investor relations Contact")
    assert management_content(
        "Chief executive Alex Smith joined in 2024, previously finance director."
    )
    assert management_content(
        "Our Board\nAlex Smith\n\nChief Executive Officer\nSam Jones\n\nInterim Chief Financial Officer"
    )
    assert not management_content("Our Board\nLeadership\nChief Executive\nContact us")


@pytest.mark.asyncio
@pytest.mark.parametrize("seeded", [False, True])
async def test_browser_recovers_corporate_biography_after_retail_403(monkeypatch, seeded):
    import playwright.async_api

    from agent_ui import browser_research as browser

    visits = []
    closed = []
    retail = "https://examplestores.com/"
    corporate = "https://examplecorporate.com/board"

    class Page:
        url = ""

        async def goto(self, url, **kwargs):
            visits.append(url)
            self.url = url
            return SimpleNamespace(status=403 if url == retail else 200)

        def set_default_timeout(self, *args):
            pass

        def on(self, *args):
            pass

        async def wait_for_timeout(self, *args):
            pass

        async def wait_for_function(self, *args, **kwargs):
            pass

        def locator(self, *args):
            return self

        async def inner_text(self):
            return (
                "Chief executive Alex Smith joined the group in 2024, previously finance director."
                if self.url == corporate
                else "Search results"
            )

        async def content(self):
            return "<html></html>"

        async def evaluate_all(self, *args):
            if self.url == corporate:
                return []
            return (
                [
                    {"url": retail, "label": "Example Stores"},
                    {"url": corporate, "label": "Corporate board"},
                ]
                if len(visits) > 1
                else [{"url": retail, "label": "Example Stores"}]
            )

    class Runtime:
        chromium = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def launch(self, **kwargs):
            return self

        async def new_context(self, **kwargs):
            return self

        async def route(self, *args):
            pass

        async def new_page(self):
            return Page()

        async def close(self):
            closed.append(True)

    runtime = Runtime()
    runtime.chromium = runtime
    monkeypatch.setattr(playwright.async_api, "async_playwright", lambda: runtime)
    monkeypatch.setattr(browser, "issuer_seeds", lambda *args: [])
    monkeypatch.setenv("BROWSER_RESEARCH_SEARCH_ENGINE", "bing")
    result = await browser.run_browser(
        "Example Retail Limited",
        "01234567",
        "management",
        "",
        seeds=[retail, corporate] if seeded else (),
    )
    assert visits.count(retail) == 1
    if seeded:
        assert visits == [retail, corporate]
    else:
        assert len(visits) == 4 and "duckduckgo" in visits[2]
    assert result.pages[0].url == corporate and closed == [True]
    assert result.status == "partial"  # A group biography does not validate borrower identity.


@pytest.mark.asyncio
async def test_verified_filing_links_skip_paid_search_and_keep_page_provenance():
    from agent_ui.browser_research import document_issuer_links
    from agent_ui.management_evidence import filing_website_rows

    document = dict(
        identity={"verified": True},
        sha256="a" * 64,
        pages=[
            dict(
                page=12,
                boxes=[{"text": "Group website www.aandbcorporate.com. Auditor www.frc.org.uk"}],
            )
        ],
    )
    links = document_issuer_links(document, "A & B Retail Limited")
    assert len(links) == 1 and links[0]["url"] == "https://www.aandbcorporate.com"
    assert not document_issuer_links(
        {**document, "identity": {"verified": False}}, "A & B Retail Limited"
    )
    filing = dict(
        document_identity={"verified": True},
        issuer_website_candidates=links,
        url="https://find-and-update.company-information.service.gov.uk/company/01234567/filing-history/example/document",
        period="2026-03-31",
    )
    rows = filing_website_rows({"filings": [filing]})
    assert rows[0]["url"].endswith("#page=12") and rows[0]["document_sha256"] == "a" * 64
    assert filing_website_rows({"filings": [{**filing, "document_identity": {}}]}) == []

    class NoSearch:
        async def search(self, *args, **kwargs):
            pytest.fail("Filing-linked discovery must not use paid search")

    async def discover(name, number, purpose, seeds):
        assert seeds == ["https://www.aandbcorporate.com"]
        return BrowserDiscovery(
            status="partial",
            pages=[
                BrowserPage(
                    url=seeds[0],
                    text="Chief executive Alex Smith joined the group in 2024.",
                    retrieved_at="2026-11-21",
                )
            ],
        )

    result = await management_web_rows(
        "A & B Retail Limited",
        "01234567",
        [],
        researcher=NoSearch(),
        discoverer=discover,
        filing_sources=rows,
    )
    assert len(result) == 1 and result[0]["scope"] == "scope unconfirmed"
