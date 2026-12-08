"""One-hop parent discovery from filing evidence and exact registry identities."""

import asyncio
import json
import re
from decimal import Decimal
from typing import Literal

from pydantic import Field

from . import filing_reader
from .accounts import collect_accounts
from .document_context import canonical_name
from .document_navigation import cached_pages
from .evidence_models import FinancialFact
from .parent_group_benchmark import (
    ParentBenchmark,
    ParentSource,
    Relationship,
    TaggedFact,
    compare_parent,
)
from .peer_comparison import benchmark_registry, load_peer_runbook, measurements, source
from .peer_models import PeerModel
from .research_requests import report_progress


class ParentDiscoveryAudit(PeerModel):
    mode: Literal["automatic_companies_house"] = "automatic_companies_house"
    status: Literal["disclosed", "identity_verified", "benchmark_validated"] = "disclosed"
    parent_name: str
    parent_company_number: str | None = None
    relationship: Relationship
    selection: dict = Field(default_factory=dict)
    source_gaps: list[str] = Field(default_factory=list)


LEGAL_NAME = (
    r"([A-Z0-9][A-Za-z0-9 &’'().,/-]{2,130}?\b(?:p\.?l\.?c\.?|limited|ltd\.?))(?=\s|[,;:]|$)"
)
PATTERNS = (
    (
        "ultimate",
        r"\bultimate parent (?:company(?: and controlling party)?|undertaking(?: of the company)?)\s+(?:is\s+|,\s*)",
    ),
    ("immediate", r"\b(?:the company's|its|the immediate) parent company\s*(?:is\s+|,\s*)"),
)


def disclosed_parent(filing, number, name):
    identity = filing.get("document_identity", {})
    if (
        not identity.get("verified")
        or identity.get("company_number") != number
        or identity.get("period") != filing.get("period")
    ):
        raise ValueError("Parent discovery requires verified borrower identity and period")
    found = []
    retained = []
    for suffix in ("-ocr-v5.json", "-peer-statements-v1.json"):
        path = filing_reader.CACHE / (filing["sha256"] + suffix)
        if path.exists():
            document = json.loads(path.read_text(encoding="utf-8"))
            if document.get("sha256") == filing["sha256"]:
                retained.extend(document.get("pages", []))
    pages = cached_pages({"sha256": filing["sha256"], "pages": retained})
    for page, content in sorted(pages.items()):
        text = " ".join(b["text"] for b in content["boxes"])
        for kind, prefix in PATTERNS:
            for match in re.finditer(prefix + LEGAL_NAME, text, re.I):
                before = text[max(0, match.start() - 160) : match.start()]
                # A historical/comparative mention must not define today's parent.
                if re.search(
                    r"\b(former|formerly|previously|prior periods?|last year|was|not|ceased)\b",
                    before,
                    re.I,
                ):
                    continue
                if match[0].lower().startswith("its parent") and not re.search(
                    r"\bthe company\b", before, re.I
                ):
                    continue
                parent_name = match[1].strip()
                if canonical_name(parent_name) == canonical_name(name):
                    continue
                found.append(
                    Relationship(
                        borrower_number=number,
                        borrower_name=name,
                        parent_name=parent_name,
                        kind=kind,
                        period=filing["period"],
                        url=filing["url"],
                        page=page,
                        excerpt=text[max(0, match.start() - 100) : match.end()],
                        filing_sha256=filing["sha256"],
                    )
                )
    if not found:
        return None
    preferred = [r for r in found if r.kind == "ultimate"] or found
    if len({canonical_name(r.parent_name) for r in preferred}) != 1:
        raise ValueError("Conflicting parent relationships require review")
    return preferred[0]


async def resolve_parent(relation, registry):
    result = await registry(
        "search_companies", {"query": relation.parent_name, "items_per_page": 10}
    )
    candidates = {
        item.get("company_number")
        for item in result.get("items", [])
        if canonical_name(item.get("title", "")) == canonical_name(relation.parent_name)
    }
    candidates.discard(None)
    if len(candidates) != 1:
        raise ValueError("Parent registry identity is missing or ambiguous; no fuzzy match used")
    number = candidates.pop()
    if number == relation.borrower_number:
        raise ValueError("Parent identity resolves to the borrower")
    profile = await registry("company_profile", {"company_number": number})
    if (
        profile.get("company_number") != number
        or canonical_name(profile.get("company_name", "")) != canonical_name(relation.parent_name)
        or profile.get("company_status") != "active"
    ):
        raise ValueError("Parent profile did not confirm an active exact legal identity")
    return profile


