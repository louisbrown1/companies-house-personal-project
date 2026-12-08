import asyncio
import copy
import json

import pytest

from agent_ui import review_browser as browser
from agent_ui.report_evidence import build_evidence
from agent_ui.report_rendering import render_report
from agent_ui.research_requests import ResearchBudget, ResearchLimits, active_budget
from agent_ui.review_sentiment import add_review_evidence

TP = "https://www.trustpilot.com/review/example.com"
YELP = "https://www.yelp.co.uk/biz/example"


def snapshot(provider="Trustpilot", **changes):
    url = TP if provider == "Trustpilot" else YELP
    node = {
        "@type": "LocalBusiness",
        "name": "Example Stores",
        "url": url,
        "aggregateRating": {"ratingValue": 3.9, "bestRating": 5, "reviewCount": 6636},
    }
    return browser.ProfileSnapshot.model_validate(
        {
            "url": url,
            "checked_at": "2026-11-20T20:00:00+00:00",
            "http_status": 200,
            "headings": ["Example Stores"],
            "metadata": '<script type="application/ld+json">' + json.dumps(node) + "</script>",
            "header": "# Example Stores\n",
            "challenge_text": "Example Stores customer reviews",
            **changes,
        }
    )


@pytest.mark.parametrize(
    "provider,scope", [("Trustpilot", "brand_or_business_profile"), ("Yelp", "individual_location")]
)
def test_rendered_aggregate_preserves_exact_count_and_scope(provider, scope):
    source = snapshot(provider)
    result = browser.parse_snapshot(source, "Example Retail Limited", provider, source.url)
    assert (result["rating"], result["review_count"], result["scope"]) == (3.9, 6636, scope)
    assert (
        result["retrieval_method"] == "Browser"
        and "legal entity not independently verified" in result["entity_match"]
    )


@pytest.mark.parametrize(
    "changes,status",
    [
        ({"url": "https://www.trustpilot.com/review/other.com"}, "unsafe_profile_url"),
        (
            {"url": "https://www.trustpilot.com.evil.example/review/example.com"},
            "unsafe_profile_url",
        ),
        ({"challenge_text": "Verify you are human"}, "page_unavailable"),
        ({"http_status": 403}, "page_unavailable"),
        ({"headings": ["Other Business"]}, "aggregate_unavailable"),
        ({"headings": ["Example Stores", "Other Business"]}, "aggregate_unavailable"),
    ],
)
def test_wrong_profile_challenges_and_unmatched_headings_are_withheld(changes, status):
    result = browser.parse_snapshot(snapshot(**changes), "Example Limited", "Trustpilot", TP)
    assert result["status"] == status and "rating" not in result


def test_visible_conflict_and_rounded_counts_cannot_override_metadata():
    content = "# Example Stores\n123\n![TrustScore 4 out of 5](image)\n3.9\n"
    assert (
        browser.parse_snapshot(snapshot(header=content), "Example Limited", "Trustpilot", TP)[
            "status"
        ]
        == "ambiguous_aggregate"
    )
    result = browser.parse_snapshot(
        snapshot(metadata="", header=content.replace("123", "7K")),
        "Example Limited",
        "Trustpilot",
        TP,
    )
    assert result["status"] == "aggregate_unavailable"
    result = browser.parse_snapshot(
        snapshot(metadata="", header=content), "Example Limited", "Trustpilot", TP
    )
    assert result["review_count"] == 123 and result["method"] == "Rendered profile header"


def search(status="tavily_extraction_failed"):
    return {
        "providers": [
            {
                "provider": provider,
                "status": "completed",
                "results": [
                    {
                        "url": url,
                        "title": "Example Stores",
                        "excerpt": "Profile discovered",
                        "aggregate": {
                            "status": status,
                            "url": url,
                            "checked_at": "2026-11-20",
                            "direct_access_status": "page_unavailable",
                        },
                    }
                ],
            }
            for provider, url in [("Trustpilot", TP), ("Yelp", YELP)]
        ]
    }


@pytest.mark.asyncio
async def test_fallback_budget_and_preserved_success_conflict(monkeypatch):
    monkeypatch.setenv("REVIEW_BROWSER_ENABLED", "1")
    calls = []

    async def retrieve(url, provider, name):
        calls.append(url)
        return browser.parse_snapshot(snapshot(provider), name, provider, url)

    monkeypatch.setattr(browser, "retrieve_profile", retrieve)
    for status in (
        "confirmed_on_profile",
        "confirmed_via_tavily_extract",
        "ambiguous_aggregate",
        "unsafe_profile_url",
    ):
        data = search(status)
        original = copy.deepcopy(data)
        await browser.browser_rating_fallback(data, "Example Retail Limited")
        assert data == original and not calls
    data = search()
    extra = copy.deepcopy(data["providers"][0]["results"][0])
    extra["url"] = TP + "-second"
    data["providers"][0]["results"].append(extra)
    token = active_budget.set(ResearchBudget(ResearchLimits(browser_runs=1)))
    try:
        await browser.browser_rating_fallback(data, "Example Retail Limited")
        assert calls == [TP, YELP]
        assert data["browser_rating_fallback"]["confirmed_profiles"] == 2
        assert (
            data["providers"][0]["results"][0]["aggregate"]["previous_retrieval_status"]
            == "tavily_extraction_failed"
        )
        second = search()
        await browser.browser_rating_fallback(second, "Example Limited")
        assert second["browser_rating_fallback"]["status"] == "limit_reached"
        assert len(calls) == 2
    finally:
        active_budget.reset(token)


