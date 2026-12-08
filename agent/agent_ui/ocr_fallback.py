"""Bounded image-crop OCR agreement, without issuer-specific corrections."""

import json
import os
import re
import subprocess
import tempfile
import unicodedata
from pathlib import Path

MONEY = re.compile(r"([£$€])\s*([0-9OoIl][0-9OoIl,.]*)([mkb]?)(?!\w)")
CANDIDATE_MONEY = re.compile(r"([£$€E])\s*([0-9OoIl][0-9OoIl,.]*)([mkb]?)(?!\w)")
CONFUSABLE = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1"})


FINANCIAL_HEADINGS = (
    "current assets",
    "current liabilities",
    "non-current assets",
    "non-current liabilities",
)


def damaged_heading(text):
    """A retrieval cue only; image agreement is still required before replacement."""
    value = text.lower().strip()
    return value not in FINANCIAL_HEADINGS and any(
        len(value) >= 10
        and abs(len(value) - len(label)) <= 1
        and any(value == label[:i] + label[i + 1 :] for i in range(len(label)))
        for label in FINANCIAL_HEADINGS
    )


def damaged_number(text):
    return bool(re.fullmatch(r"\(?-?\d{1,3}(?:[;,]\d{3})+\)?", text.strip()) and ";" in text)


def uncertain(text, score=1):
    return (
        score < 0.94
        or damaged_heading(text)
        or damaged_number(text)
        or any(re.search("[OoIl]", m[2]) for m in MONEY.finditer(text))
    )


def canonical(text):
    text = CANDIDATE_MONEY.sub(lambda m: m[2].translate(CONFUSABLE) + m[3], text)
    text = unicodedata.normalize("NFKD", text)
    return re.sub(r"[^a-z0-9]", "", text.lower())


def agreed_text(original, readings):
    """Require two valid image readings; preserve currency and all numeric values.

    Confusable mappings are used only to reject unrelated readings, never as the
    source of replacement digits. Each replacement must occur in both OCR outputs.
    """
    if original.strip() in {"f", "F", "£"}:
        # Never repair by character substitution alone: two actual image reads
        # must independently identify the pound glyph.
        return (
            "£"
            if sum(text.strip() == "£" and score >= 0.94 for text, score in readings) >= 2
            else None
        )
    accepted = []
    if damaged_heading(original) or damaged_number(original):
        for text, score in readings:
            text = text.strip()
            if score < 0.94:
                continue
            if (
                damaged_heading(original)
                and text.lower() in FINANCIAL_HEADINGS
                and canonical(text).startswith("non") == canonical(original).startswith("non")
            ):
                if any(
                    original.lower().strip() == text.lower()[:i] + text.lower()[i + 1 :]
                    for i in range(len(text))
                ):
                    accepted.append(text)
            elif (
                damaged_number(original)
                and re.fullmatch(r"\(?-?\d{1,3}(?:,\d{3})+\)?", text)
                and text == original.strip().replace(";", ",")
            ):
                accepted.append(text)
        return next((text for text in accepted if accepted.count(text) >= 2), None)
    original_money = list(MONEY.finditer(original))
    for text, score in readings:
        if score < 0.94 or canonical(text) != canonical(original):
            continue
        money = list(CANDIDATE_MONEY.finditer(text))
        if len(money) != len(original_money):
            continue
        if any(
            re.search("[OoIl]", b[2]) or a[2].translate(CONFUSABLE) != b[2] or a[3] != b[3]
            for a, b in zip(original_money, money)
        ):
            continue
        # Keep the source's currency sign, prose and geometry. Only uncertain
        # monetary digits corroborated by image readings are replaced.
        repaired = original
        for a, b in reversed(list(zip(original_money, money))):
            repaired = repaired[: a.start(2)] + b[2] + repaired[a.end(2) :]
        accepted.append(repaired)
    return next((text for text in accepted if accepted.count(text) >= 2), None)


