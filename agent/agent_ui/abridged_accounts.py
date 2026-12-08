"""Source-bound context for unaudited small-company statements, not issuer overrides."""

import re

from pydantic import BaseModel, ConfigDict


class FilingDisclosure(BaseModel):
    model_config = ConfigDict(extra="forbid")
    topic: str
    page: int
    period: str
    scope: str = "company"
    excerpt: str
    status: str = "disclosed"


def page_text(page):
    from .figure_extraction import rows_from_boxes

    return "\n".join(
        " | ".join(b["text"] for b in r["cells"]) for r in rows_from_boxes(page["boxes"])
    )


def company_scope(document):
    """Require issuer-bound abridged cover and company statutory declaration.

    A company name on its own is not scope evidence. Group statement headings
    veto this document-wide fallback; explicit scope readers retain precedence.
    """
    from .document_context import canonical_name

    identity = document.get("identity", {})
    if not identity.get("verified") or identity.get("contradictions"):
        return []
    name = canonical_name(identity.get("company_name", "")).replace(" ", "")
    if not name:
        return []
    pages = document["pages"]
    for page in pages:
        for b in page["boxes"]:
            if re.search(
                r"\b(?:group|consolidated)\s+(?:balance sheet|financial statements|accounts|statement of financial position)\b",
                b["text"],
                re.I,
            ):
                return []
    covers = [
        p
        for p in pages
        if p["page"] <= 2
        and any(canonical_name(b["text"]).replace(" ", "") == name for b in p["boxes"])
        and re.search(r"unaudited\s+(?:abridged|abbreviated)\s+accounts", page_text(p), re.I)
    ]
    if not covers:
        return []
    for page in pages:
        if not any(canonical_name(b["text"]).replace(" ", "") == name for b in page["boxes"]):
            continue
        text = page_text(page)
        if (
            re.search(r"company was entitled to exemption under section 477", text, re.I)
            and re.search(
                r"members have agreed to the preparation of abridged accounts", text, re.I
            )
            and re.search(r"small companies", text, re.I)
        ):
            return [
                {
                    "id": f"abridged-p{page['page']}",
                    "scope": "company",
                    "page": page["page"],
                    "text": text,
                    "kind": "issuer_abridged_statutory_declaration",
                }
            ]
    return []


def disclosures(document, period):
    if not company_scope(document):
        return []
    result = []
    topics = {
        "employees": r"\b\d+\.\s*Employees\b",
        "intangible_assets": r"\b\d+\.\s*Intangible Assets\b",
        "revaluation_reserve": r"\b\d+\.\s*Revaluation reserve\b",
        "director_loans": r"\b\d+\.\s*Loans to directors\b",
        "long_term_creditors": r"\b\d+\.\s*Creditors: amounts falling due after more than one year",
        "investments": r"\b\d+\.\s*Fixed investments\b",
    }
    for page in document["pages"]:
        text = page_text(page)
        omission = re.search(
            r"The directors have chosen to not file a copy of the company.s profit\s*&\s*loss account\.",
            text,
            re.I,
        )
        if omission:
            result.append(
                FilingDisclosure(
                    topic="income_statement",
                    page=page["page"],
                    period=period,
                    excerpt=omission[0],
                    status="not_filed",
                ).model_dump()
            )
        for topic, pattern in topics.items():
            match = re.search(pattern, text, re.I)
            if match:
                result.append(
                    FilingDisclosure(
                        topic=topic,
                        page=page["page"],
                        period=period,
                        excerpt=text[match.start() :][:1800],
                    ).model_dump()
                )
    return result
