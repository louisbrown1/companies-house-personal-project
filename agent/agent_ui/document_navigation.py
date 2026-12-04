"""Build a bounded, evidence-only map of actual PDF headings and page ranges."""

import hashlib
import json
import re
from pathlib import Path

from . import accounts

VERSION = "navigation-v12"
MAX_INDEX_PAGES = 200
MAX_RETRIEVAL_PAGES = 60


def cached_pages(document):
    from .ocr_orientation import PageOrientation

    orientation = PageOrientation(accounts.CACHE, document["sha256"])
    pages = {p["page"]: p for p in document["pages"]}
    for suffix in (
        "-notes-v1.json",
        "-notes-v3.json",
        "-notes-v4.json",
        "-bank-notes-v1.json",
        "-bank-notes-v2.json",
        "-bank-notes-v3.json",
    ):
        path = accounts.CACHE / (document["sha256"] + suffix)
        if path.exists():
            stored = json.loads(path.read_text(encoding="utf-8"))
            if orientation.compatible(stored):
                for page in stored["pages"]:
                    pages.setdefault(page["page"], page)
    for path in accounts.CACHE.glob(document["sha256"] + "-selected-*-v1.json"):
        page = json.loads(path.read_text(encoding="utf-8"))
        if orientation.compatible(page):
            pages.setdefault(page["page"], page)
    return pages


def contents_entries(document):
    from .document_discovery import contents_entries as discover_contents

    return document.get("discovery", {}).get("contents") or discover_contents(document)


def infer_offset(pages):
    from .document_discovery import infer_offset as discover_offset

    return discover_offset(list(pages.values()))


def note_ranges(entries, page_count, offset):
    starts = [
        e
        for e in entries
        if re.search(
            r"notes to (?:the )?(?:(?:company|group|consolidated) )?(?:financial statements|accounts)|notes to risk and capital|chief financial officer|financial review|performance (?:review|measures)|risk performance|capital (?:adequacy|management|risk|ratios|resources)|liquidity|risk appetite",
            e["title"],
            re.I,
        )
    ]
    ranges = []
    for entry in starts:
        start = entry["printed_page"] + offset
        later = [
            e["printed_page"] + offset for e in entries if e["printed_page"] > entry["printed_page"]
        ]
        end = min(later, default=page_count + 1) - 1
        if start <= end:
            ranges.append((max(1, start - 1), min(end + 1, page_count)))
    return ranges


def read_pages(path, document, page_numbers, *, headers_only=False):
    """Headers for navigation are never passed to extraction as complete pages."""
    import pypdfium2 as pdfium
    from rapidocr import RapidOCR

    from .ocr_orientation import PageOrientation

    orientation = PageOrientation(accounts.CACHE, document["sha256"])
    requested = sorted(set(page_numbers))
    limit = MAX_INDEX_PAGES if headers_only else MAX_RETRIEVAL_PAGES
    if len(requested) > limit or any(n < 1 or n > document["page_count"] for n in requested):
        raise ValueError("Page request exceeds navigation/retrieval budget")
    existing = cached_pages(document)
    result = []
    with accounts.cancellable_ocr_lock(accounts.OCR_LOCK):
        with pdfium.PdfDocument(path) as pdf:
            for n in requested:
                accounts.check_filing()
                if n in existing:
                    result.append(existing[n])
                    continue
                full = accounts.load_page_checkpoint(
                    accounts.CACHE
                    / f"{document['sha256']}-page-checkpoint-v1-normal-full{'-oriented-v3' if orientation.corrected else ''}-{n}.json",
                    document["sha256"],
                    len(pdf),
                    n,
                    "normal-full" + ("-oriented-v3" if orientation.corrected else ""),
                )
                if full is not None:
                    result.append({"page": n, "boxes": full})
                    continue
                cache = (
                    accounts.CACHE
                    / f"{document['sha256']}-{'heading' if headers_only else 'selected'}-{n}-{'v3' if headers_only else 'v1'}.json"
                )
                if cache.exists():
                    saved = json.loads(cache.read_text(encoding="utf-8"))
                    if orientation.compatible(saved):
                        result.append(saved)
                        continue
                accounts.page_progress(
                    n,
                    len(pdf),
                    "reading note headings" if headers_only else "reading selected notes",
                )
                page = pdf[n - 1]
                try:
                    if accounts._engine is None:
                        accounts._engine = RapidOCR(
                            params={
                                "EngineConfig.onnxruntime.intra_op_num_threads": 4,
                                "EngineConfig.onnxruntime.inter_op_num_threads": 1,
                            }
                        )
                    ocr, angle = orientation.read(
                        page,
                        n,
                        accounts._engine,
                        2,
                        fraction=0.72 if headers_only else None,
                    )
                    item = {
                        "page": n,
                        "ocr_orientation_version": 3,
                        "boxes": [
                            {"box": b.tolist(), "text": t, "score": float(s), "ocr_rotation": angle}
                            for b, t, s in zip(ocr.boxes, ocr.txts, ocr.scores)
                        ]
                        if ocr.txts
                        else [],
                    }
                finally:
                    page.close()
                import tempfile

                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=cache.parent, delete=False
                ) as temp:
                    json.dump(item, temp)
                    temporary = Path(temp.name)
                temporary.replace(cache)
                accounts.check_filing()
                result.append(item)
    return result