@pytest.mark.asyncio
async def test_browser_cache_revalidates_source_and_separates_names(monkeypatch, tmp_path):
    monkeypatch.setenv("SEARCH_CACHE_PATH", str(tmp_path / "cache.sqlite3"))
    calls = []

    async def capture(url, provider):
        calls.append(url)
        return snapshot(provider)

    monkeypatch.setattr(browser, "capture_profile", capture)
    first = await browser.retrieve_profile(TP, "Trustpilot", "Example Limited")
    cached = await browser.retrieve_profile(TP, "Trustpilot", "Example Limited")
    assert len(calls) == 1 and cached["cache_hit"]
    assert first["checked_at"] == cached["checked_at"]
    other = await browser.retrieve_profile(TP, "Trustpilot", "Other Limited")
    assert len(calls) == 2 and other["status"] == "aggregate_unavailable"
    token = active_budget.set(ResearchBudget(ResearchLimits(cache_seconds=0)))
    try:
        fresh = await browser.retrieve_profile(TP, "Trustpilot", "Example Limited")
        assert len(calls) == 3 and not fresh.get("cache_hit")
    finally:
        active_budget.reset(token)


@pytest.mark.asyncio
async def test_failure_and_cancellation_do_not_become_ratings(monkeypatch):
    async def fail(*args):
        raise TimeoutError()

    monkeypatch.setattr(browser, "capture_profile", fail)
    result = await browser.retrieve_profile(TP, "Trustpilot", "Example", use_cache=False)
    assert result["status"] == "fetch_failed" and "rating" not in result

    async def cancel(*args):
        raise asyncio.CancelledError()

    monkeypatch.setattr(browser, "capture_profile", cancel)
    with pytest.raises(asyncio.CancelledError):
        await browser.retrieve_profile(TP, "Trustpilot", "Example", use_cache=False)


def test_browser_evidence_renders_method_without_promoting_branch_rating():
    data = search()
    for provider in data["providers"]:
        item = provider["results"][0]
        item["aggregate"] = browser.parse_snapshot(
            snapshot(provider["provider"]), "Example Limited", provider["provider"], item["url"]
        )
    data["browser_rating_fallback"] = {
        "status": "completed",
        "confirmed_profiles": 2,
        "attempted_profiles": 2,
    }
    bundle, groups = build_evidence(
        {"company_number": "12345678", "profile": {"company_name": "Example"}}, None, {}
    )
    add_review_evidence(bundle, groups, data)
    rendered = render_report(bundle, groups, [])
    assert "Browser-rendered profile" in rendered and "Individual location" in rendered
    assert "2 confirmed from 2 attempted profiles" in rendered


def test_bank_uk_brand_candidate_still_requires_domain_and_is_not_legal_verification():
    from agent_ui.review_sentiment import profile_identity

    identity = profile_identity("Example Reviews", "Example Bank UK PLC", TP, "Trustpilot")
    assert identity["match_name"] == "Example" and "legal_entity_unverified" in identity["relation"]
    assert profile_identity("Other Reviews", "Example Bank UK PLC", TP, "Trustpilot") is None
    assert (
        profile_identity(
            "Example Reviews",
            "Example Bank UK PLC",
            TP.replace("example.com", "other.com"),
            "Trustpilot",
        )
        is None
    )
    assert profile_identity("Example", "Example Bank UK PLC", YELP, "Yelp") is None


@pytest.mark.asyncio
async def test_live_enrichment_order_is_direct_tavily_then_browser(monkeypatch):
    from agent_ui import review_ratings

    order = []

    async def direct(*args):
        order.append("direct")
        return {"status": "page_unavailable"}

    async def tavily(search, name):
        order.append("tavily")
        search["providers"][0]["results"][0]["aggregate"]["status"] = "tavily_extraction_failed"

    async def rendered(search, name):
        order.append("browser")
        assert (
            search["providers"][0]["results"][0]["aggregate"]["status"]
            == "tavily_extraction_failed"
        )
        search["providers"][0]["results"][0]["aggregate"] = browser.parse_snapshot(
            snapshot(), name, "Trustpilot", TP
        )

    monkeypatch.setattr(review_ratings, "fetch_rating", direct)
    monkeypatch.setattr(review_ratings, "tavily_rating_fallback", tavily)
    monkeypatch.setattr(browser, "browser_rating_fallback", rendered)
    data = search()
    data["providers"] = data["providers"][:1]
    await review_ratings.enrich_review_ratings(data, "Example Retail Limited")
    assert order == ["direct", "tavily", "browser"]
    assert (
        data["providers"][0]["results"][0]["aggregate"]["assessed_legal_name"]
        == "Example Retail Limited"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, True])
