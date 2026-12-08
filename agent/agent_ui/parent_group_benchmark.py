"""Separately identified parent consolidations; never borrower financial facts."""

import asyncio
import hashlib
import io
import json
import os
import re
import xml.etree.ElementTree as ET
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import Field, HttpUrl, computed_field, model_validator

from . import filing_reader
from .document_navigation import cached_pages
from .peer_models import PeerMeasurement, PeerModel
from .pillar3 import MAX_PDF_BYTES, fetch_public

IX = "{http://www.xbrl.org/2013/inlineXBRL}"
X = "{http://www.xbrl.org/2003/instance}"
SOURCES = Path(__file__).parent / "knowledge/parent_group_sources.json"


def compact(text):
    return re.sub(r"[^a-z0-9]", "", text.lower())


class ParentSource(PeerModel):
    parent_name: str = Field(min_length=5)
    lei: str | None = Field(default=None, pattern=r"^[A-Z0-9]{20}$")
    company_number: str | None = Field(default=None, pattern=r"^(?:[0-9]{8}|[A-Z]{2}[0-9]{6})$")
    format: Literal["ixbrl", "companies_house_pdf"] = "ixbrl"

    @model_validator(mode="after")
    def source_identity(self):
        if self.format == "ixbrl" and not self.lei:
            raise ValueError("Tagged source requires a parent LEI")
        if self.format == "companies_house_pdf" and not self.company_number:
            raise ValueError("Registry source requires a parent company number")
        return self

    url: HttpUrl


class Relationship(PeerModel):
    borrower_number: str
    borrower_name: str
    parent_name: str
    kind: Literal["ultimate", "immediate"] = "ultimate"
    period: date
    url: HttpUrl
    page: int = Field(ge=1)
    excerpt: str
    filing_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class TaggedFact(PeerModel):
    field: Literal["current_assets", "current_liabilities", "total_assets"]
    value: Decimal = Field(gt=0)
    unit: Literal["GBP"] = "GBP"
    fact_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.-]+$")
    page: int | None = Field(default=None, ge=1)
    excerpt: str | None = None
    source_text: str
    scope: Literal["group"] = "group"

    @model_validator(mode="after")
    def source_location(self):
        if not self.fact_id and not (self.page and self.excerpt):
            raise ValueError("Fact requires a tagged ID or a cited PDF page")
        return self


class ParentBenchmark(PeerModel):
    source: ParentSource
    relationship: Relationship
    period: date
    document_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    scope: Literal["parent_group"] = "parent_group"
    facts: list[TaggedFact]

    @model_validator(mode="after")
    def consistent(self):
        if compact(self.source.parent_name) != compact(self.relationship.parent_name):
            raise ValueError("Parent relationship does not match reporting entity")
        if self.period != self.relationship.period:
            raise ValueError("Parent benchmark must match the borrower filing period")
        if sorted(f.field for f in self.facts) != [
            "current_assets",
            "current_liabilities",
            "total_assets",
        ]:
            raise ValueError("Require one fact per benchmark field")
        if self.amount("current_assets") > self.amount("total_assets"):
            raise ValueError("Current assets exceed total assets")
        return self

    def amount(self, field):
        return next(f.value for f in self.facts if f.field == field)

    @computed_field
    @property
    def current_ratio(self) -> Decimal:
        return self.amount("current_assets") / self.amount("current_liabilities")


class ParentComparison(PeerModel):
    parent: ParentBenchmark
    peer_name: str
    peer: PeerMeasurement

    @model_validator(mode="after")
    def compatible(self):
        if self.peer.scope != "group" or self.peer.metric != "current_ratio":
            raise ValueError("Parent benchmark requires a group current ratio")
        if abs((self.parent.period - self.peer.period).days) > 93:
            raise ValueError("Incompatible reporting periods")
        if self.peer.company_number in {
            self.parent.relationship.borrower_number,
            self.parent.source.company_number,
        }:
            raise ValueError("Borrower or parent is not an external benchmark")
        return self

    @computed_field
    @property
    def difference(self) -> Decimal:
        return self.parent.current_ratio - self.peer.value


