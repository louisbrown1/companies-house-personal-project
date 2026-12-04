"""Bounded management research; registry appointments are not competence ratings."""

import asyncio
import hashlib
from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
from pydantic import BaseModel, ConfigDict, Field


class DirectorRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1)
    role: str = Field(min_length=1)
    appointed_on: str = "Not supplied"


def merge_management_rows(workspace, recovered):
    """Merge recovered evidence without inheriting review approval for changed content."""
    updated = deepcopy(workspace)
    indexed = {row["id"]: row for row in updated["rows"]}
    changed = False
    for row in recovered:
        if row.get("metric") not in {
            "registered_director",
            "registry_coverage",
            "issuer_website_candidate",
            "management_background",
            "management_biography",
        }:
            raise ValueError("Only sourced management evidence can be merged")
        if indexed.get(row["id"]) == row:
            continue
        if row["id"] in indexed and indexed[row["id"]].get("metric") != row["metric"]:
            raise ValueError("Evidence ID conflicts with another metric")
        indexed[row["id"]] = deepcopy(row)
        updated.setdefault("reviews", {}).pop(row["id"], None)
        changed = True
    if changed:
        updated["rows"] = list(indexed.values())
        updated["revision"] += 1
        updated["draft"] = None
        for review in updated.get("facility", {}).get("campari_reviews", {}).values():
            review["reviewed"] = False
    return updated


def registry_rows(pack):
    """Expose only public professional details, with explicit collection completeness."""
    number = pack["company_number"]
    officers = pack.get("officers", {})
    items = officers.get("items", [])
    period = datetime.now(timezone.utc).date().isoformat()
    rows = []
    for item in items:
        if item.get("resigned_on") or item.get("officer_role") not in {
            "director",
            "corporate-director",
            "nominee-director",
        }:
            continue
        if not item.get("name"):
            continue
        record = DirectorRecord(
            name=item["name"],
            role=item["officer_role"],
            appointed_on=item.get("appointed_on") or "Not supplied",
        )
        excerpt = f"Registered officer: {record.name}; role: {record.role}; appointed: {record.appointed_on}; no resignation recorded in retrieved record. Appointment does not establish competence or integrity."
        key = hashlib.sha256(f"{number}|{record.model_dump_json()}".encode()).hexdigest()[:16]
        rows.append(
            dict(
                id=f"director_{key}",
                kind="registry",
                metric="registered_director",
                url=f"https://find-and-update.company-information.service.gov.uk/company/{number}/officers",
                scope="company",
                period=period,
                page=None,
                excerpt=excerpt,
                director=record.model_dump(),
            )
        )
    total = officers.get("total_results")
    complete = (
        isinstance(total, int) and len(items) >= total and officers.get("start_index", 0) == 0
    )
    rows.append(
        dict(
            id="management_registry_coverage",
            kind="registry",
            metric="registry_coverage",
            url=f"https://find-and-update.company-information.service.gov.uk/company/{number}/officers",
            scope="company",
            period=period,
            page=None,
            excerpt=f"Retrieved {len(items)} officer records; total reported: {total if total is not None else 'unknown'}. Collection {'complete' if complete else 'may be incomplete'}. Only current director records are displayed; this is not a governance or credit-conduct check.",
        )
    )
    return rows


def filing_website_rows(accounts):
    """Keep navigation hints traceable to verified filing pages, not inferred domains."""
    rows = []
    for filing in accounts.get("filings", []):
        if not filing.get("document_identity", {}).get("verified"):
            continue
        for link in filing.get("issuer_website_candidates", []):
            key = hashlib.sha256((filing["url"] + link["url"]).encode()).hexdigest()[:16]
            rows.append(
                dict(
                    id=f"filing_website_{key}",
                    kind="research",
                    metric="issuer_website_candidate",
                    url=filing["url"] + f"#page={link['page']}",
                    page=link["page"],
                    candidate_url=link["url"],
                    document_sha256=link["document_sha256"],
                    scope="scope unconfirmed",
                    period=filing["period"],
                    excerpt="Website printed in verified accounts (navigation hint, not proof of management scope): "
                    + link.get("excerpt", link["url"]),
                )
            )
    return rows


