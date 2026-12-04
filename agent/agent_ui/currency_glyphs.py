"""Recover isolated currency units by matching an OCR-confirmed glyph in the same PDF."""

import re


def same_glyph(left, right):
    import cv2
    import numpy as np
    from PIL import Image

    for threshold in (120, 180):
        masks = []
        for image in (left, right):
            mask = image.convert("L").point(lambda p: 255 if p < threshold else 0)
            bounds = mask.getbbox()
            if bounds is None:
                return False
            cropped = mask.crop(bounds)
            masks.append(
                (
                    cropped.width / cropped.height,
                    np.asarray(cropped.resize((48, 64), Image.Resampling.NEAREST)) > 0,
                )
            )
        if abs(masks[0][0] - masks[1][0]) > 0.12:
            return False
        a, b = masks[0][1], masks[1][1]
        if (a & b).sum() / max(1, (a | b).sum()) < 0.35:
            return False
        # Allow bounded stroke-weight/italic differences, but require both
        # glyphs' ink (including the pound's foot) to have matching support.
        kernel = np.ones((9, 9), dtype="uint8")
        for source, target in ((a, b), (b, a)):
            supported = cv2.dilate(target.astype("uint8"), kernel).astype(bool)
            if (source & supported).sum() / max(1, source.sum()) < 0.94:
                return False
    return True


def recover_units(pdf, document, target_pages):
    from .document_context import canonical_name
    from .filing_budget import check_filing

    identity = document.get("identity", {})
    if not identity.get("verified"):
        return document
    name = canonical_name(identity.get("company_name", "")).replace(" ", "")
    owned = [
        p
        for p in document["pages"]
        if name
        and any(
            canonical_name(b["text"]).replace(" ", "") == name
            for b in p["boxes"]
            if b["box"][0][1] < 180
        )
    ]
    references = [
        (p["page"], b)
        for p in owned
        for b in p["boxes"]
        if b["text"].strip() == "£"
        and b.get("score", 0) >= 0.96
        and not b.get("fallback")
        and not b.get("ocr_rotation")
    ][:4]
    if not references:
        return document
    images = {}

    def crop(n, box):
        check_filing()
        if n not in images:
            page = pdf[n - 1]
            try:
                images[n] = page.render(scale=4).to_pil()
            finally:
                page.close()
        xs, ys = [v[0] * 2 for v in box["box"]], [v[1] * 2 for v in box["box"]]
        return images[n].crop((min(xs) - 2, min(ys) - 2, max(xs) + 2, max(ys) + 2))

    for page in owned:
        if page["page"] not in target_pages:
            continue
        # Currency candidates must lie under a pair of dated amount columns.
        years = [b for b in page["boxes"] if re.fullmatch(r"20\d{2}", b["text"].strip())]
        if len(years) < 2:
            continue
        for box in page["boxes"]:
            if box.get("ocr_rotation"):
                continue
            if box["text"].strip() not in {"£", "f", "F"} or box.get("score", 1) >= 0.9:
                continue
            if not any(
                0 < box["box"][0][1] - y["box"][0][1] < 100
                and abs(max(v[0] for v in box["box"]) - max(v[0] for v in y["box"])) < 35
                for y in years
            ):
                continue
            for n, reference in references:
                if n == page["page"] and reference is box:
                    continue
                if same_glyph(crop(page["page"], box), crop(n, reference)):
                    box["fallback"] = {
                        "method": "same-pdf-currency-glyph-agreement",
                        "original_text": box["text"],
                        "original_score": box["score"],
                        "reference_page": n,
                        "reference_box": reference["box"],
                        "reference_text": "£",
                        "reference_score": reference["score"],
                        "verified": True,
                    }
                    box["text"], box["score"] = "£", reference["score"]
                    break
    return document
