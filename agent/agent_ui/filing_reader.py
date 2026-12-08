"""Companies House PDF download, bounded OCR and filing checkpoints."""

import hashlib
import json
import os
import re
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .figure_extraction import rows_from_boxes
from .filing_budget import cancellable_ocr_lock, check_filing, page_progress

CACHE = Path(__file__).resolve().parents[2] / ".data" / "accounts"
MAX_BYTES = 20 * 1024 * 1024
MAX_PAGES = 600  # Document length; OCR remains bounded to discovered sections.
OCR_LOCK = threading.Lock()  # PDFium and the shared OCR engine are not thread-safe.
_engine = None


def ocr_engine():
    """Return the shared OCR engine while the caller holds OCR_LOCK."""
    global _engine
    if _engine is None:
        from rapidocr import RapidOCR

        _engine = RapidOCR(
            params={
                "EngineConfig.onnxruntime.intra_op_num_threads": 4,
                "EngineConfig.onnxruntime.inter_op_num_threads": 1,
            }
        )
    return _engine


def safe_document_url(url, redirect=False):
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    valid = host == "document-api.company-information.service.gov.uk"
    if redirect:
        valid = (
            valid
            or host == "s3.eu-west-2.amazonaws.com"
            or host.endswith(".s3.amazonaws.com")
            or host.endswith(".s3.eu-west-2.amazonaws.com")
        )
    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
        or not valid
    ):
        raise ValueError("Untrusted document URL")
    if not redirect and not re.fullmatch(r"/document/[A-Za-z0-9_-]+", parsed.path):
        raise ValueError("Invalid document path")
    return url


async def download_document(url):
    url = safe_document_url(url)
    key = os.environ.get("COMPANIES_HOUSE_API_KEY")
    if not key:
        raise ValueError("Companies House key not configured")
    CACHE.mkdir(parents=True, exist_ok=True)
    target = CACHE / (hashlib.sha256(url.encode()).hexdigest() + ".pdf")
    if target.exists() and 0 < target.stat().st_size <= MAX_BYTES:
        return target
    # Never put Basic auth on the client: signed storage redirects must not receive it.
    async with httpx.AsyncClient(timeout=60, follow_redirects=False) as client:
        metadata = await client.get(url, auth=(key, ""))
        metadata.raise_for_status()
        if "application/pdf" not in metadata.json().get("resources", {}):
            raise ValueError("PDF unavailable")
        request_url, auth = url + "/content", (key, "")
        for _ in range(3):
            async with client.stream(
                "GET", request_url, auth=auth, headers={"Accept": "application/pdf"}
            ) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    request_url = safe_document_url(response.headers["location"], redirect=True)
                    auth = None
                    continue
                response.raise_for_status()
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > MAX_BYTES:
                        raise ValueError("Accounts PDF exceeds size limit")
                if not data.startswith(b"%PDF"):
                    raise ValueError("Invalid accounts PDF")
                # Atomic replacement prevents another request reading a partial download.
                import tempfile

                with tempfile.NamedTemporaryFile(dir=CACHE, delete=False) as tmp:
                    tmp.write(data)
                    temporary = Path(tmp.name)
                temporary.replace(target)
                return target
    raise ValueError("Too many document redirects")


def native_page_boxes(page):
    textpage = page.get_textpage()
    try:
        if len(textpage.get_text_range().strip()) > 100:
            native = []
            for r in range(textpage.count_rects()):
                left, bottom, right, top = textpage.get_rect(r)
                text = textpage.get_text_bounded(left, bottom, right, top).strip()
                if text:
                    y1, y2 = (
                        (page.get_height() - top) * 2,
                        (page.get_height() - bottom) * 2,
                    )
                    native.append(
                        {
                            "text": text,
                            "score": 1.0,
                            "method": "PDF text layer",
                            "box": [
                                [left * 2, y1],
                                [right * 2, y1],
                                [right * 2, y2],
                                [left * 2, y2],
                            ],
                        }
                    )
            return native
        return []
    finally:
        textpage.close()