def heading_candidates(page):
    result = []
    boxes = list(page["boxes"])
    # Some layouts put the note number in a separate OCR box from its heading.
    for row in accounts.rows_from_boxes(page["boxes"]):
        cells = row["cells"]
        if (
            len(cells) == 2
            and re.fullmatch(r"\d{1,2}\.?", cells[0]["text"])
            and re.match(r"[A-Za-z]", cells[1]["text"])
        ):
            boxes.append({**cells[1], "text": cells[0]["text"] + " " + cells[1]["text"]})
    for b in boxes:
        text = re.sub(r"^Note\s+(\d+)[.:]?\s*", r"\1 ", " ".join(b["text"].split()), flags=re.I)
        if not 100 < b["box"][0][1] < 1500 or b["score"] < 0.90 or not 5 < len(text) < 125:
            continue
        if re.match(
            r"^\d{1,2}\s+(?:Jan\w*|Feb\w*|Mar\w*|Apr\w*|May|Jun\w*|Jul\w*|Aug\w*|Sep\w*|Oct\w*|Nov\w*|Dec\w*|weeks?|months?|years?|to)\b",
            text,
            re.I,
        ):
            continue
        numbered = re.match(r"^(?:[A-Z])?\d{1,2}[.\s]+[A-Za-z]", text, re.I)
        # Numbered table footnotes are sentences, not note headings. They can
        # otherwise outrank the actual statement (e.g. pension cash footnotes).
        if numbered and re.search(
            r"\b(?:is|are|was|were|represents?|consists?|relates?|pertains?|includes?|refer|collected|disclosed)\b",
            text,
            re.I,
        ):
            numbered = None
        thematic = (
            len(text) < 65
            and not re.search(r"[,.;]", text)
            and re.match(
                r"^(?:(?:(?:company|group) )?(?:turnover|revenue|accounting policies|basis of preparation)$|(?:(?:consolidated|company|group) )?(?:cash flow statements?|statements? of cash flows)$|performance (?:review|measures)$|(?:treasury and )?capital(?:$| (?:adequacy|management|risk|ratios|resources)\b)|liquidity(?:$| (?:risk|coverage)\b)|funding (?:risk|strategy)|related parties|leases|commitments|contingent liabilities|securiti[sz]ation|net stable funding)",
                text,
                re.I,
            )
        )
        if numbered or thematic:
            result.append({"title": text, "page": page["page"]})
    return result


