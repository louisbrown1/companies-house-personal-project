"""Company-only SFCR capital coverage, with QRT column and arithmetic validation.

Unsupported layouts remain gaps. No inferred underwriting/combined ratios, OCR
number repair, group substitution, or model-generated numeric inputs.
"""

import asyncio
import hashlib
import os
import re
from datetime import date
from decimal import Decimal
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .business_profiles import BusinessProfile
from .document_context import canonical_name
from .evidence_builder import append_evidence
from .pillar3 import fetch_public, page_links, publisher_matches
from .reporting_dates import date_matches, labelled_period_dates
from .research_requests import post_json, report_progress


class SolvencyRatio(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    metric: Literal["scr_coverage", "mcr_coverage"]
    company_name: str
    company_number: str = Field(pattern=r"^(?:[0-9]{8}|[A-Z]{2}[0-9]{6})$")
    period: date
    scope: Literal["company"] = "company"
    reporting_basis: Literal["SFCR eligible own funds / capital requirement"] = (
        "SFCR eligible own funds / capital requirement"
    )
    eligible_own_funds: Decimal = Field(ge=0, allow_inf_nan=False)
    capital_requirement: Decimal = Field(gt=0, allow_inf_nan=False)
    currency: Literal["GBP"] = "GBP"
    scale: Literal[1000] = 1000
    value: Decimal = Field(ge=0, allow_inf_nan=False)
    unit: Literal["percent"] = "percent"
    published_percent: Decimal = Field(ge=0, allow_inf_nan=False)
    page: int = Field(ge=1)
    excerpt: str = Field(min_length=10)
    identity_excerpt: str = Field(min_length=10)
    period_excerpt: str = Field(min_length=10)
    unit_excerpt: str = Field(min_length=10)
    document_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    identity_basis: Literal["exact legal name on SFCR cover"] = "exact legal name on SFCR cover"

    @model_validator(mode="after")
    def reconcile(self):
        expected = (100 * self.eligible_own_funds / self.capital_requirement).quantize(
            Decimal("0.01")
        )
        if self.value != expected or abs(expected - self.published_percent) > Decimal("0.02"):
            raise ValueError("Coverage must reconcile to source amounts and published percentage")
        return self


def _rows(page):
    """Native character geometry, retaining blank cells rather than shifting tiers."""
    text = page.get_textpage()
    lines = []
    try:
        for i in range(text.count_chars()):
            char = text.get_text_range(i, 1)
            if not char.strip():
                continue
            left, bottom, right, top = text.get_charbox(i)
            y = (bottom + top) / 2
            row = next((r for r in lines if abs(r[0] - y) < 3), None)
            if row is None:
                row = [y, []]
                lines.append(row)
            row[1].append((left, right, char))
    finally:
        text.close()
    result = []
    for y, chars in sorted(lines, reverse=True):
        words = []
        for left, right, char in sorted(chars):
            if words and left - words[-1][1] < 1.7:
                words[-1] = (words[-1][0], right, words[-1][2] + char)
            else:
                words.append((left, right, char))
        result.append((y, words))
    return result


def qrt_values(rows):
    """Read only the explicitly headed Total C0010 column of S/IR.23.01."""
    headers = [w for _, row in rows for w in row if w[2] == "C0010"]
    next_columns = [w for _, row in rows for w in row if w[2] == "C0020"]
    if len(headers) != 1 or len(next_columns) != 1:
        return {}
    centre = sum(headers[0][:2]) / 2
    next_centre = sum(next_columns[0][:2]) / 2
    width = next_centre - centre
    if width <= 0 or not any(
        w[2].lower() == "total" and abs(sum(w[:2]) / 2 - centre) < width / 3
        for _, row in rows
        for w in row
    ):
        return {}
    labels = {
        "R0540": "total eligible own funds to meet the scr",
        "R0550": "total eligible own funds to meet the mcr",
        "R0580": "scr",
        "R0600": "mcr",
        "R0620": "ratio of eligible own funds to scr",
        "R0640": "ratio of eligible own funds to mcr",
    }
    result = {}
    seen = set()
    for _, row in rows:
        codes = [w[2] for w in row if w[2] in labels]
        if len(codes) != 1:
            continue
        code = codes[0]
        if code in seen:
            return {}  # Duplicate tables/periods need explicit disambiguation.
        seen.add(code)
        label = " ".join(w[2] for w in row if w[1] < centre - width / 2 and w[2] != code)
        if canonical_name(label) != labels[code]:
            continue
        cells = [w[2] for w in row if centre - width / 2 <= sum(w[:2]) / 2 < centre + width / 2]
        if len(cells) != 1 or not re.fullmatch(r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?", cells[0]):
            continue
        if cells[0].endswith("%") != (code in {"R0620", "R0640"}):
            continue
        result[code] = (Decimal(cells[0].rstrip("%").replace(",", "")), " ".join(w[2] for w in row))
    return result


def extract_sfcr(data, company_name, company_number, period):
    import pypdfium2 as pdfium

    try:
        return _extract_sfcr(data, company_name, company_number, period)
    except pdfium.PdfiumError:
        return []


def _extract_sfcr(data, company_name, company_number, period):
    import pypdfium2 as pdfium

    if not data.startswith(b"%PDF"):
        return []
    with pdfium.PdfDocument(data) as pdf:
        if len(pdf) > 200:
            return []
        pages = []
        for page in pdf:
            text = page.get_textpage()
            try:
                pages.append(text.get_text_range())
            finally:
                text.close()
                page.close()
        cover = " ".join(pages[0].split())
        normal = canonical_name(cover)
        name = canonical_name(company_name)
        if (
            not re.search(r"\b" + re.escape(name) + r"\b", normal)
            or not re.search(r"solvency and financial condition report", normal)
            or re.search(r"\bgroup\b|\bconsolidated\b", normal)
        ):
            return []
        intro = " ".join(" ".join(p.split()) for p in pages[:10])
        periods = labelled_period_dates(intro)
        if not periods or periods[0] != period:
            return []
        # An explicitly printed conflicting registration number cannot be ignored.
        numbers = re.findall(
            r"(?:company|registered|registration)\s*(?:number|no\.?)\s*:?\s*([A-Z]{2}\d{6}|\d{6,8})",
            intro,
            re.I,
        )
        if numbers and company_number not in {n.upper().zfill(8) for n in numbers}:
            return []
        units = re.search(
            r"All amounts.{0,180}?Pounds Sterling.{0,80}?nearest thousand", intro, re.I
        )
        if not units:
            return []
        period_excerpt = next(
            intro[max(0, m.start() - 100) : m.end() + 40]
            for m, value in date_matches(intro)
            if value == period
        )
        digest = hashlib.sha256(data).hexdigest()
        found = {}
        for index, text in enumerate(pages):
            if not re.search(r"\b(?:S|IR)\.23\.01\.\d+", text) or "R0540" not in text:
                continue
            # Local unit/period overrides need a dedicated parser, never implicit inheritance.
            if re.search(r"\b(?:EUR|USD|million|group|consolidated)\b|€|\$", text, re.I):
                continue
            local_dates = labelled_period_dates(text)
            if local_dates and set(local_dates) != {period}:
                continue
            page = pdf[index]
            try:
                values = qrt_values(_rows(page))
            finally:
                page.close()
            for metric, codes in {
                "scr_coverage": ("R0540", "R0580", "R0620"),
                "mcr_coverage": ("R0550", "R0600", "R0640"),
            }.items():
                if not all(c in values for c in codes) or values[codes[1]][0] <= 0:
                    continue
                own, requirement, published = [values[c][0] for c in codes]
                try:
                    ratio = SolvencyRatio(
                        metric=metric,
                        company_name=company_name,
                        company_number=company_number,
                        period=period,
                        eligible_own_funds=own,
                        capital_requirement=requirement,
                        value=(100 * own / requirement).quantize(Decimal("0.01")),
                        published_percent=published,
                        page=index + 1,
                        excerpt="\n".join(values[c][1] for c in codes),
                        identity_excerpt=cover,
                        period_excerpt=period_excerpt,
                        unit_excerpt=units[0],
                        document_sha256=digest,
                    )
                except ValueError:
                    continue
                found.setdefault(metric, []).append(ratio)
        return [items[0] for items in found.values() if len(items) == 1]


async def collect_sfcr(company_name, company_number, period, known_sources=(), *, deadline=None):
    """At most six issuer pages and four PDFs; no search key required for filing links."""
    from .browser_research import discover

    remaining = (
        120 if deadline is None else min(120, deadline - asyncio.get_running_loop().time() - 30)
    )
    gap = "SFCR company capital coverage unavailable: matching identity, period, units and QRT total column were not validated."
    if remaining <= 0:
        return [], gap + " Discovery budget exhausted."
    await report_progress(
        f"{company_name}: checking issuer SFCR for {period} company capital coverage."
    )
    try:
        async with (
            asyncio.timeout(remaining),
            httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False) as client,
        ):
            seeds = list(
                dict.fromkeys(u for u in known_sources if publisher_matches(u, company_name))
            )
            if not seeds:
                key = os.getenv("TAVILY_API_KEY", "").strip()
                if key:
                    try:
                        response = await post_json(
                            client,
                            "https://api.tavily.com/search",
                            headers={"Authorization": f"Bearer {key}"},
                            json={
                                "query": f'"{company_name}" SFCR {period[:4]}',
                                "max_results": 5,
                                "search_depth": "basic",
                            },
                        )
                        response.raise_for_status()
                        seeds.extend(
                            r["url"]
                            for r in response.json().get("results", [])
                            if isinstance(r, dict)
                            and publisher_matches(r.get("url", ""), company_name)
                        )
                    except (httpx.HTTPError, ValueError, KeyError):
                        pass
                if not seeds:
                    recovered = await discover(company_name, company_number, "sfcr", period)
                    seeds.extend(p.url for p in recovered.pages)
                    seeds.extend(recovered.links)
            queue = list(dict.fromkeys(u for u in seeds if publisher_matches(u, company_name)))
            pdfs, visited = [], set()
            for _ in range(6):
                if not queue:
                    break
                url = queue.pop(0)
                if url in visited:
                    continue
                visited.add(url)
                if urlsplit(url).path.lower().endswith(".pdf"):
                    pdfs.append(url)
                    continue
                try:
                    body, url = await fetch_public(client, url, urlsplit(url).hostname)
                    for link, label in page_links(body.decode("utf-8", errors="replace"), url):
                        context = link + " " + label
                        if (
                            not publisher_matches(link, company_name)
                            or urlsplit(link).scheme != "https"
                        ):
                            continue
                        if urlsplit(link).path.lower().endswith(".pdf"):
                            if re.search(r"sfcr|solvency.{0,30}financial.condition", context, re.I):
                                pdfs.append(link)
                        elif (
                            re.search(
                                r"solvency|sfcr|disclos|investor|report|policies", context, re.I
                            )
                            and link not in visited
                            and link not in queue
                        ):
                            queue.append(link)
                    queue.sort(key=lambda u: not bool(re.search(r"sfcr|solvency|disclos", u, re.I)))
                except (httpx.HTTPError, ValueError, OSError):
                    continue
            pdfs = sorted(dict.fromkeys(pdfs), key=lambda u: period[:4] not in u)
            for url in pdfs[:4]:
                try:
                    body, url = await fetch_public(client, url, urlsplit(url).hostname)
                    ratios = await asyncio.to_thread(
                        extract_sfcr, body, company_name, company_number, period
                    )
                    if ratios:
                        missing = {"scr_coverage", "mcr_coverage"} - {r.metric for r in ratios}
                        return [
                            {"url": url, "ratios": [r.model_dump(mode="json") for r in ratios]}
                        ], (
                            "SFCR missing validated " + ", ".join(sorted(missing))
                            if missing
                            else None
                        )
                except (httpx.HTTPError, ValueError, OSError):
                    continue
    except TimeoutError:
        return [], gap + " Discovery budget exhausted."
    return [], gap


async def supplement_accounts(accounts, name, number, known_sources=(), *, deadline=None):
    """Never trigger regulatory discovery from an insurance name or SIC alone."""
    filings = accounts.get("filings", [])
    if not filings:
        return
    filing = filings[0]
    try:
        profile = BusinessProfile.model_validate(filing.get("business_profile", {}))
    except ValueError:
        return
    if not (
        profile.status == "supported"
        and profile.profile == "insurance_carrier"
        and profile.company_number == number
        and profile.period == filing["period"]
        and profile.pdf_sha256 == filing.get("sha256")
        and filing.get("document_identity", {}).get("verified")
        and filing["document_identity"].get("company_number") == number
    ):
        return
    sources = list(known_sources) + [
        s["url"] for f in filings for s in f.get("issuer_website_candidates", [])
    ]
    supplements, gap = await collect_sfcr(
        name, number, filing["period"], sources, deadline=deadline
    )
    accounts["insurance_supplements"] = supplements
    if gap:
        accounts.setdefault("gaps", []).append(gap)


def add_solvency_evidence(bundle, groups, accounts):
    for source in accounts.get("insurance_supplements", []):
        for raw in source["ratios"]:
            ratio = SolvencyRatio.model_validate(raw)
            url = source["url"] + f"#page={ratio.page}"
            eid = append_evidence(
                bundle.evidence,
                claim="insurance_solvency_ratio",
                source={"url": url, "kind": "other"},
                verbatim_excerpt=ratio.excerpt,
                structured_fact={"insurance_solvency_ratio": ratio.model_dump(mode="json")},
                confidence=0.95,
                group=groups.setdefault("insurance_ratios", []),
            )
            observation = f"Company {ratio.metric[:3].upper()} coverage at {ratio.period}: {ratio.value:.2f}%, calculated from eligible own funds of GBP {ratio.eligible_own_funds * 1000:,.0f} divided by the matching capital requirement of GBP {ratio.capital_requirement * 1000:,.0f}. Reconciles to the SFCR published percentage. This is a point-in-time capital measure, not a liquidity measure or a lending approval."
            append_evidence(
                bundle.evidence,
                claim="financial_observation",
                source={"url": url, "kind": "other"},
                verbatim_excerpt=ratio.excerpt,
                structured_fact={
                    "financial_observation": {
                        "observation": observation,
                        "period": str(ratio.period),
                        "scope": "company",
                        "inputs": [eid],
                    }
                },
                confidence=0.95,
                group=groups["financial_observations"],
            )