async def test_browser_routing_is_bounded_and_browser_closes(monkeypatch, fail):
    import sys
    from types import SimpleNamespace

    outcomes = []
    handlers = {}
    closed = []
    page = SimpleNamespace(main_frame=object(), url=TP, on=lambda *args: None)

    async def goto(*args, **kwargs):
        if fail:
            raise TimeoutError()
        for i in range(105):
            request = SimpleNamespace(
                method="GET",
                url=TP if i else "https://127.0.0.1/private",
                resource_type="script",
                is_navigation_request=lambda: False,
            )

            async def abort():
                outcomes.append("aborted")

            async def proceed():
                outcomes.append("allowed")

            await handlers["route"](
                SimpleNamespace(request=request, abort=abort, continue_=proceed)
            )
        request = SimpleNamespace(
            method="GET",
            url=TP.replace("example.com", "other.com"),
            resource_type="document",
            frame=page.main_frame,
            is_navigation_request=lambda: True,
        )
        await handlers["route"](SimpleNamespace(request=request, abort=abort, continue_=proceed))
        return SimpleNamespace(status=200)

    async def evaluate(script):
        data = snapshot().model_dump()
        return {k: data[k] for k in ("headings", "metadata", "header", "challenge_text")}

    async def wait(*args):
        pass

    async def new_page():
        return page

    async def route(pattern, callback):
        handlers["route"] = callback

    async def new_context(**kwargs):
        assert kwargs["service_workers"] == "block" and not kwargs["accept_downloads"]
        return SimpleNamespace(new_page=new_page, route=route)

    async def close():
        closed.append(True)

    async def launch(**kwargs):
        return SimpleNamespace(new_context=new_context, close=close)

    class Runtime:
        async def __aenter__(self):
            return SimpleNamespace(chromium=SimpleNamespace(launch=launch))

        async def __aexit__(self, *args):
            pass

    page.goto, page.evaluate, page.wait_for_timeout = goto, evaluate, wait
    monkeypatch.setitem(
        sys.modules, "playwright.async_api", SimpleNamespace(async_playwright=Runtime)
    )
    monkeypatch.setattr(
        browser.socket, "getaddrinfo", lambda *a, **kw: [(0, 0, 0, "", ("8.8.8.8", 443))]
    )
    if fail:
        with pytest.raises(TimeoutError):
            await browser.capture_profile(TP, "Trustpilot")
    else:
        await browser.capture_profile(TP, "Trustpilot")
        assert outcomes[0] == outcomes[-1] == "aborted" and outcomes.count("allowed") <= 100
    assert closed == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["Trustpilot", "Yelp"])
async def test_real_dom_nested_heading_and_review_boundary(provider):
    import os

    if os.getenv("RUN_REVIEW_BROWSER_TESTS") != "1":
        pytest.skip("Opt-in browser integration test; enable RUN_REVIEW_BROWSER_TESTS=1")
    playwright = pytest.importorskip("playwright.async_api")

    async def check():
        async with playwright.async_playwright() as runtime:
            try:
                driver = await runtime.chromium.launch(
                    headless=True, channel=os.getenv("BROWSER_RESEARCH_CHANNEL", "msedge")
                )
            except playwright.Error as exc:
                if "Executable doesn't exist" in str(exc) or "distribution" in str(exc):
                    pytest.skip("Optional browser runtime is not installed")
                raise
            try:
                page = await driver.new_page()
                rating = (
                    '<div>6,636</div><img width="100" height="20" alt="TrustScore 4 out of 5"><span>3.9</span>'
                    if provider == "Trustpilot"
                    else "<div>3.9 out of 5 stars (6,636 reviews)</div>"
                )
                await page.set_content(
                    "<h1><span>Example Stores</span></h1>"
                    + rating
                    + "<h2>Customer reviews</h2><p>1 out of 5 stars (99 reviews)</p>"
                )
                data = await browser.read_rendered_profile(page)
                assert data["header"].startswith("# Example Stores\n")
                assert "99 reviews" not in data["header"]
                sample = snapshot(provider, **data)
                parsed = browser.parse_snapshot(sample, "Example Limited", provider, sample.url)
                assert parsed["status"] == "confirmed_on_profile"
                assert (parsed["rating"], parsed["review_count"]) == (3.9, 6636)
            finally:
                await driver.close()

    await asyncio.to_thread(lambda: asyncio.run(check()))
