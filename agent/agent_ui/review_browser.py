"""Read-only, bounded rendered-profile fallback. No search, clicks or challenge bypass."""

import asyncio
import hashlib
import ipaddress
import json
import os
import socket
import sqlite3
from datetime import datetime, timezone
from time import monotonic
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from .browser_research import access_blocked, public_https
from .research_requests import active_budget, cached_response, report_progress
from .review_sentiment import name_matches, profile_identity, review_profile_url

MAX_PROFILES = 2
PROFILE_SECONDS = 25
BATCH_SECONDS = 60
CACHE_SECONDS = 900
VERSION = "review-browser-v1"
ELIGIBLE = {
    "page_unavailable",
    "fetch_failed",
    "unsupported_content",
    "aggregate_unavailable",
    "tavily_extraction_failed",
}


class ProfileSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str
    checked_at: str
    headings: list[str] = Field(max_length=5)
    metadata: str = Field(max_length=100000)
    header: str = Field(max_length=12000)
    challenge_text: str = Field(max_length=12000)
    http_status: int


def same_profile(url, expected, provider):
    return (
        public_https(url)
        and review_profile_url(url, provider)
        and urlsplit(url).path.rstrip("/").lower() == urlsplit(expected).path.rstrip("/").lower()
    )


def parse_snapshot(snapshot, company_name, provider, expected_url):
    from .review_ratings import parse_aggregate, parse_extracted_rating

    if not same_profile(snapshot.url, expected_url, provider):
        return {"status": "unsafe_profile_url", "reason": "Browser left the requested profile."}
    if access_blocked(snapshot.challenge_text) or any(
        phrase in snapshot.challenge_text.lower()
        for phrase in (
            "enable javascript and cookies to continue",
            "verify that you",
            "captcha-delivery",
            "identified as coming from a bot",
        )
    ):
        return {
            "status": "page_unavailable",
            "reason": "Browser access challenge; no bypass attempted.",
        }
    if snapshot.http_status != 200:
        return {
            "status": "page_unavailable",
            "reason": "Rendered profile returned a non-success status.",
        }
    if len(snapshot.headings) != 1 or not name_matches(snapshot.headings[0], company_name):
        return {
            "status": "aggregate_unavailable",
            "reason": "Rendered profile heading does not identify the requested business.",
        }
    structured = parse_aggregate(snapshot.metadata, company_name, provider, snapshot.url)
    visible = parse_extracted_rating(snapshot.header, company_name, provider, snapshot.url)
    if any(r["status"] == "ambiguous_aggregate" for r in (structured, visible)):
        return {
            "status": "ambiguous_aggregate",
            "reason": "Conflicting rendered profile aggregates.",
        }
    confirmed = [
        r
        for r in (structured, visible)
        if r["status"] in {"confirmed_on_profile", "confirmed_via_tavily_extract"}
    ]
    if len({(r["rating"], r["scale_max"], r["review_count"]) for r in confirmed}) > 1:
        return {"status": "ambiguous_aggregate", "reason": "Rendered metadata and header disagree."}
    if not confirmed:
        return {
            "status": "aggregate_unavailable",
            "reason": "Browser found no unambiguous rating, explicit scale and exact review count.",
        }
    return {
        **confirmed[0],
        "status": "confirmed_on_profile",
        "method": "Rendered profile JSON-LD"
        if structured in confirmed
        else "Rendered profile header",
        "retrieval_method": "Browser",
        "url": snapshot.url,
        "checked_at": snapshot.checked_at,
        "platform_updated_at": "unknown",
        "freshness": "Live rendered profile; publisher update time unknown.",
    }


async def read_rendered_profile(page):
    return await page.evaluate("""() => {
        const visible = e => !!(e.getClientRects().length);
        const headings = [...document.querySelectorAll('h1')].filter(visible);
        const h = headings[0];
        let header = '';
        if (h) {
            const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
            let node, started = false, steps = 0;
            while ((node = walker.nextNode()) && steps++ < 30000 && header.length < 12000) {
                if (node === h) { started = true; header = '# ' + h.innerText.trim() + '\\n'; continue; }
                if (!started || h.contains(node)) continue;
                if (node.nodeType === 1) {
                    if (node !== h && /^(H1|H2|H3)$/.test(node.tagName)) break;
                    if (node.tagName === 'IMG' && visible(node)) header += '\\n![' + (node.alt || '') + '](image)\\n';
                    if (/^(DIV|P|SPAN|BR)$/.test(node.tagName)) header += '\\n';
                } else if (node.parentElement && visible(node.parentElement) && !node.parentElement.closest('script,style,noscript')) {
                    header += node.textContent;
                }
            }
        }
        return {
            headings: headings.map(h => h.innerText).slice(0, 5),
            metadata: [...document.querySelectorAll('script[type="application/ld+json"]')].slice(0, 30).map(s => s.outerHTML).join(''),
            header: header.slice(0, 12000), challenge_text: (document.body?.innerText || '').slice(0, 12000)
        };
    }""")