def load_page_checkpoint(path, digest, page_count, page, mode):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if (data["sha256"], data["page_count"], data["page"], data["mode"]) != (
            digest,
            page_count,
            page,
            mode,
        ):
            return None
        boxes = data["boxes"]
        if not isinstance(boxes, list) or any(
            not isinstance(b, dict) or not {"text", "score", "box"} <= b.keys() for b in boxes
        ):
            return None
        return boxes
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_page_checkpoint(path, digest, page_count, page, mode, boxes):
    """A completed page is resumable; it is not a validated filing result."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as temp:
        json.dump(
            dict(sha256=digest, page_count=page_count, page=page, mode=mode, boxes=boxes), temp
        )
        temporary = Path(temp.name)
    temporary.replace(path)


def read_statement_pages(
    path, include_notes=False, high_resolution=False, banking_notes=False, peer_scan=False
):
    """OCR a contents page and its statement pages; no whole-report model prompt."""
    import pypdfium2 as pdfium

    check_filing()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    from .ocr_orientation import PageOrientation, legacy_sideways_boxes

    orientation = PageOrientation(CACHE, digest)
    cache = CACHE / (
        digest
        + (
            "-bank-notes-v3.json"
            if banking_notes
            else "-notes-v4.json"
            if include_notes
            else "-ocr-hi-v4.json"
            if high_resolution
            else "-ocr-v5.json"
        )
    )
    if cache.exists():
        cached = json.loads(cache.read_text(encoding="utf-8"))
        from .document_discovery import contents_entries

        if orientation.compatible(cached):
            cached.setdefault("discovery", {})["contents"] = contents_entries(cached)
            return cached
    if peer_scan:
        cache = CACHE / (digest + "-peer-statements-v1.json")
        if cache.exists():
            cached = json.loads(cache.read_text(encoding="utf-8"))
            from .document_discovery import contents_entries

            if orientation.compatible(cached):
                cached.setdefault("discovery", {})["contents"] = contents_entries(cached)
                return cached
    with cancellable_ocr_lock(OCR_LOCK):
        engine = ocr_engine()
        with pdfium.PdfDocument(path) as doc:
            if len(doc) > MAX_PAGES:
                raise ValueError("Accounts PDF exceeds page limit")
            prior_layout_path = CACHE / (digest + "-ocr-v5.json")
            prior_layout = (
                json.loads(prior_layout_path.read_text(encoding="utf-8"))
                if high_resolution and prior_layout_path.exists()
                else {}
            )
            reusable_layout = bool(
                prior_layout.get("statement_pages")
                and prior_layout.get("discovery")
                and orientation.compatible(prior_layout)
            )
            if not orientation.rotations and not reusable_layout:
                opening_cache = CACHE / f"{digest}-page-checkpoint-v1-normal-full-1.json"
                opening = load_page_checkpoint(opening_cache, digest, len(doc), 1, "normal-full")
                if not opening or legacy_sideways_boxes(opening):
                    opening_page = doc[0]
                    try:
                        native = native_page_boxes(opening_page)
                    finally:
                        opening_page.close()
                    if native:
                        save_page_checkpoint(
                            opening_cache, digest, len(doc), 1, "normal-full", native
                        )
                        check_filing()
                    else:
                        orientation.bootstrap(doc, engine)
            seed = CACHE / (digest + "-ocr-v1.json")
            if (CACHE / (digest + "-ocr-v2.json")).exists():
                seed = CACHE / (digest + "-ocr-v2.json")
            if banking_notes and (CACHE / (digest + "-notes-v3.json")).exists():
                seed = CACHE / (digest + "-notes-v3.json")
            pages = (
                {
                    p["page"] - 1: p["boxes"]
                    for p in json.loads(seed.read_text(encoding="utf-8"))["pages"]
                }
                if seed.exists() and not orientation.corrected
                else {}
            )
            # Reuse prior work across discovery versions, including notes pages.
            for suffix in (
                "-ocr-v3.json",
                "-ocr-v4.json",
                "-notes-v1.json",
                "-notes-v3.json",
                "-bank-notes-v1.json",
                "-bank-notes-v2.json",
            ):
                previous = CACHE / (digest + suffix)
                if previous.exists() and not orientation.corrected:
                    for p in json.loads(previous.read_text(encoding="utf-8"))["pages"]:
                        pages.setdefault(p["page"] - 1, p["boxes"])

            located = None
            baseline = CACHE / (digest + "-ocr-v5.json")
            if high_resolution and baseline.exists() and not (include_notes or banking_notes):
                candidate = json.loads(baseline.read_text(encoding="utf-8"))
                if (
                    candidate.get("sha256") == digest
                    and orientation.compatible(candidate)
                    and candidate.get("page_count") == len(doc)
                    and candidate.get("statement_pages")
                    and candidate.get("discovery")
                    and all(
                        isinstance(n, int) and 1 <= n <= len(doc)
                        for n in candidate["statement_pages"]
                    )
                ):
                    located = candidate
                    pages.update({p["page"] - 1: p["boxes"] for p in candidate["pages"]})

            def read(index, headers_only=False, title_band=False):
                check_filing()
                if index in pages:
                    return pages[index]
                mode = ("hi" if high_resolution else "normal") + (
                    "-title" if title_band else "-header" if headers_only else "-full"
                )
                if headers_only:
                    mode += "-content-v1"
                if orientation.corrected:
                    mode += "-oriented-v3"
                checkpoint = CACHE / f"{digest}-page-checkpoint-v1-{mode}-{index + 1}.json"
                if headers_only:
                    full_mode = ("hi" if high_resolution else "normal") + "-full"
                    if orientation.corrected:
                        full_mode += "-oriented-v3"
                    full_checkpoint = (
                        CACHE / f"{digest}-page-checkpoint-v1-{full_mode}-{index + 1}.json"
                    )
                    full = load_page_checkpoint(
                        full_checkpoint, digest, len(doc), index + 1, full_mode
                    )
                    if full is not None and not legacy_sideways_boxes(full):
                        pages[index] = full
                        return full
                if index not in pages:
                    saved = load_page_checkpoint(checkpoint, digest, len(doc), index + 1, mode)
                    if saved is not None and not legacy_sideways_boxes(saved):
                        if not headers_only:
                            pages[index] = saved
                        return saved
                if index not in pages:
                    page_progress(index + 1, len(doc), "reading statement/discovery page")
                    page = doc[index]
                    try:
                        native = (
                            []
                            if high_resolution or orientation.corrected
                            else native_page_boxes(page)
                        )
                        if native:
                            save_page_checkpoint(
                                checkpoint, digest, len(doc), index + 1, mode, native
                            )
                            check_filing()
                            if not headers_only:
                                pages[index] = native
                            return native
                        render_scale = 3 if high_resolution and index >= 6 else 2
                        result, angle = orientation.read(
                            page,
                            index + 1,
                            engine,
                            render_scale,
                            fraction=0.72 if headers_only and not title_band else None,
                            title_height=155 if title_band else None,
                            trusted=located is not None,
                        )
                    finally:
                        page.close()
                    extracted = (
                        [
                            {
                                "box": (b * (2 / render_scale)).tolist(),
                                "text": t,
                                "score": float(s),
                                "ocr_rotation": angle,
                            }
                            for b, t, s in zip(result.boxes, result.txts, result.scores)
                        ]
                        if result.txts
                        else []
                    )
                    save_page_checkpoint(checkpoint, digest, len(doc), index + 1, mode, extracted)
                    check_filing()
                    if headers_only:
                        return extracted
                    pages[index] = extracted
                return pages[index]

            from .document_discovery import discover

            if located is not None:
                discovery = {
                    **located["discovery"],
                    "targets": {n - 1 for n in located["statement_pages"]},
                    "sections": located["sections"],
                    "reused_for_high_resolution": True,
                }
            else:
                discovery = (
                    discover(pages, read, len(doc), peer_headers=lambda n: read(n, True, True))
                    if peer_scan
                    else discover(pages, read, len(doc))
                )
            targets = discovery["targets"]
            sections = discovery["sections"]
            if high_resolution:
                for index in sorted(targets):
                    if index >= 6:
                        pages.pop(index, None)
                        read(index)
            # Bounded company-information search, including statutory end matter.
            identity_pages = set(range(max(0, len(doc) - 3), len(doc)))
            for entry in discovery["contents"]:
                if re.search(
                    r"company information|directors and advisers|secretary and advisers|registered office",
                    entry["title"],
                    re.I,
                ):
                    n = entry["printed_page"] + discovery["printed_page_offset"] - 1
                    if 0 <= n < len(doc):
                        identity_pages.add(n)
            identity_pages = set(sorted(identity_pages)[:6])
            for index in sorted(identity_pages):
                read(index)
            notes_start = None
            risk_notes_start = None
            if include_notes:
                for index in range(min(6, len(doc))):
                    for row in rows_from_boxes(read(index)):
                        cells = row["cells"]
                        page_number = re.fullmatch(r"[.\s]*(\d{1,3})", cells[-1]["text"])
                        if (
                            re.search(
                                r"notes to (?:the )?financial statements",
                                " ".join(b["text"] for b in cells),
                                re.I,
                            )
                            and page_number
                        ):
                            notes_start = int(page_number.group(1))
                        if (
                            banking_notes
                            and re.search(
                                r"notes to risk and capital management",
                                " ".join(b["text"] for b in cells),
                                re.I,
                            )
                            and page_number
                        ):
                            risk_notes_start = int(page_number.group(1))
                if notes_start and 1 <= notes_start <= len(doc):
                    width = (
                        6
                        if len(doc) > 200
                        else 43
                        if risk_notes_start
                        else 88
                        if banking_notes
                        else 47
                    )
                    for index in range(max(0, notes_start - 2), min(len(doc), notes_start + width)):
                        read(index)
                if risk_notes_start and 1 <= risk_notes_start <= len(doc):
                    for index in range(
                        max(0, risk_notes_start - 2),
                        min(len(doc), risk_notes_start + (6 if len(doc) > 200 else 43)),
                    ):
                        read(index)
            result = {
                "sha256": digest,
                "page_count": len(doc),
                "statement_pages": [i + 1 for i in sorted(targets)],
                "sections": sections,
                "discovery": {k: v for k, v in discovery.items() if k != "targets"},
                "identity_pages": [i + 1 for i in sorted(identity_pages)],
                "discovery_status": "located" if targets else "no_statement_sections_located",
                "notes_start": notes_start,
                "notes_scan_limit": (16 if banking_notes and risk_notes_start else 8)
                if include_notes and len(doc) > 200
                else (90 if banking_notes else 49)
                if include_notes
                else 0,
                "risk_notes_start": risk_notes_start,
                "pages": [{"page": i + 1, "boxes": boxes} for i, boxes in sorted(pages.items())],
            }
    CACHE.mkdir(parents=True, exist_ok=True)
    import tempfile

    result["ocr_orientation_version"] = 3
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=CACHE, delete=False
    ) as temporary:
        json.dump(result, temporary)
        temporary_path = Path(temporary.name)
    temporary_path.replace(cache)
    return result


def refine_note_pages(path, document, page_numbers):
    """Retry at most six uncertain ratio or narrative pages, retaining source geometry."""
    import pypdfium2 as pdfium

    pages = {p["page"]: p for p in document["pages"]}
    check_filing()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    from .ocr_orientation import PageOrientation

    orientation = PageOrientation(CACHE, digest)
    with cancellable_ocr_lock(OCR_LOCK):
        engine = ocr_engine()
        with pdfium.PdfDocument(path) as doc:
            for n in sorted(set(page_numbers))[:6]:
                check_filing()
                page_progress(n, len(doc), "refining uncertain OCR")
                if not 1 <= n <= len(doc):
                    continue
                target = (
                    CACHE / f"{digest}-note-page-{n}-hi-v{10 if orientation.corrected else 9}.json"
                )
                if target.exists():
                    pages[n] = json.loads(target.read_text(encoding="utf-8"))
                    continue
                page = doc[n - 1]
                try:
                    result, angle = orientation.read(page, n, engine, 3)
                finally:
                    page.close()
                pages[n] = {
                    "page": n,
                    "boxes": [
                        {
                            "box": (b * 2 / 3).tolist(),
                            "text": t,
                            "score": float(s),
                            "ocr_rotation": angle,
                        }
                        for b, t, s in zip(result.boxes, result.txts, result.scores)
                    ]
                    if result.txts
                    else [],
                }
                from .ocr_fallback import refine_crops

                page = doc[n - 1]
                try:
                    pages[n] = refine_crops(pages[n], orientation.image(page, n, 4), engine)
                finally:
                    page.close()
                import tempfile

                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=CACHE, delete=False
                ) as temporary:
                    json.dump(pages[n], temporary)
                    temp_path = Path(temporary.name)
                temp_path.replace(target)
        from .currency_glyphs import recover_units

        # Existing cached OCR is retained; glyph corroboration carries its own
        # source provenance and is recomputed from the current verified PDF.
        with pdfium.PdfDocument(path) as doc:
            recovered = recover_units(
                doc, {**document, "pages": [pages[n] for n in sorted(pages)]}, page_numbers
            )
    return recovered