def windows_read(images):
    if os.name != "nt":
        return []
    from PIL import ImageOps

    with tempfile.TemporaryDirectory(prefix="note-ocr-") as directory:
        root = Path(directory)
        paths = []
        for index, image in enumerate(images):
            for variant, rendered in enumerate(
                [image, ImageOps.autocontrast(image.convert("L")).convert("RGB")]
            ):
                # Windows OCR has a bounded image dimension.
                rendered.thumbnail((2500, 2500))
                path = root / f"{index}-{variant}.png"
                rendered.save(path)
                paths.append(str(path))
        inputs = root / "inputs.json"
        inputs.write_text(json.dumps(paths), encoding="utf-8")
        result = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                Path(__file__).with_name("windows_ocr.ps1").read_text(encoding="utf-8"),
            ],
            env={**os.environ, "OCR_INPUT_PATH": str(inputs)},
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=45,
            creationflags=subprocess.CREATE_NO_WINDOW,
            check=True,
        )
        texts = json.loads(result.stdout)
        if len(texts) != len(paths) or not all(isinstance(t, str) for t in texts):
            raise ValueError("Invalid OCR response")
        return [texts[i : i + 2] for i in range(0, len(texts), 2)]


def recover_table_dashes(page, image):
    """Recover isolated printed nil marks in dated numeric columns, never empty cells.

    Image coordinates are 4x PDF units; saved OCR geometry is 2x. Two
    thresholds must independently identify the same single horizontal component.
    This supplies a literal dash, not a calculated balancing zero.
    """
    import cv2
    import numpy as np

    from .document_discovery import height, left, right, top
    from .figure_extraction import rows_from_boxes
    from .filing_budget import check_filing

    boxes = page["boxes"]
    rows = rows_from_boxes(boxes)
    headers = [
        r
        for r in rows
        if sum(bool(re.fullmatch(r"20\d{2}", b["text"].strip())) for b in r["cells"]) >= 2
    ]
    recovered = []
    gray = np.asarray(image.convert("L")) if headers else None
    for header in headers[:2]:
        years = [b for b in header["cells"] if re.fullmatch(r"20\d{2}", b["text"].strip())]
        for row in rows:
            check_filing()
            cells = row["cells"]
            label = cells[0]
            if not (top(years[0]) + height(years[0]) * 2 < top(label) < top(years[0]) + 650):
                continue
            if not re.search(r"[A-Za-z]{3}", label["text"]) or right(label) >= left(years[0]):
                continue
            amounts = [b for b in cells if re.fullmatch(r"\(?-?\d[\d,]*\)?", b["text"].strip())]
            if not any(abs(right(b) - right(y)) < 15 for b in amounts for y in years):
                continue
            for year in years:
                if len(recovered) >= 12:
                    break
                x, h = right(year), height(label)
                x0, x1 = x - min(80, h * 3.5), x + 3
                y0, y1 = top(label) - 2, top(label) + h + 2
                if any(
                    left(b) < x1 and right(b) > x0 and y0 < top(b) + height(b) / 2 < y1
                    for b in boxes + recovered
                ):
                    continue
                crop = gray[int(y0 * 2) : int(y1 * 2), int(x0 * 2) : int(x1 * 2)]
                matches = []
                for threshold in (100, 180):
                    mask = (crop < threshold).astype("uint8")
                    _, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
                    components = [s for s in stats[1:] if s[4] >= 4]
                    if len(components) != 1:
                        break
                    cx, cy, w, ch, area = map(int, components[0])
                    if not (
                        0.3 * h * 2 <= w <= 1.1 * h * 2
                        and 1 <= ch <= 0.25 * h * 2
                        and w >= 4 * ch
                        and area / (w * ch) >= 0.65
                        and 0 < cx
                        and cx + w < crop.shape[1] - 1
                        and 0 < cy
                        and cy + ch < crop.shape[0] - 1
                        and abs((cy + ch / 2) - crop.shape[0] / 2) <= h * 0.45
                        and mask.sum() - area <= 3
                    ):
                        break
                    matches.append((cx, cy, w, ch))
                if len(matches) != 2 or any(abs(a - b) > 2 for a, b in zip(*matches)):
                    continue
                cx, cy, w, ch = matches[-1]
                bx, by = x0 + cx / 2, y0 + cy / 2
                recovered.append(
                    {
                        "text": "—",
                        "score": 0.99,
                        "box": [
                            [bx, by],
                            [bx + w / 2, by],
                            [bx + w / 2, by + ch / 2],
                            [bx, by + ch / 2],
                        ],
                        "fallback": {
                            "method": "isolated-dash-image-geometry",
                            "verified": True,
                            "thresholds": [100, 180],
                            "crop_box": [x0, y0, x1, y1],
                        },
                    }
                )
    page["boxes"] = boxes + recovered
    return page


