"""Business and peer disclosures from identity-checked Companies House filings."""

import re

from . import figure_extraction, filing_reader

RELATION = re.compile(
    r"\b(?:competitors?|competes? with|competition from|(?:operating |commercial )?peers?|peer (?:group|companies|set)|market rivals?)\b",
    re.I,
)
ACTIVITY = re.compile(
    r"\b(?:principal activit(?:y|ies)|business model|operat(?:es|ing) (?:in|across)|customers?|consumers?|retailers?|shoppers?|supermarkets?|wholesale supply|retail outlets?|food.on.the.go|products? (?:include|range))\b",
    re.I,
)


RETAIL_RANGES = {
    "food": r"\b(?:food|groceries|grocery)\b",
    "bakery": r"\b(?:bakery|bread|pastries|pastry|pies|baked goods)\b",
    "clothing": r"\b(?:clothing|apparel|fashion)\b",
    "beauty": r"\b(?:beauty|cosmetics)\b",
    "homewares": r"\b(?:homewares|homeware|furniture|housewares)\b",
    "garden": r"\b(?:garden|gardening)\b",
    "electronics": r"\b(?:electronics|appliances)\b",
}


def retail_ranges(sentence):
    return {name for name, pattern in RETAIL_RANGES.items() if re.search(pattern, sentence, re.I)}


def merchandise_categories(sentence):
    """Bind the merchandise phrase to a retail offering, excluding incidental mentions."""
    if re.search(
        r"\b(?:previously|formerly|discontinued|not|never|wholesale|supplier|donat\w*|acqui\w*|experience|competitor|subsidiary|lease|pension|inflation)\b",
        sentence,
        re.I,
    ):
        return set()
    assortment = re.search(
        r"(?:in[- ]store merchandising|space allocation|volume growth|sales growth).{0,150}?"
        r"(?:categories|ranges)(?:\s+(?:like|include|including)|,?\s+specifically)\s+"
        r"([a-z ,&-]{3,100}?)(?:\s+(?:are|were|have|to)\b|[.;]|$)",
        sentence,
        re.I,
    )
    categories = retail_ranges(assortment[1]) if assortment else set()
    for category, pattern in RETAIL_RANGES.items():
        if re.search(
            r"(?:\b(?:we|our stores|the company|the group) (?:sell[s]?|offer[s]?|retail[s]?|stock[s]?)|\bour (?:range|sales) of)\s+(?:[\w&,-]+\s+){0,7}(?:"
            + pattern
            + r")",
            sentence,
            re.I,
        ) or re.search(
            r"(?:"
            + pattern
            + r")(?:[ ,]+[\w&-]+){0,6}\s+retailers?\b|(?:"
            + pattern
            + r") sales (?:increased|grew|rose|fell|declined)",
            sentence,
            re.I,
        ):
            categories.add(category)
    return categories


def operating_geographies(sentence):
    """Geographic sales/operations evidence, not registration, sourcing or standards."""
    if re.search(
        r"\b(?:formerly|previously|no longer|does not|do not|never)\b|registered office|incorporated",
        sentence,
        re.I,
    ):
        return set()
    actor = r"\b(?:we|the company|the group|our (?:stores|shops|sales|business|operations))\b"
    operation = r"\b(?:operat\w*|retail\w*|sell|sells|selling|sold|stores?|shops?|manufactur\w*|provid\w*)\b"
    uk = r"(?:\bUK\b|United Kingdom|Britain|British)"
    # Country must belong to an actual operating/sales clause, not incidental prose.
    clauses = re.split(r"[;]|,(?=\s*(?:a significant|whereas|while))", sentence)
    for clause in clauses:
        if re.search(
            r"certification|\bstandards?\b|\bsuppliers?\b|\bsourcing\b|\bpurchases?\b|\bprocurement\b",
            clause,
            re.I,
        ):
            continue
        if re.search(actor, clause, re.I):
            codes = {
                code
                for code, pattern in {
                    "uk": uk,
                    "international": r"\b(?:internationally|international|globally|global|worldwide|overseas)\b",
                }.items()
                if re.search(operation + r".{0,130}" + pattern, clause, re.I)
            }
            if codes:
                return codes
        if re.search(r"\bcompany['’]s sales\b.{0,65}\bcustomers? in (?:the )?" + uk, clause, re.I):
            return {"uk"}
        if re.search(actor, clause, re.I) and re.search(
            uk + r"['’]s leading.{0,90}\bretailers?\b", clause, re.I
        ):
            return {"uk"}
    return set()


