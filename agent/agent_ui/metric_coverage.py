"""Scope-specific coverage of the figures requested from a verified filing."""

import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, ValidationError

from .evidence_models import FinancialFact


class MetricCoverage(BaseModel):
    company_number: str
    scope: Literal["company", "group"]
    period: date
    metric: str
    status: Literal["validated", "unlocated", "conflict", "statement_omitted"]
    page: int | None = None
    excerpt: str = ""


INCOME = {"revenue", "operating_profit", "profit_before_tax", "profit_after_tax", "interest_income"}
OMISSION = re.compile(
    r"(?:section|s\.)\s*408\b[^.!?]{0,140}?\b(?:parent company|company) "
    r"(?:has not (?:presented|prepared)|does not (?:present|prepare)) (?:its |a |the )?"
    r"(?:own |separate |individual )?(?:income statement|profit and loss account)",
    re.I,
)


def omitted_statement(document):
    from .abridged_accounts import disclosures

    for item in disclosures(document, document.get("identity", {}).get("period", "")):
        if item["topic"] == "income_statement" and item["status"] == "not_filed":
            return item["page"], item["excerpt"]
    for page in document.get("pages", []):
        boxes = page.get("boxes", [])
        for i, box in enumerate(boxes):
            if "408" not in box["text"] or box.get("score", 0) < 0.90:
                continue
            lines = [box["text"]]
            previous = box
            for following in boxes[i + 1 : i + 4]:
                x, y = following["box"][0]
                px, py = previous["box"][0]
                if following.get("score", 0) < 0.90 or abs(px - x) > 50 or not 0 < y - py < 60:
                    break
                lines.append(following["text"])
                previous = following
                if OMISSION.search(" ".join(lines)):
                    break
            excerpt = " ".join(lines)
            if OMISSION.search(excerpt):
                return page["page"], excerpt
    return None


def coverage(filing, document, number, prior=None):
    profile = filing.get("business_profile") or {}
    carrier = profile.get("status") == "supported" and profile.get("profile") == "insurance_carrier"
    metrics = {"total_assets", "profit_before_tax", "profit_after_tax"} | (
        {"interest_income", "customer_loans", "customer_deposits"}
        if filing.get("banking")
        else {"cash", "operating_cash_flow", "total_equity"}
        if carrier
        else {"revenue", "operating_profit", "current_assets", "current_liabilities"}
    )
    scopes = ["company"]
    if (
        filing.get("group_figures")
        or filing.get("group_comparatives")
        or "group" in filing.get("description", "")
    ):
        scopes.append("group")
    conflicts = {tuple(key) for key in filing.get("extraction_conflicts", [])}
    omission = omitted_statement(document)
    records = []
    for scope in scopes:
        prefix = "group_" if scope == "group" else ""
        for period, field in [(filing["period"], "figures"), (prior, "comparatives")]:
            if not period:
                continue
            facts = filing.get(prefix + field, {})
            quarantined = {m for s, p, m in conflicts if s == scope and p == period}
            for metric in sorted(metrics | set(facts) | quarantined):
                status, page, excerpt = "unlocated", None, ""
                if (scope, period, metric) in conflicts:
                    status = "conflict"
                elif metric in facts:
                    try:
                        fact = FinancialFact.model_validate(facts[metric])
                    except ValidationError:
                        fact = None
                    if fact and fact.scope == scope and str(fact.period) == period:
                        status, page, excerpt = "validated", fact.page, fact.excerpt
                elif omission and scope == "company" and metric in INCOME and field == "figures":
                    status = "statement_omitted"
                    page, excerpt = omission
                records.append(
                    MetricCoverage(
                        company_number=number,
                        period=period,
                        scope=scope,
                        metric=metric,
                        status=status,
                        page=page,
                        excerpt=excerpt,
                    )
                )
    return records