async def management_browser_rows(name, number, *, discoverer=None, seeds=()):
    from .browser_research import (
        discover,
        management_content,
        management_publisher_candidate,
        public_https,
    )
    from .peer_discovery import identity_quote

    result = await (discoverer or discover)(
        name, number, "management", **({"seeds": seeds} if seeds else {})
    )
    rows = []
    for source in result.pages[:6]:
        if not public_https(source.url) or not management_publisher_candidate(source.url, name):
            continue
        if not management_content(source.text):
            continue
        key = hashlib.sha256(source.url.encode()).hexdigest()[:16]
        # Site-wide registration footers cannot establish an executive's borrower-level role.
        scope = "scope unconfirmed"
        identity = bool(identity_quote(source.text, number))
        rows.append(
            dict(
                id=f"management_web_{key}",
                kind="research",
                metric="management_background",
                url=source.url,
                page=None,
                scope=scope,
                period=source.retrieved_at,
                excerpt="Issuer website management claims, retrieved by bounded browser. "
                + (
                    "Borrower registration appears on page; individual role scope still requires review. "
                    if identity
                    else "Legal-entity scope has not been established. "
                )
                + source.text[:12000],
            )
        )
    from .management_biographies import biography_rows

    allowed = {r["url"] for r in rows}
    rows.extend(biography_rows([b for b in result.biographies if b.get("url") in allowed]))
    return rows, result.status, result.reason


async def management_web_rows(
    name, number, directors, *, researcher=None, discoverer=None, filing_sources=()
):
    """At most two targeted searches and four pages; retain failure as a visible gap."""
    from .peer_discovery import TavilyResearch, identity_quote

    rows = []
    failure = "No usable management pages were retrieved."
    seeds = list(
        dict.fromkeys(
            r["candidate_url"]
            for r in filing_sources
            if r.get("metric") == "issuer_website_candidate"
        )
    )[:4]
    if seeds:
        recovered, status, reason = await management_browser_rows(
            name, number, discoverer=discoverer, seeds=seeds
        )
        if recovered:
            return recovered
        return [
            dict(
                id="management_search_gap",
                kind="research",
                metric="management_research_gap",
                url=next(r["url"] for r in filing_sources if r.get("candidate_url")),
                page=None,
                scope="scope unconfirmed",
                period=datetime.now(timezone.utc).date().isoformat(),
                excerpt=f"Accounts-linked management browser: {status}. {reason or 'No management page recovered.'}",
            )
        ]
    async with httpx.AsyncClient(timeout=15) as client:
        web = researcher or TavilyResearch(client, SimpleNamespace(searches=[], gaps=[]))
        names = "; ".join(r["director"]["name"] for r in directors if "director" in r)[:180]
        queries = [
            f'"{name}" {number} official leadership directors management',
            f'"{name}" {names} management experience appointment',
        ]
        try:
            async with asyncio.timeout(35):
                for query in queries:
                    candidates = await web.search(query, pages=True)
                    pages = await web.extract_pages(candidates[:2])
                    for source in pages:
                        if source.kind != "page_content":
                            continue
                        url = str(source.url)
                        key = hashlib.sha256(url.encode()).hexdigest()[:16]
                        if any(r["id"] == f"management_web_{key}" for r in rows):
                            continue
                        # The page is evidence for its own wording, not independently verified biography.
                        bound = bool(identity_quote(source.text, number))
                        rows.append(
                            dict(
                                id=f"management_web_{key}",
                                kind="research",
                                metric="management_background",
                                url=url,
                                page=None,
                                scope="company" if bound else "scope unconfirmed",
                                period=source.retrieved_at or "retrieval date unknown",
                                excerpt="External page claims; verify person, role, date and issuer before relying on experience. "
                                + source.text[:5800],
                            )
                        )
        except (ValueError, httpx.HTTPError, TimeoutError) as exc:
            failure = (
                f"Search provider returned HTTP {exc.response.status_code}."
                if isinstance(exc, httpx.HTTPStatusError)
                else f"Management research unavailable ({type(exc).__name__})."
            )
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in {
                429,
                432,
                433,
            }:
                try:
                    recovered, status, reason = await management_browser_rows(
                        name, number, discoverer=discoverer
                    )
                    existing = {row["id"] for row in rows}
                    rows.extend(row for row in recovered if row["id"] not in existing)
                    failure += f" Bounded browser fallback: {status}; {len(recovered)} management pages recovered. {reason or ''}"
                except (ValueError, OSError, TimeoutError, httpx.HTTPError):
                    failure += " Bounded browser fallback failed; existing evidence preserved."
        if not rows or failure != "No usable management pages were retrieved.":
            rows.append(
                dict(
                    id="management_search_gap",
                    kind="research",
                    metric="management_research_gap",
                    url=f"https://find-and-update.company-information.service.gov.uk/company/{number}/officers",
                    scope="scope unconfirmed",
                    period=datetime.now(timezone.utc).date().isoformat(),
                    page=None,
                    excerpt=failure
                    + " Targeted management research was unavailable or reached its limit. Existing registry records and accounts notes remain available; management experience is not verified.",
                )
            )
    return rows
