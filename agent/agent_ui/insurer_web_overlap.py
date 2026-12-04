"""Bounded issuer-page evidence for gaps left by filed insurer activities."""

import asyncio
import hashlib
import html
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx
from pydantic import Field

from .document_context import canonical_name
from .insurer_overlap import INSURER_CUES, insurer_cues, retain_insurer_passages
from .peer_discovery_models import DiscoveryModel, PageSource
from .pillar3 import fetch_public, page_links, publisher_identity, publisher_matches


class WebsiteOverlap(DiscoveryModel):
    sources: list[PageSource] = Field(default_factory=list, max_length=16)
    gaps: list[str] = Field(default_factory=list)
    visited: list[str] = Field(default_factory=list, max_length=6)


def page_evidence(markup, url, name, number):
    """Require this page's legal identity; navigation and footers are not activity."""
    if not publisher_matches(url, name) or not publisher_identity(markup, name, number):
        return []
    # Do not attribute outsourced underwriting or group-wide activity to the issuer.
    plain = html.unescape(re.sub(r"<[^>]+>", " ", markup))
    for match in re.finditer(r"underwritten by\s+([^.;<\n]{3,180})", plain, re.I):
        if canonical_name(name) not in canonical_name(match[1]):
            return []
    body = re.sub(
        r"<(script|style|nav|header|footer)\b[^>]*>.*?</\1>", " ", markup, flags=re.I | re.S
    )
    body = re.sub(r"</(?:p|div|li|h[1-6]|section)\s*>", "\n", body, flags=re.I)
    body = html.unescape(re.sub(r"<[^>]+>", " ", body))
    records = []
    for block in body.splitlines():
        for sentence in re.split(r"(?<=[.!?])\s+", " ".join(block.split())):
            if not 12 <= len(sentence) <= 700:
                continue
            if not re.search(r"insur|underwrit|policyholders?", sentence, re.I):
                continue
            cues = insurer_cues(
                sentence, {k for k, p in INSURER_CUES.items() if re.search(p, sentence, re.I)}
            )
            if cues and sentence not in [r["text"] for r in records]:
                records.append({"text": sentence})
    return [
        PageSource(
            source_id=f"issuer_{number}_{hashlib.sha256(url.encode()).hexdigest()[:10]}_{i}",
            url=url,
            text=r["text"],
            kind="page_content",
            retrieved_at=datetime.now(timezone.utc).isoformat(),
        )
        for i, r in enumerate(retain_insurer_passages(records))
    ]


def overlap_links(markup, url, name):
    """Only observed product/about/privacy links; never manufacture issuer URLs."""
    links = []
    for target, label in page_links(markup, url):
        parsed = urlsplit(target)
        target = parsed._replace(fragment="").geturl()
        if (
            parsed.scheme != "https"
            or parsed.hostname != urlsplit(url).hostname
            or not publisher_matches(target, name)
            or parsed.path.lower().endswith(".pdf")
        ):
            continue
        context = parsed.path + " " + label
        if re.search(
            r"login|quote|claim|career|risk-management|news|cookie|board|grant", context, re.I
        ):
            continue
        rank = (
            0
            if re.search(r"office.profession|business.insurance|commercial", context, re.I)
            else 1
            if re.search(r"about|privacy|home.insurance|specialisms", context, re.I)
            else 2
        )
        if rank < 2 and target not in [u for _, u in links]:
            links.append((rank, target))
    return [u for _, u in sorted(links, key=lambda row: row[0])][:12]


async def collect_website_overlap(name, number, filings, *, discoverer=None):
    from .browser_research import discover, issuer_seeds, public_https

    result = WebsiteOverlap()
    seeds = [
        item["url"]
        for f in filings.get("filings", [])
        if f.get("document_identity", {}).get("verified")
        for item in f.get("issuer_website_candidates", [])
    ]
    seeds += issuer_seeds(name, number)
    seeds = list(dict.fromkeys(u for u in seeds if public_https(u) and publisher_matches(u, name)))
    try:
        async with asyncio.timeout(45):
            if not seeds:
                discovery = await (discoverer or discover)(name, number, "issuer")
                seeds = [p.url for p in discovery.pages if publisher_identity(p.text, name, number)]
            pending = list(dict.fromkeys(seeds))[:3]
            async with httpx.AsyncClient(
                timeout=8, follow_redirects=False, trust_env=False
            ) as client:
                while pending and len(result.visited) < 6:
                    url = pending.pop(0)
                    if url in result.visited:
                        continue
                    result.visited.append(url)
                    try:
                        raw, final = await fetch_public(client, url, urlsplit(url).hostname)
                        markup = raw.decode("utf-8", errors="replace")
                        if not publisher_identity(markup, name, number):
                            result.gaps.append(f"Issuer identity unverified on {final}")
                            continue
                        rows = page_evidence(markup, final, name, number)
                        all_rows = result.sources + rows
                        chosen = retain_insurer_passages([{"text": s.text} for s in all_rows])
                        result.sources = [
                            next(s for s in all_rows if s.text == r["text"]) for r in chosen
                        ]
                        pending += [
                            u
                            for u in overlap_links(markup, final, name)
                            if u not in result.visited and u not in pending
                        ]
                    except (httpx.HTTPError, ValueError, OSError) as exc:
                        result.gaps.append(f"Issuer page unavailable ({type(exc).__name__}): {url}")
    except TimeoutError:
        result.gaps.append(
            "Issuer overlap retrieval reached its 45-second limit; completed evidence retained."
        )
    if not result.sources:
        result.gaps.append("No identity-bound issuer activity evidence recovered.")
    return result