def disclosure_passages(path, document):
    """Scan native text and existing OCR. Keep page numbers and literal wording."""
    import pypdfium2 as pdfium

    if not document.get("identity", {}).get("verified"):
        return []
    from .document_navigation import cached_pages
    from .insurer_overlap import INSURER_CUES, insurer_cues, retain_insurer_passages

    ocr = (
        cached_pages(document)
        if document.get("sha256")
        else {page["page"]: page for page in document["pages"]}
    )
    keywords = {"peers": RELATION, "activity": ACTIVITY}
    found = {k: [] for k in keywords}
    merchandise = {}
    geography = {}
    insurance = []
    with (
        filing_reader.cancellable_ocr_lock(filing_reader.OCR_LOCK),
        pdfium.PdfDocument(path) as pdf,
    ):
        for index in range(min(len(pdf), filing_reader.MAX_PAGES)):
            filing_reader.check_filing()
            page = pdf[index]
            try:
                layer = page.get_textpage()
                try:
                    text = layer.get_text_bounded()
                finally:
                    layer.close()
            finally:
                page.close()
            if len(text.strip()) < 100:
                boxes = ocr.get(index + 1, {}).get("boxes", [])
                text = " ".join(
                    b["text"]
                    for r in figure_extraction.rows_from_boxes(boxes)
                    for b in r["cells"]
                    if b.get("score", 1) >= 0.8
                )
            text = " ".join(text.split())
            for sentence in re.split(r"(?<=[.!?])\s+", text):
                if 12 <= len(sentence) <= 700:
                    cues = insurer_cues(
                        sentence,
                        {
                            code
                            for code, pattern in INSURER_CUES.items()
                            if re.search(pattern, sentence, re.I)
                        },
                    )
                    if cues and not any(item["text"] == sentence for item in insurance):
                        insurance.append(
                            {"page": index + 1, "kind": "insurance_activity", "text": sentence}
                        )
                        insurance = retain_insurer_passages(insurance)
                if 12 <= len(sentence) <= 700:
                    for code in operating_geographies(sentence):
                        record = {
                            "page": index + 1,
                            "kind": "operating_geography",
                            "text": sentence,
                        }

                        def quality(item):
                            return (
                                bool(
                                    re.search(
                                        r"company['’]s sales.{0,65}customers? in",
                                        item["text"],
                                        re.I,
                                    )
                                ),
                                -len(item["text"]),
                            )

                        if code not in geography or quality(record) > quality(geography[code]):
                            geography[code] = record
                if 12 <= len(sentence) <= 700 and retail_ranges(sentence):
                    for category in sorted(merchandise_categories(sentence)):
                        merchandise.setdefault(
                            category, {"page": index + 1, "kind": "merchandise", "text": sentence}
                        )
            for kind, cue in keywords.items():
                if len(found[kind]) >= 12:
                    continue
                for match in cue.finditer(text):
                    left = max(0, match.start() - 170)
                    right = min(len(text), match.end() + 370)
                    excerpt = text[left:right].strip()
                    if len(excerpt) >= 24:
                        found[kind].append({"page": index + 1, "kind": kind, "text": excerpt})
                        break
    return (
        found["peers"]
        + found["activity"]
        + list(merchandise.values())
        + list(geography.values())
        + insurance
    )