async def capture_profile(url, provider):
    """Run on a dedicated event loop for Windows Playwright subprocess support."""
    from playwright.async_api import async_playwright

    async with asyncio.timeout(PROFILE_SECONDS), async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            headless=True, channel=os.getenv("BROWSER_RESEARCH_CHANNEL", "msedge")
        )
        try:
            context = await browser.new_context(
                accept_downloads=False, service_workers="block", permissions=[]
            )
            page = await context.new_page()
            page.on("dialog", lambda dialog: dialog.dismiss())
            requests = navigations = 0
            hosts = {}

            async def route_request(route):
                nonlocal requests, navigations
                request = route.request
                requests += 1
                if requests > 100 or request.method != "GET" or not public_https(request.url):
                    await route.abort()
                    return
                if request.is_navigation_request():
                    navigations += 1
                    if (
                        request.frame != page.main_frame
                        or navigations > 3
                        or not same_profile(request.url, url, provider)
                    ):
                        await route.abort()
                        return
                elif request.resource_type in {"image", "media", "font"}:
                    await route.abort()
                    return
                host = urlsplit(request.url).hostname
                if host not in hosts:
                    try:
                        addresses = await asyncio.to_thread(
                            socket.getaddrinfo, host, 443, type=socket.SOCK_STREAM
                        )
                        hosts[host] = bool(addresses) and all(
                            ipaddress.ip_address(a[4][0]).is_global for a in addresses
                        )
                    except (OSError, ValueError):
                        hosts[host] = False
                if not hosts[host]:
                    await route.abort()
                    return
                await route.continue_()

            await context.route("**/*", route_request)
            response = await page.goto(url, wait_until="domcontentloaded", timeout=15000)
            # Allow a short render interval; never wait indefinitely for tracking requests.
            await page.wait_for_timeout(1500)
            captured = await read_rendered_profile(page)
            return ProfileSnapshot(
                url=page.url,
                checked_at=datetime.now(timezone.utc).isoformat(),
                http_status=response.status if response else 0,
                **captured,
            )
        finally:
            await browser.close()


async def retrieve_profile(url, provider, company_name, *, use_cache=True):
    if provider not in {"Trustpilot", "Yelp"} or not same_profile(url, url, provider):
        return {"status": "unsafe_profile_url", "reason": "Not an allowed HTTPS review profile."}
    key = (
        VERSION
        + ":"
        + hashlib.sha256(json.dumps([url, provider, company_name]).encode()).hexdigest()
    )
    budget = active_budget.get()
    ttl = min(CACHE_SECONDS, budget.limits.cache_seconds) if budget else CACHE_SECONDS
    use_cache = use_cache and ttl > 0
    if use_cache:
        try:
            saved = await asyncio.to_thread(cached_response, key, ttl)
            if saved:
                snapshot = ProfileSnapshot.model_validate(saved)
                result = parse_snapshot(snapshot, company_name, provider, url)
                if result["status"] == "confirmed_on_profile":
                    return {
                        **result,
                        "cache_hit": True,
                        "freshness": "Cached rendered profile, at most 15 minutes old; original check time retained.",
                    }
        except (OSError, ValueError, sqlite3.Error):
            pass
    try:
        snapshot = await asyncio.to_thread(lambda: asyncio.run(capture_profile(url, provider)))
        result = parse_snapshot(snapshot, company_name, provider, url)
        if use_cache and result["status"] == "confirmed_on_profile":
            try:
                await asyncio.to_thread(cached_response, key, ttl, snapshot.model_dump())
            except (OSError, sqlite3.Error):
                pass
        return result
    except Exception as exc:
        return {
            "status": "fetch_failed",
            "reason": "Browser retrieval failed: " + type(exc).__name__,
        }


async def browser_rating_fallback(search, company_name):
    if os.getenv("REVIEW_BROWSER_ENABLED", os.getenv("BROWSER_RESEARCH_ENABLED", "0")) != "1":
        return
    # Fair first attempt per platform before considering a second profile on one platform.
    candidates = []
    for provider in search["providers"]:
        if provider["provider"] not in {"Trustpilot", "Yelp"}:
            continue
        for rank, item in enumerate(provider["results"]):
            if item.get("aggregate", {}).get("status") in ELIGIBLE:
                identity = profile_identity(
                    item.get("title", ""), company_name, item["url"], provider["provider"]
                )
                if identity and same_profile(item["url"], item["url"], provider["provider"]):
                    candidates.append((rank, provider["provider"], item, identity))
    if not candidates:
        return
    usage = {"status": "running", "attempted_profiles": 0, "confirmed_profiles": 0, "outcomes": []}
    search["browser_rating_fallback"] = usage
    budget = active_budget.get()
    if budget:
        async with budget.lock:
            if budget.usage.browser_runs >= budget.limits.browser_runs:
                usage["status"] = "limit_reached"
                return
            budget.usage.browser_runs += 1
    deadline = monotonic() + BATCH_SECONDS
    seen = set()
    for _, provider, item, identity in sorted(candidates, key=lambda c: c[0]):
        if item["url"] in seen:
            continue
        if len(seen) >= MAX_PROFILES or monotonic() >= deadline:
            break
        seen.add(item["url"])
        await report_progress(f"Checking rendered {provider} review profile.")
        previous = item["aggregate"]
        try:
            result = await asyncio.wait_for(
                retrieve_profile(item["url"], provider, identity["match_name"]),
                timeout=max(0.01, deadline - monotonic()),
            )
        except TimeoutError:
            result = {"status": "fetch_failed", "reason": "Browser review budget exhausted."}
        usage["attempted_profiles"] += 1
        usage["confirmed_profiles"] += result["status"] == "confirmed_on_profile"
        usage["outcomes"].append(
            {"provider": provider, "url": item["url"], "status": result["status"]}
        )
        item["aggregate"] = {
            "url": item["url"],
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "platform_updated_at": "unknown",
            "direct_access_status": previous.get("direct_access_status", previous["status"]),
            "previous_retrieval_status": previous["status"],
            "retrieval_method": "Browser",
            **result,
            "entity_match": identity["relation"],
            "assessed_legal_name": company_name,
        }
    usage["status"] = (
        "completed"
        if usage["confirmed_profiles"] == usage["attempted_profiles"]
        else "partial"
        if usage["confirmed_profiles"]
        else "unavailable"
    )
    if budget:
        budget.usage.browser_steps += usage["attempted_profiles"]
        budget.usage.browser_outcomes.append({"purpose": "review_ratings", **usage})