def benchmark_from_accounts(relation, profile, financials):
    number = profile["company_number"]
    filings = [
        f
        for f in financials.get("filings", [])
        if f.get("period") == relation.period.isoformat() and not f.get("parent_group_disclosure")
    ]
    if len(filings) != 1:
        raise ValueError("No unique parent filing for the borrower's reporting date")
    filing = filings[0]
    identity = filing.get("document_identity", {})
    if (
        not identity.get("verified")
        or identity.get("company_number") != number
        or identity.get("period") != filing["period"]
        or canonical_name(identity.get("company_name", ""))
        != canonical_name(profile["company_name"])
    ):
        raise ValueError("Parent filing identity or date failed verification")
    policy = load_peer_runbook("retail")[0]
    ratios, _ = measurements(number, {"filings": [filing]}, policy, reference=relation.period)
    ratios = [r for r in ratios if r.scope == "group" and r.metric == "current_ratio"]
    if len(ratios) != 1:
        raise ValueError("Parent consolidated current ratio was not validated")
    ratio = ratios[0]
    fields = {s.field: s for s in ratio.sources}
    fact = filing.get("group_figures", {}).get("total_assets")
    if not fact:
        raise ValueError("Parent consolidated total assets were not validated")
    fields["total_assets"] = source(
        filing, "total_assets", FinancialFact.model_validate(fact), "GBP"
    )
    conflicts = {tuple(c) for c in filing.get("extraction_conflicts", [])}
    if any(("group", filing["period"], field) in conflicts for field in fields):
        raise ValueError("Conflicting parent financial inputs")
    if not filing["url"].startswith(
        f"https://find-and-update.company-information.service.gov.uk/company/{number}/filing-history/"
    ):
        raise ValueError("Parent source URL does not match registry identity")
    if any(
        s.scope != "group" or s.period != relation.period or str(s.url) != filing["url"]
        for s in fields.values()
    ):
        raise ValueError("Parent inputs mix periods, sources or scopes")
    # measurements already validates any printed negative liability as a deduction.
    values = [
        TaggedFact(
            field=field,
            value=abs(s.value * s.scale) if field == "current_liabilities" else s.value * s.scale,
            source_text=s.source_text or str(s.value),
            page=s.page,
            excerpt=s.excerpt,
        )
        for field, s in fields.items()
    ]
    result = ParentBenchmark(
        source=ParentSource(
            parent_name=relation.parent_name,
            company_number=number,
            format="companies_house_pdf",
            url=filing["url"],
        ),
        relationship=relation,
        period=relation.period,
        document_sha256=filing["sha256"],
        facts=values,
    )
    if abs(result.current_ratio - ratio.value) > Decimal("0.000000001"):
        raise ValueError("Parent benchmark differs from validated calculation")
    return result


async def discover_parent_benchmark(number, name, financials, peers, registry, *, deadline):
    filings = [
        f
        for f in financials.get("filings", [])
        if not f.get("parent_group_disclosure")
        and not f.get("covered_by_comparative")
        and f.get("document_identity", {}).get("verified")
        and f.get("document_identity", {}).get("company_number") == number
        and f.get("document_identity", {}).get("period") == f.get("period")
    ]
    if not filings:
        return {}
    filing = max(filings, key=lambda f: f["period"])
    relation = disclosed_parent(filing, number, name)
    if relation is None:
        return {}
    budget = min(240, deadline - asyncio.get_running_loop().time())
    if budget <= 0:
        raise ValueError("Parent discovery budget exhausted")
    await report_progress(
        f"Verifying disclosed {relation.kind} parent: {relation.parent_name}. Borrower figures remain separate."
    )
    audit = ParentDiscoveryAudit(parent_name=relation.parent_name, relationship=relation)
    try:
        async with asyncio.timeout(budget):
            profile = await resolve_parent(relation, registry)
            audit.parent_company_number = profile["company_number"]
            audit.status = "identity_verified"
            registry_view = benchmark_registry(
                registry, profile["company_number"], [relation.period], 0, audit.selection
            )
            data = await collect_accounts(
                profile["company_number"],
                profile["company_name"],
                registry_view,
                peers.sector,
                include_notes=False,
                reuse_comparatives=False,
                coverage_targets={
                    ("group", field)
                    for field in ("current_assets", "current_liabilities", "total_assets")
                },
            )
            audit.source_gaps = [str(g)[:500] for g in data.get("gaps", [])[:8]]
            benchmark = benchmark_from_accounts(relation, profile, data)
    except (ValueError, RuntimeError, TimeoutError, OSError, KeyError, TypeError) as exc:
        reason = (
            "Parent discovery/extraction time budget exhausted"
            if isinstance(exc, TimeoutError)
            else str(exc)[:200]
        )
        return {
            "discovery": audit.model_dump(mode="json"),
            "gap": "Parent-group ratio withheld: " + reason,
        }
    audit.status = "benchmark_validated"
    comparisons = compare_parent(benchmark, peers)
    await report_progress(
        f"Validated separate parent-group current ratio for {profile['company_name']}: {benchmark.current_ratio:.2f}x."
    )
    return {
        "benchmark": benchmark.model_dump(mode="json"),
        "comparisons": [c.model_dump(mode="json") for c in comparisons],
        "discovery": audit.model_dump(mode="json"),
        "gap": ""
        if comparisons
        else "Parent-group ratio validated; no eligible peer group ratio is available for comparison.",
    }