def retry_statement_pages(document, records):
    gaps = [r for r in records if r.status in {"conflict", "unlocated"}]
    ranked = []
    unresolved_titles = []
    for page in document["pages"]:
        if page["page"] not in document.get("statement_pages", []):
            continue
        header = " ".join(b["text"].lower() for b in page["boxes"][:14])
        group = bool(re.search(r"\b(?:group|consolidated)\b", header))
        company = bool(re.search(r"\bcompany\b", header))
        balance = bool(re.search(r"financial position|balance sheet", header))
        income = bool(
            re.search(r"income statement|profit (?:and|or) loss|statement of .*income", header)
        )
        priority = sum(
            1
            for r in gaps
            if (company == group or (r.scope == "group") == group)
            and ((income and r.metric in INCOME) or (balance and r.metric not in INCOME))
        )
        if priority:
            ranked.append((-priority, page["page"]))
        elif gaps and not (balance or income):
            unresolved_titles.append(page["page"])
    return [p for _, p in sorted(ranked)[:6]] if ranked else unresolved_titles[:6]


def revenue_note_pages(plan, index, scopes):
    from .page_selection import allocate_pages

    # Reserve one page per missing scope for the filing's own policy disclosure.
    # An observed scope heading supports retrieval only.
    companions = []
    for scope in sorted(scopes):
        section = next(
            (
                s
                for s in index["sections"]
                if s.get("scope_hint") == scope
                and 1 <= s["start_page"] <= s["end_page"] <= index["page_count"]
                and re.search(r"\b(accounting policies|basis of preparation)\b", s["title"], re.I)
            ),
            None,
        )
        if section:
            companions.append(
                {
                    "field_id": f"{scope}_revenue",
                    "section_id": section["section_id"],
                    "title": section["title"],
                    "pages": [section["start_page"]],
                    "selection_method": "scoped_policy_heading",
                }
            )
    reserved = {p for item in companions for p in item["pages"]}
    selected, decisions = allocate_pages(plan, index, already=reserved, budget=6, section_limit=2)
    return selected, decisions + companions


async def enrich_statement_figures(
    path,
    filing,
    document,
    number,
    company_name,
    company_type,
    prior,
    memory,
    *,
    peer_scan=False,
    targets=None,
):
    """Enrich the initial figures before selecting any coverage retries."""
    from .hybrid_accounts import enrich_filing

    await enrich_filing(filing, document, company_type, prior, memory)
    return await retry_coverage(
        path,
        filing,
        document,
        number,
        company_name,
        company_type,
        prior,
        memory,
        peer_scan=peer_scan,
        targets=targets,
    )


