"""Bounded right-angle OCR recovery with one upright coordinate system per page."""

import copy
import json
import re
import tempfile
import time
from pathlib import Path

from .filing_budget import check_filing

VERSION = 3


def reading_score(result):
    if not result.txts:
        return 0
    return sum(
        len("".join(re.findall(r"[A-Za-z]{3,}", text)))
        for text, confidence, box in zip(result.txts, result.scores, result.boxes)
        if confidence >= 0.90
        and max(p[0] for p in box) - min(p[0] for p in box)
        > 1.5 * (max(p[1] for p in box) - min(p[1] for p in box))
    )


def legacy_sideways_boxes(boxes):
    """Old OCR can recognise vertical text while leaving unusable table geometry."""
    horizontal = vertical = 0
    for box in boxes:
        if "ocr_rotation" in box or box.get("score", 1) < 0.90:
            continue
        letters = len("".join(re.findall(r"[A-Za-z]{3,}", box["text"])))
        width = max(p[0] for p in box["box"]) - min(p[0] for p in box["box"])
        height = max(p[1] for p in box["box"]) - min(p[1] for p in box["box"])
        if height > width * 1.5:
            vertical += letters
        else:
            horizontal += letters
    return vertical >= 60 and vertical > horizontal * 2


def recognize(engine, image):
    # Classification repairs upside-down individual lines and would hide page orientation.
    settings = {key: getattr(engine, key, None) for key in ("use_det", "use_cls", "use_rec")}
    check_filing()
    try:
        return engine(image, use_det=True, use_cls=False, use_rec=True)
    finally:
        for key, value in settings.items():
            if value is not None:
                setattr(engine, key, value)


def select_orientation(image, engine, preferred=0):
    """Rotate pixels, never rewrite recognised financial text or infer numbers."""
    readings = []
    for angle in dict.fromkeys((preferred, 0, 90, 270, 180)):
        result = recognize(engine, image.rotate(angle, expand=True) if angle else image)
        score = reading_score(result)
        readings.append((score, angle, result))
        if len(readings) == 1 and score >= 100:
            return result, angle, True
    ranked = sorted(readings, key=lambda item: item[0], reverse=True)
    best, second = ranked[:2]
    if best[0] >= 60 and best[0] >= max(1, second[0]) * 1.5:
        return best[2], best[1], True
    # An ambiguous orientation cannot replace the source's existing reading.
    original = next(item for item in readings if item[1] == preferred)
    return original[2], preferred, False


def crop_reading(result, height):
    """Retain whole boxes in the upright header band; no coordinate translation."""
    selected = copy.copy(result)
    if not result.txts:
        return selected
    indices = [i for i, box in enumerate(result.boxes) if max(p[1] for p in box) <= height]
    selected.boxes = result.boxes[indices]
    selected.txts = [result.txts[i] for i in indices]
    selected.scores = [result.scores[i] for i in indices]
    return selected


class PageOrientation:
    def __init__(self, cache, digest):
        self.path = Path(cache) / f"{digest}-orientation-v{VERSION}.json"
        self.digest = digest
        self.rotations = {}
        self.memo = {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("sha256") == digest and data.get("version") == VERSION:
                self.rotations = {
                    int(n): angle
                    for n, angle in data["pages"].items()
                    if angle in (0, 90, 180, 270) and int(n) > 0
                }
        except (OSError, ValueError, KeyError, TypeError):
            pass

    @property
    def hint(self):
        angles = list(self.rotations.values())
        return (
            max(dict.fromkeys(angles), key=lambda angle: (angles.count(angle), angle == 0))
            if angles
            else 0
        )

    @property
    def corrected(self):
        return any(self.rotations.values())

    def compatible(self, data):
        return not self.corrected or data.get("ocr_orientation_version") == VERSION

    def save(self, number, angle):
        self.rotations[number] = angle
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=self.path.parent, delete=False
        ) as stream:
            json.dump({"version": VERSION, "sha256": self.digest, "pages": self.rotations}, stream)
            name = Path(stream.name)
        try:
            for delay in (0, 0.03, 0.09):
                check_filing()
                if delay:
                    time.sleep(delay)
                try:
                    name.replace(self.path)
                    return
                except PermissionError:
                    continue
        finally:
            try:
                name.unlink(missing_ok=True)
            except OSError:
                pass

    def bootstrap(self, document, engine):
        if self.rotations:
            return
        # Inspect at most three opening pages, not an entire filing.
        for n in range(1, min(3, len(document)) + 1):
            page = document[n - 1]
            try:
                self.read(page, n, engine, 2)
            finally:
                page.close()
            if self.rotations:
                break

    def image(self, page, number, scale):
        bitmap = page.render(scale=scale)
        try:
            picture = bitmap.to_pil().copy()
        finally:
            bitmap.close()
        angle = self.rotations.get(number, self.hint)
        return picture.rotate(angle, expand=True) if angle else picture

    def read(self, page, number, engine, scale, *, fraction=None, title_height=None, trusted=False):
        key = (number, scale)
        if key in self.memo:
            result, angle, size = self.memo[key]
        else:
            bitmap = page.render(scale=scale)
            try:
                picture = bitmap.to_pil().copy()
            finally:
                bitmap.close()
            preferred = self.rotations.get(number, self.hint)
            if number in self.rotations or trusted:
                upright = picture.rotate(preferred, expand=True) if preferred else picture
                result = recognize(engine, upright)
                angle = preferred
            else:
                result, angle, confirmed = select_orientation(picture, engine, preferred)
                if confirmed:
                    self.save(number, angle)
            size = (picture.height, picture.width) if angle in (90, 270) else picture.size
            self.memo[key] = result, angle, size
        if fraction is not None or title_height is not None:
            occupied = (
                [
                    box
                    for box, text, score in zip(result.boxes, result.txts, result.scores)
                    if score >= 0.75 and re.search(r"[A-Za-z]{3}", text)
                ]
                if result.txts
                else []
            )
            top = min((min(point[1] for point in box) for box in occupied), default=0)
            bottom = max((max(point[1] for point in box) for box in occupied), default=size[1])
            height = (
                min(size[1], top + title_height * scale)
                if title_height is not None
                else top + (bottom - top) * fraction
            )
            result = crop_reading(result, height)
        return result, angle
