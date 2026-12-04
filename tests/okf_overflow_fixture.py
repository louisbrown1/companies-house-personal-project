"""Stress the mapper with two earlier-period copies of the verified OCR layout."""

import copy
import re

from fixture_documents import investec_document as document


def overflow_document():
    doc = document()
    pages = []
    for offset, shift in [(0, 4), (150, 2), (300, 0)]:
        for original in doc["pages"]:
            if original["page"] not in doc["statement_pages"]:
                continue
            page = copy.deepcopy(original)
            page["page"] += offset
            for box in page["boxes"]:
                box["text"] = re.sub(r"\b202[56]\b", lambda m: str(int(m[0]) - shift), box["text"])
            pages.append(page)
    return {
        **doc,
        "sha256": "a" * 64,
        "pages": pages,
        "statement_pages": [p["page"] for p in pages],
        "page_count": max(p["page"] for p in pages),
    }