async def retry_coverage(
    path,
    filing,
    document,
    number,
    company_name,
    company_type,
    prior,
    memory,
    *,
    peer_scan=False,
    targets=None,
):
    import asyncio
    import logging

    from .account_fields import AccountingField
    from .document_bundle import DocumentBundle
    from .document_context import bind_document
    from .document_navigation import build_index, read_pages
    from .filing_reader import refine_note_pages
    from .hybrid_accounts import enrich_filing
    from .okf_context import load_context
    from .page_selection import RUNBOOKS, propose_plan

    records = coverage(filing, document, number, prior)
    filing["metric_coverage"] = [r.model_dump(mode="json") for r in records]
    audit = filing["coverage_retry"] = {}

    def requested(record):
        return targets is None or (
            (record.scope, record.metric) in targets and str(record.period) == filing["period"]
        )

    if targets is not None:
        audit["requested_targets"] = [
            {"scope": scope, "metric": metric} for scope, metric in sorted(targets)
        ]
    peer_fields = {
        "revenue",
        "total_assets",
        "total_equity",
        "current_assets",
        "current_liabilities",
    }
    pages = retry_statement_pages(
        document,
        [r for r in records if requested(r) and (not peer_scan or r.metric in peer_fields)],
    )
    audit["statement_pages"] = pages
    if pages:
        try:
            refined = await asyncio.to_thread(refine_note_pages, path, document, pages)
        except Exception as exc:
            audit["ocr_error"] = type(exc).__name__
            refined = document
        refined = bind_document(refined, company_name, number, filing["period"])
        filing["refined_document_identity"] = refined["identity"]
        if not refined["identity"]["verified"]:
            filing["document_identity"] = refined["identity"]
            for key in ("figures", "comparatives", "group_figures", "group_comparatives"):
                filing[key] = {}
            filing["metric_coverage"] = []
            return False
        document = refined
        if "ocr_error" not in audit:
            await enrich_filing(
                filing, {**document, "statement_pages": pages}, company_type, prior, memory
            )
        records = coverage(filing, document, number, prior)
        filing["metric_coverage"] = [r.model_dump(mode="json") for r in records]
    missing = [
        r
        for r in records
        if requested(r) and r.metric == "revenue" and r.status in {"unlocated", "statement_omitted"}
    ]
    if missing:
        fields = [
            AccountingField(
                field_id=f"{scope}_revenue",
                description=f"Find {scope} turnover or revenue disclosures, sales notes and basis of preparation including explicit omission of the company's own income statement.",
                evidence_kind="dated scoped table or explicit exemption",
            )
            for scope in sorted({r.scope for r in missing})
        ]
        try:
            index = await asyncio.to_thread(build_index, path, document)
            with DocumentBundle(document) as bundle:
                index = bundle.navigation(index)
                plan, audit["note_plan"] = await propose_plan(
                    index, fields, load_context(company_type, root=RUNBOOKS)
                )
            selected, audit["note_sections"] = revenue_note_pages(
                plan, index, {r.scope for r in missing}
            )
            audit["note_pages"] = selected
            notes = await asyncio.to_thread(read_pages, path, document, selected)
            apply_revenue_notes(filing, notes, missing)
            by_page = {p["page"]: p for p in document["pages"] + notes}
            document = {**document, "pages": list(by_page.values())}
        except Exception as exc:
            audit["note_error"] = type(exc).__name__
            logging.getLogger(__name__).warning(
                "Revenue-note retrieval failed (%s)", type(exc).__name__
            )
    filing["metric_coverage"] = [
        r.model_dump(mode="json") for r in coverage(filing, document, number, prior)
    ]
    return True


def apply_revenue_notes(filing, pages, missing):
    from .figure_extraction import normalise, number, rows_from_boxes
    from .scoped_accounts import column_headers, right

    for record in missing:
        matches = []
        for page in pages:
            boxes = page["boxes"]
            titles = [
                b
                for b in boxes
                if re.fullmatch(r"(?:\d+ )?(?:revenue|turnover)", normalise(b["text"]))
                and b["box"][0][1] < 220
            ]
            if len(titles) != 1:
                continue
            columns = column_headers(boxes, titles[0]["box"][0][1])
            for col in columns:
                if (col["scope"], col["year"], col["day_month"]) != (
                    record.scope,
                    str(record.period.year),
                    (record.period.day, record.period.strftime("%B").lower()),
                ):
                    continue
                for row in rows_from_boxes(boxes):
                    if row["y"] <= col["y"]:
                        continue
                    labels = [b for b in row["cells"] if right(b) < columns[0]["x"] - 100]
                    label = normalise(" ".join(b["text"] for b in labels))
                    if label not in {"total turnover", "total revenue"} or any(
                        b["score"] < 0.94 for b in labels
                    ):
                        continue
                    cells = [b for b in row["cells"] if abs(right(b) - col["x"]) < col["tolerance"]]
                    if len(cells) != 1 or cells[0]["score"] < 0.96:
                        continue
                    try:
                        value = number(cells[0]["text"])
                    except ValueError:
                        continue
                    matches.append(
                        dict(
                            value=str(value),
                            currency="GBP",
                            scale=col["scale"],
                            period=str(record.period),
                            scope=record.scope,
                            page=page["page"],
                            source_label=label,
                            source_text=cells[0]["text"],
                            excerpt=" | ".join(b["text"] for b in row["cells"]),
                            method="Published revenue note total with explicit scope and date column",
                        )
                    )
        if matches:
            key = ("group_" if record.scope == "group" else "") + (
                "figures" if str(record.period) == filing["period"] else "comparatives"
            )
            if len({FinancialFact.model_validate(m).value * m["scale"] for m in matches}) == 1:
                filing.setdefault(key, {})["revenue"] = matches[0]
            else:
                filing.setdefault("extraction_conflicts", []).append(
                    [record.scope, str(record.period), "revenue"]
                )