def build_index(path, document):
    cache = accounts.CACHE / f"{document['sha256']}-{VERSION}.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    pages = cached_pages(document)
    entries = contents_entries(document)
    offset = document.get("discovery", {}).get("printed_page_offset", infer_offset(pages))
    # Follow explicit references to chapter contents, once, with a hard cap.
    # Only these destination pages may bypass the initial contents-page window.
    from .document_discovery import contents_entries as parse_contents

    contents_pages = sorted(
        {
            entry["printed_page"] + offset + delta
            for entry in entries
            if re.search(r"\bcontents\b", entry["title"], re.I)
            and re.search(r"\b(?:risk|capital|liquidity)\b", entry["title"], re.I)
            for delta in (0, 1)
            if 1 <= entry["printed_page"] + offset + delta <= document["page_count"]
        }
    )[:6]
    if contents_pages:
        nested = read_pages(path, document, contents_pages)
        nested_entries = parse_contents(
            {"pages": nested, "page_count": document["page_count"]}, max_page=document["page_count"]
        )
        refined = []
        for entry in entries:
            end = min(
                (e["printed_page"] for e in entries if e["printed_page"] > entry["printed_page"]),
                default=document["page_count"] + 1,
            )
            has_specific_risk_sections = any(
                entry["printed_page"] <= e["printed_page"] < end
                and re.search(
                    r"capital (?:risk|management|adequacy|ratios|resources)|liquidity",
                    e["title"],
                    re.I,
                )
                for e in nested_entries
            )
            if not (
                re.fullmatch(r"risk performance", entry["title"], re.I)
                and has_specific_risk_sections
            ):
                refined.append(entry)
        entries = refined + nested_entries
    ranges = note_ranges(entries, document["page_count"], offset)
    if not ranges:
        # Filings without a readable contents table often start notes directly
        # after each set of statements (including separate parent accounts).
        declared = set(document.get("statement_pages", []))
        anchors = sorted(
            p["page"]
            for p in document["pages"]
            if p["page"] in declared
            and any(
                accounts.STATEMENT.fullmatch(b["text"].strip())
                or re.fullmatch(
                    r"(?:(?:company|consolidated|group) )?(?:income statement|balance sheets?|statement of (?:financial position|cash flows|changes in equity|comprehensive income))",
                    b["text"].strip(),
                    re.I,
                )
                for b in p["boxes"][:14]
            )
        ) or sorted(declared)
        ends = [
            page
            for i, page in enumerate(anchors)
            if i + 1 == len(anchors) or anchors[i + 1] - page > 2
        ]
        ranges = [(page, min(page + 6, document["page_count"])) for page in ends]
    # Cash-flow statements are relevant context too, even when the notes are in
    # a separate chapter. These pages have already been discovered/verified.
    ranges.extend((p, p) for p in document.get("statement_pages", []))
    wanted = sorted({p for start, end in ranges for p in range(start, end + 1)})
    scanned = wanted[:MAX_INDEX_PAGES]
    headings = []
    contents_page_numbers = {e.get("contents_page") for e in entries}
    for page in read_pages(path, document, scanned, headers_only=True):
        if page["page"] in contents_page_numbers:
            continue
        observed_scopes = {
            "company" if match[1].lower() == "company" else "group"
            for box in page["boxes"][:12]
            if (
                match := re.fullmatch(
                    r"(company|consolidated|group) notes to (?:the )?(?:financial statements|accounts)",
                    box["text"].strip(),
                    re.I,
                )
            )
        }
        for heading in heading_candidates(page):
            if len(observed_scopes) == 1:
                heading["scope_hint"] = next(iter(observed_scopes))
            headings.append(heading)
    # Repeated continuation headings belong to one section, not fresh discoveries.
    unique = {}
    for heading in headings:
        key = accounts.normalise(re.sub(r"\(?continued\)?", "", heading["title"], flags=re.I))
        if re.search(r"\bcontinued\)?$", heading["title"], re.I):
            continue
        unique.setdefault((heading["page"], key), heading)
    headings = sorted(unique.values(), key=lambda h: (h["page"], h["title"]))
    # Consecutive repeated headings continue a section. Keep its first anchor,
    # rather than fragmenting a multi-page review or risk note into single pages.
    previous = {}
    continued = []
    for heading in headings:
        key = (accounts.normalise(heading["title"]), heading.get("scope_hint"))
        prior = previous.get(key)
        previous[key] = heading["page"]
        if prior != heading["page"] - 1:
            continued.append(heading)
    headings = continued
    sections = []
    for i, heading in enumerate(headings):
        following = [h["page"] for h in headings if h["page"] > heading["page"]]
        range_end = max(
            (end for start, end in ranges if start <= heading["page"] <= end),
            default=heading["page"],
        )
        end = min(min(following, default=range_end + 1) - 1, range_end)
        slug = re.sub(
            r"[^a-z0-9]+", "_", re.sub(r"^\d+[.\s]+", "", heading["title"].lower())
        ).strip("_")[:65]
        sections.append(
            {
                "section_id": f"p{heading['page']}_{slug}",
                "title": heading["title"],
                "start_page": heading["page"],
                "end_page": max(heading["page"], end),
                "source": "observed_pdf_heading",
                **({"scope_hint": heading["scope_hint"]} if "scope_hint" in heading else {}),
            }
        )
    result = {
        "pdf_sha256": document["sha256"],
        "page_count": document["page_count"],
        "sections": sections,
        "index_pages": scanned,
        "index_truncated": len(wanted) > len(scanned),
        "printed_page_offset": offset,
        "statement_pages": document.get("statement_pages", []),
        "contents_pages_read": contents_pages,
    }
    result["sha256"] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    cache.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result
