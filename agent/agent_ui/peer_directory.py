"""Bounded candidate leads from the UK Current Account Switch Service directory."""

import html
import re
from urllib.parse import urlsplit

import httpx

from .browser_research import public_https
from .document_context import canonical_name
from .pillar3 import fetch_public, page_links, publisher_registration_quote

DIRECTORY = "https://www.currentaccountswitch.co.uk/banks-building-societies/"


def providers(markup):
    entries = {}
    for block in re.split(
        r'<div\b[^>]*class="[^"]*banks-and-building-societies__accordion-item[^"]*"[^>]*>',
        markup,
        flags=re.I,
    )[1:]:
        heading = re.search(r"<h2>([^<]+)</h2>", block, re.I)
        if not heading:
            continue
        links = {}
        for service, body in re.findall(
            r"<h4[^>]*>\s*(Personal|Business):\s*</h4>(.*?)</div>", block, re.I | re.S
        ):
            url = re.search(r'<a\b[^>]*href="(https?://[^"]+)"', body, re.I)
            if url:
                target = html.unescape(url[1])
                secure = re.sub(r"^http:", "https:", target, flags=re.I)
                if public_https(secure):
                    links[service.lower()] = secure
        if links:
            entries[html.unescape(heading[1]).strip()] = links
    return entries


async def directory_entries(web):
    body, url = await fetch_public(web.client, DIRECTORY, urlsplit(DIRECTORY).hostname)
    return providers(body.decode("utf-8", "replace")), url


async def directory_issuer_seeds(web, company):
    """A unique directory brand can supply a navigation hint, never entity evidence."""
    from .peer_discovery import publisher_candidate

    entries, _ = await directory_entries(web)
    name = canonical_name(company)
    matches = [
        links
        for brand, links in entries.items()
        if (name + " ").startswith(canonical_name(brand) + " ")
    ]
    if len(matches) != 1:
        return []
    return list(dict.fromkeys(u for u in matches[0].values() if publisher_candidate(u, company)))


async def directory_leads(web, subject, *, exclude_names=()):
    from .peer_discovery import publisher_candidate, source_host

    entries, url = await directory_entries(web)
    hosts = {source_host(p.url) for p in subject.sources}
    matches = [
        (name, links)
        for name, links in entries.items()
        if all(source_host(u) in hosts for u in links.values())
    ]
    if len(matches) != 1:
        return [], {}
    subject_name, subject_links = matches[0]
    required = set(subject_links)
    service = next(iter(subject_links))
    subject_evidence = f"{subject_name} {service.capitalize()}: {subject_links[service]}"
    candidates = [
        (name, links)
        for name, links in entries.items()
        if required <= links.keys()
        and len({source_host(links[k]) for k in required}) == 1
        and all(
            source_host(u) not in hosts and publisher_candidate(u, name) for u in links.values()
        )
    ]
    # Prefer distinct product landing pages to generic homepages for verification.
    candidates.sort(
        key=lambda pair: (
            -len(set(pair[1].values())),
            -sum("switch" in u.lower() for u in set(pair[1].values())),
            pair[0],
        )
    )
    sources, seeds = [], {}
    candidates = [
        (name, links)
        for name, links in candidates
        if canonical_name(name) not in {canonical_name(n) for n in exclude_names}
    ]
    for name, links in candidates[:8]:
        # Preserve the directory heading, service label and displayed issuer URL.
        description = f"{name} {service.capitalize()}: {links[service]}"
        sources.append(web.source(url, subject_evidence + "\n[…]\n" + description, "page_content"))
        seeds[name] = list(dict.fromkeys(links.values()))
    return sources, seeds


async def issuer_sources(web, name, urls, legal_name=None, number=None):
    from .peer_discovery import normal, publisher_candidate, source_host

    result = []
    pending = list(urls)
    if pending:
        pending.append("https://" + urlsplit(pending[0]).netloc + "/")
    pending = list(dict.fromkeys(pending))[:3]
    initial_count = len(pending)
    verified = False
    for index, url in enumerate(pending):
        if index >= initial_count and verified:
            break
        if not publisher_candidate(url, name):
            continue
        try:
            body, final = await fetch_public(web.client, url, urlsplit(url).hostname)
        except (ValueError, OSError, httpx.HTTPError):
            continue
        markup = body.decode("utf-8", "replace")
        markup = re.sub(r"<(script|style|noscript)\b[^>]*>.*?</\1>", " ", markup, flags=re.I | re.S)
        text = normal(re.sub(r"<[^>]+>", " ", markup))
        quote = (
            publisher_registration_quote(text, legal_name, number)
            if legal_name and number
            else None
        )
        result.append(web.source(final, text, "page_content", registration_quote=quote))
        verified = verified or bool(quote)
        if legal_name and not verified and index < initial_count:
            for href, label in page_links(markup, final):
                if len(pending) >= initial_count + 2:
                    break
                if (
                    public_https(href)
                    and source_host(href) == source_host(final)
                    and href not in pending
                    and not urlsplit(href).path.lower().endswith(".pdf")
                    and re.search(
                        r"\blegal\b|regulatory information|company information", label, re.I
                    )
                ):
                    pending.append(href)
    return result