def relationship(filing, number, name, parent_name):
    identity = filing.get("document_identity", {})
    if (
        not identity.get("verified")
        or identity.get("company_number") != number
        or identity.get("period") != filing["period"]
    ):
        raise ValueError("Borrower filing identity is not verified")
    pages = cached_pages({"sha256": filing["sha256"], "pages": []})
    # Bind an explicit present-tense relationship, not a corporate name mentioned elsewhere.
    pattern = re.compile(
        r"\b(?:the )?ultimate parent (?:company(?: and controlling party)?|undertaking of the company) is\s+([^\n.]{5,180})",
        re.I,
    )
    for page, data in sorted(pages.items()):
        text = " ".join(b["text"] for b in data["boxes"])
        for match in pattern.finditer(text):
            tail = compact(match[1])
            expected = compact(parent_name)
            if (
                tail == expected
                or tail.startswith(expected + "which")
                or tail.startswith(expected + "who")
            ):
                return Relationship(
                    borrower_number=number,
                    borrower_name=name,
                    parent_name=parent_name,
                    period=filing["period"],
                    url=filing["url"],
                    page=page,
                    excerpt=match[0],
                    filing_sha256=filing["sha256"],
                )
    raise ValueError("No explicit current parent relationship in the verified borrower filing")


def parse_benchmark(data, source, relation):
    """Read standard tagged facts only when identity, date, unit and visible group heading agree."""
    if len(data) > MAX_PDF_BYTES or re.search(rb"<!\s*(?:DOCTYPE|ENTITY)", data, re.I):
        raise ValueError("Unsafe or oversized iXBRL document")
    namespaces = {}
    for _, (prefix, uri) in ET.iterparse(io.BytesIO(data), events=["start-ns"]):
        if prefix in namespaces and namespaces[prefix] != uri:
            raise ValueError("Ambiguous namespace binding")
        namespaces[prefix] = uri
    root = ET.fromstring(data)
    parents = {child: node for node in root.iter() for child in node}
    ids = {}
    for node in root.iter():
        if key := node.get("id"):
            if key in ids:
                raise ValueError("Duplicate source identifier")
            ids[key] = node

    def concept(node):
        prefix, _, local = node.get("name", "").partition(":")
        uri = namespaces.get(prefix, "")
        return (
            local
            if re.fullmatch(r"https?://xbrl\.ifrs\.org/taxonomy/\d{4}-\d{2}-\d{2}/ifrs-full", uri)
            else ""
        )

    def context(node, instant=True):
        ctx = ids.get(node.get("contextRef"))
        if ctx is None or ctx.tag != X + "context":
            return False
        identifier = ctx.find(f"{X}entity/{X}identifier")
        period = ctx.find(f"{X}period/{X}{'instant' if instant else 'endDate'}")
        return (
            identifier is not None
            and identifier.text == source.lei
            and identifier.get("scheme") == "http://standards.iso.org/iso/17442"
            and period is not None
            and period.text == relation.period.isoformat()
            and ctx.find(f"{X}entity/{X}segment") is None
            and ctx.find(X + "scenario") is None
        )

    names = [
        n
        for n in root.iter(IX + "nonNumeric")
        if concept(n) == "NameOfReportingEntityOrOtherMeansOfIdentification" and context(n, False)
    ]
    if not names or any(
        compact("".join(n.itertext())) != compact(source.parent_name) for n in names
    ):
        raise ValueError("Parent reporting name or LEI/date not verified")
    wanted = {
        "CurrentAssets": "current_assets",
        "CurrentLiabilities": "current_liabilities",
        "Assets": "total_assets",
    }
    found = {}
    for node in root.iter(IX + "nonFraction"):
        field = wanted.get(concept(node))
        if not field or not context(node):
            continue
        ancestor = node
        group = False
        for _ in range(9):
            ancestor = parents.get(ancestor)
            if ancestor is None:
                break
            text = "".join(ancestor.itertext())
            if len(text) > 20000:
                break
            if any(
                compact("".join(part.itertext()))
                in {"consolidatedstatementoffinancialposition", "consolidatedbalancesheet"}
                for part in ancestor.iter()
            ):
                group = True
                break
        if not group:
            continue
        unit = ids.get(node.get("unitRef"))
        measure = unit.find(X + "measure") if unit is not None else None
        prefix, _, currency = (
            (measure.text or "").partition(":") if measure is not None else ("", "", "")
        )
        if (
            unit is None
            or len(unit) != 1
            or namespaces.get(prefix) != "http://www.xbrl.org/2003/iso4217"
            or currency != "GBP"
        ):
            raise ValueError("Unsupported benchmark currency")
        scale = node.get("scale", "0")
        fmt_prefix, _, fmt = node.get("format", "").partition(":")
        if (
            fmt != "num-dot-decimal"
            or not namespaces.get(fmt_prefix, "").startswith(
                "http://www.xbrl.org/inlineXBRL/transformation/"
            )
            or not re.fullmatch(r"[0-9]", scale)
            or node.get("sign")
            or node.get("continuedAt")
            or node.get("escape")
        ):
            raise ValueError("Unsupported numeric transformation")
        raw = "".join(node.itertext())
        token = re.sub(r"\s", "", raw)
        if not re.fullmatch(r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?", token):
            raise ValueError("Invalid tagged number")
        fact = TaggedFact(
            field=field,
            value=Decimal(token.replace(",", "")) * 10 ** int(scale),
            fact_id=node.get("id"),
            source_text=raw,
        )
        if field in found and found[field].value != fact.value:
            raise ValueError("Conflicting tagged facts")
        found[field] = fact
    return ParentBenchmark(
        source=source,
        relationship=relation,
        period=relation.period,
        document_sha256=hashlib.sha256(data).hexdigest(),
        facts=list(found.values()),
    )


def compare_parent(parent, peers):
    """Context benchmarks only for peers already admitted by the borrower workflow."""
    admitted = {c.peer.company_number for c in peers.comparisons}
    names = {p.company_number: p.company_name for p in peers.peers}
    measures = [*peers.standalone_measurements, *(c.peer for c in peers.comparisons)]
    result, seen = [], set()
    for item in measures:
        if (
            item.company_number not in admitted
            or item.company_number in seen
            or item.company_number == parent.source.company_number
            or item.scope != "group"
            or item.metric != "current_ratio"
        ):
            continue
        assets = [
            s.value * s.scale
            for snap in peers.financial_snapshots
            if snap.company_number == item.company_number
            for s in snap.sources
            if s.scope == "group" and s.field == "total_assets" and s.period == item.period
        ]
        if (
            len(assets) != 1
            or min(assets[0], parent.amount("total_assets")) <= 0
            or max(assets[0], parent.amount("total_assets"))
            / min(assets[0], parent.amount("total_assets"))
            > 10
        ):
            continue
        if abs((parent.period - item.period).days) > 93:
            continue
        peer = PeerMeasurement.model_validate(
            item.model_dump(exclude={"company_name", "withholding_reason", "omission_page"})
        )
        result.append(
            ParentComparison(parent=parent, peer_name=names[item.company_number], peer=peer)
        )
        seen.add(item.company_number)
    return result


async def collect_parent_benchmark(
    number, name, financials, peers, *, deadline, registry_tool=None
):
    config_path = Path(os.getenv("PARENT_GROUP_SOURCES_FILE", str(SOURCES)))
    try:
        config = (
            json.loads(config_path.read_text(encoding="utf-8")).get(number)
            if config_path.exists()
            else None
        )
        if not config:
            if registry_tool is None or peers.sector not in {"retail", "trading"}:
                return {}
            from .parent_discovery import discover_parent_benchmark

            return await discover_parent_benchmark(
                number, name, financials, peers, registry_tool, deadline=deadline
            )
        source = ParentSource.model_validate(config)
        filing = max(financials["filings"], key=lambda f: f["period"])
        relation = relationship(filing, number, name, source.parent_name)
        budget = min(60, deadline - asyncio.get_running_loop().time())
        if budget <= 0:
            raise ValueError("Parent benchmark time budget exhausted")
        async with asyncio.timeout(budget):
            key = hashlib.sha256(str(source.url).encode()).hexdigest()
            path = filing_reader.CACHE / (key + "-parent-ixbrl.xhtml")
            if path.exists() and path.stat().st_size <= MAX_PDF_BYTES:
                data = path.read_bytes()
            else:
                async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
                    data, _ = await fetch_public(
                        client,
                        str(source.url),
                        urlsplit(str(source.url)).hostname,
                        max_bytes=MAX_PDF_BYTES,
                    )
            benchmark = await asyncio.to_thread(parse_benchmark, data, source, relation)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        comparisons = compare_parent(benchmark, peers)
        return {
            "benchmark": benchmark.model_dump(mode="json"),
            "comparisons": [c.model_dump(mode="json") for c in comparisons],
            "gap": ""
            if comparisons
            else "No eligible, similarly sized peer group current ratio is available for this dated parent benchmark.",
        }
    except (
        ValueError,
        KeyError,
        RuntimeError,
        TypeError,
        OSError,
        httpx.HTTPError,
        TimeoutError,
        ET.ParseError,
    ) as exc:
        return {"gap": "Parent-group benchmark unavailable: " + str(exc)[:200]}


def render_parent_benchmark(groups):
    data = groups.get("parent_group_benchmark")
    if not data:
        return []
    lines = ["## Separately identified parent-group benchmark", ""]
    if not data.get("benchmark"):
        if data.get("discovery"):
            from .parent_discovery import ParentDiscoveryAudit

            audit = ParentDiscoveryAudit.model_validate(data["discovery"])
            name = audit.parent_name.replace("|", "\\|").replace("<", "&lt;")
            lines += [
                f"Disclosed {audit.relationship.kind} parent: **{name}**. [Borrower relationship, p{audit.relationship.page}]({audit.relationship.url}#page={audit.relationship.page}).",
                "",
            ]
            if audit.parent_company_number:
                lines += [
                    f"Registry identity verified: [{audit.parent_company_number}](https://find-and-update.company-information.service.gov.uk/company/{audit.parent_company_number}). Parent financial figures remain unvalidated and have not been added to the borrower accounts.",
                    "",
                ]
        return lines + [data["gap"], ""]
    # Computed outputs are regenerated when reading the serialized contract.
    b = ParentBenchmark.model_validate(
        {k: v for k, v in data["benchmark"].items() if k != "current_ratio"}
    )

    def safe(value):
        return str(value).replace("|", "\\|").replace("\n", " ").replace("<", "&lt;")

    lines += [
        f"**{safe(b.source.parent_name)} — consolidated group** ({'LEI ' + b.source.lei if b.source.lei else 'company ' + b.source.company_number}). This is the borrower's {b.relationship.kind} parent, not {safe(b.relationship.borrower_name)}'s own consolidation. [Parent relationship, borrower filing p{b.relationship.page}]({b.relationship.url}#page={b.relationship.page}).",
        "",
        "The figures provide wider-group context. They do not establish a parent guarantee or that group liquidity is available to the borrower. Group business perimeters differ; this is not an additional borrower-level peer admission.",
        "",
        "| Reporting entity and scope | Period end | Current assets (£m) | Current liabilities (£m) | Current ratio |",
        "| --- | --- | ---: | ---: | ---: |",
    ]
    facts = {f.field: f for f in b.facts}

    def fact_link(field):
        fact = facts[field]
        fragment = fact.fact_id or f"page={fact.page}"
        return f"{b.source.url}#{fragment}"

    lines += [
        f"| {safe(b.source.parent_name)} — parent group | {b.period} | [{b.amount('current_assets') / 1000000:,.1f}]({fact_link('current_assets')}) | [{b.amount('current_liabilities') / 1000000:,.1f}]({fact_link('current_liabilities')}) | {b.current_ratio:.2f}× |"
    ]
    for item in data.get("comparisons", []):
        peer = PeerMeasurement.model_validate(item["peer"])
        c = ParentComparison(parent=b, peer_name=item["peer_name"], peer=peer)
        values = {s.field: s for s in peer.sources}

        def cell(field):
            s = values[field]
            return f"[{abs(s.value * s.scale) / 1000000:,.1f}]({s.url}#page={s.page})"

        lines += [
            f"| {safe(c.peer_name)} — group | {peer.period} | {cell('current_assets')} | {cell('current_liabilities')} | {peer.value:.2f}× |"
        ]
    lines += [""]
    for item in data.get("comparisons", []):
        peer = PeerMeasurement.model_validate(item["peer"])
        lines += [
            f"The parent group's current ratio is {b.current_ratio - peer.value:+.2f}× relative to {safe(item['peer_name'])}'s group ratio. This balance-sheet measure is not a cash-flow forecast or an approval conclusion.",
            "",
        ]
    if data.get("gap"):
        lines += [safe(data["gap"]), ""]
    return lines