def refine_crops(page, image, engine):
    """image is rendered at 4x; source boxes remain at the standard 2x scale."""
    from .filing_budget import check_filing

    check_filing()
    page = recover_table_dashes(page, image)
    from PIL import ImageFilter, ImageOps

    selected = sorted(
        [b for b in page["boxes"] if uncertain(b["text"], b.get("score", 1))],
        key=lambda b: not (damaged_heading(b["text"]) or damaged_number(b["text"])),
    )[:40]
    crops = []
    for box in selected:
        xs = [p[0] * 2 for p in box["box"]]
        ys = [p[1] * 2 for p in box["box"]]
        crops.append(
            image.crop(
                (
                    max(0, min(xs) - 4),
                    max(0, min(ys) - 4),
                    min(image.width, max(xs) + 4),
                    min(image.height, max(ys) + 4),
                )
            )
        )
    if not crops:
        return page
    try:
        independent = windows_read(crops)
    except (OSError, ValueError, subprocess.SubprocessError):
        independent = []
    for index, (box, crop) in enumerate(zip(selected, crops)):
        check_filing()
        readings = []
        method = "windows-image-variant-agreement"
        if independent:
            readings = [(text, 1) for text in independent[index]]
        repaired = agreed_text(box["text"], readings)
        if repaired is None:
            method = "rapidocr-image-variant-agreement"
            readings = []
            for variant in [
                crop,
                crop.resize((crop.width, int(crop.height * 1.25))),
                crop.resize((crop.width, int(crop.height * 1.5))),
                ImageOps.autocontrast(crop.convert("L"))
                .point(lambda p: 255 if p > 160 else 0)
                .convert("RGB"),
                crop.filter(ImageFilter.UnsharpMask(radius=2, percent=150, threshold=3)),
            ]:
                settings = {
                    key: getattr(engine, key, None) for key in ("use_det", "use_cls", "use_rec")
                }
                try:
                    result = engine(variant, use_det=False, use_cls=False)
                except Exception as exc:
                    # A failed fallback must not discard successful page OCR.
                    box.setdefault("fallback_errors", []).append(type(exc).__name__)
                    continue
                finally:
                    for key, value in settings.items():
                        if value is not None:
                            setattr(engine, key, value)
                if result.txts and len(result.txts) == 1:
                    readings.append((result.txts[0], float(result.scores[0])))
            repaired = agreed_text(box["text"], readings)
            if repaired is None and box.get("score", 1) < 0.94 and independent:
                # Severely garbled lines cannot be aligned to the first OCR.
                # Require agreement across two different recognizers instead.
                for text, score in readings:
                    if (
                        score >= 0.94
                        and not uncertain(text)
                        and len(text.split()) >= 5
                        and any(canonical(text) == canonical(other) for other in independent[index])
                    ):
                        repaired = text
                        method = "cross-engine-source-agreement"
                        readings = readings + [(t, 1) for t in independent[index]]
                        break
        if repaired is not None:
            support = [
                score
                for text, score in readings
                if agreed_text(box["text"], [(text, score)] * 2) == repaired
            ]
            box["fallback"] = {
                "method": method,
                "original_text": box["text"],
                "original_score": box.get("score", 1),
                "readings": [t for t, _ in readings],
                "verified": True,
            }
            box["text"] = repaired
            if len(support) >= 2 and (
                damaged_heading(box["fallback"]["original_text"])
                or damaged_number(box["fallback"]["original_text"])
                or repaired == "£"
            ):
                box["score"] = max(box.get("score", 0), sorted(support, reverse=True)[1])
    return page