def screen_activity_document(path, identity, period):
    """Verify the filing period before screening its business activity."""
    import hashlib
    import json

    import pypdfium2 as pdfium

    from .document_context import bind_document
    from .document_discovery import contents_entries, infer_offset
    from .document_navigation import read_pages

    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with (
        filing_reader.cancellable_ocr_lock(filing_reader.OCR_LOCK),
        pdfium.PdfDocument(path) as pdf,
    ):
        count = len(pdf)
    if not 0 < count <= filing_reader.MAX_PAGES:
        raise ValueError("Unsupported document length")
    baseline = filing_reader.CACHE / (digest + "-ocr-v5.json")
    document = json.loads(baseline.read_text(encoding="utf-8")) if baseline.exists() else {}
    document.update(
        sha256=digest,
        page_count=count,
        registry_binding={
            "source": "companies_house_filing_history",
            "company_number": identity.company_number,
            "period": period,
        },
    )
    document.setdefault("pages", [])
    # Keep any already-read statements available for identity and period validation.
    pages = {p["page"]: p for p in document["pages"]}

    def read_target_pages(numbers):
        missing = []
        with (
            filing_reader.cancellable_ocr_lock(filing_reader.OCR_LOCK),
            pdfium.PdfDocument(path) as pdf,
        ):
            for n in numbers:
                filing_reader.check_filing()
                if n in pages:
                    continue
                page = pdf[n - 1]
                try:
                    boxes = filing_reader.native_page_boxes(page)
                finally:
                    page.close()
                if boxes:
                    pages[n] = {"page": n, "boxes": boxes}
                else:
                    missing.append(n)
        if missing:
            for page in read_pages(path, document, missing):
                pages[page["page"]] = page
        document["pages"] = list(pages.values())

    opening = range(1, min(count, 5) + 1)
    read_target_pages(opening)
    document = bind_document(document, identity.company_name, identity.company_number, period)
    binding = document["identity"]
    if (
        binding["checks"]["cover_name"]
        and not binding["checks"]["period"]
        and not binding["contradictions"]
    ):
        # Reuse financial extraction's contents navigation and bounded heading scan.
        # A year on the cover does not establish the period of a dated statement.
        statements = filing_reader.read_statement_pages(path, peer_scan=True)
        pages.update({page["page"]: page for page in statements["pages"]})
        document.update(
            pages=list(pages.values()),
            statement_pages=statements["statement_pages"],
            identity_pages=statements.get("identity_pages", []),
        )
        document = bind_document(document, identity.company_name, identity.company_number, period)
    if not document["identity"]["verified"]:
        raise ValueError("Filing identity or period unverified in screening pages")
    offset = infer_offset(document["pages"])
    targets = [
        e["printed_page"] + offset
        for e in contents_entries(document)
        if re.search(
            r"principal activit|business model|strategic report|directors.? report|business overview",
            e["title"],
            re.I,
        )
        and 1 <= e["printed_page"] + offset <= count
    ]
    read_target_pages(list(dict.fromkeys(targets))[:2])
    passages = disclosure_passages(path, document)
    activities = [item for item in passages if item["kind"] == "activity"]
    number = document["identity"]["company_number"]
    records = [
        {**item, "source_id": f"filing_{number}_activity_{i}"}
        for i, item in enumerate(activities[:10])
    ]
    records.extend(
        item
        for item in passages
        if item["kind"] in {"merchandise", "insurance_activity", "operating_geography"}
    )
    from .browser_research import document_issuer_links

    records.extend(
        {**item, "kind": "issuer_website", "text": item["excerpt"]}
        for item in document_issuer_links(document, identity.company_name)
    )
    return document["identity"], records


async def screen_filing(identity, item):
    import asyncio
    import os

    from .filing_budget import filing_budget

    period = item["description_values"]["made_up_date"]
    transaction = item["transaction_id"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", transaction):
        raise ValueError("Invalid filing identifier")
    async with filing_budget(
        f"{identity.company_name} {period} peer screening",
        max(0.01, float(os.getenv("ACCOUNTS_FILING_BUDGET_SEC", "480"))),
    ):
        path = await filing_reader.download_document(item["links"]["document_metadata"])
        verified, passages = await asyncio.to_thread(
            screen_activity_document, path, identity, period
        )
    return {
        "filings": [
            {
                "document_identity": verified,
                "period": period,
                "business_passages": passages,
                "issuer_website_candidates": [p for p in passages if p["kind"] == "issuer_website"],
                "url": f"https://find-and-update.company-information.service.gov.uk/company/{identity.company_number}/filing-history/{transaction}/document?format=pdf&download=0",
            }
        ],
    }
