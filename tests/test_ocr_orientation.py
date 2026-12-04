"""Orientation recovery preserves source text, upright coordinates and filing budgets."""

from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from agent_ui import ocr_orientation as orientation
from agent_ui.filing_budget import FilingStopped

TEXT = "Consolidated statement of financial position Current assets Current liabilities Financial statements reporting company accounting policies"


def reading(*, horizontal=True):
    boxes = np.array(
        [
            [[10, 250], [590, 250], [590, 280], [10, 280]],
            [[10, 600], [590, 600], [590, 630], [10, 630]],
        ],
        dtype=float,
    )
    if not horizontal:
        boxes = boxes[:, :, ::-1]
    return SimpleNamespace(
        boxes=boxes,
        txts=[TEXT, "Current assets 1,286 Current liabilities 903"],
        scores=[0.99, 0.99],
    )


class Bitmap:
    def __init__(self, image):
        self.image = image

    def to_pil(self):
        return self.image

    def close(self):
        pass


class Page:
    def __init__(self, image):
        self.picture = image

    def render(self, scale):
        return Bitmap(
            self.picture.resize((int(self.picture.width * scale), int(self.picture.height * scale)))
        )


def picture():
    image = Image.new("RGB", (600, 800), "white")
    image.putpixel((0, 0), (255, 0, 0))
    return image


class Engine:
    use_det = True
    use_cls = True
    use_rec = True

    def __init__(self):
        self.calls = 0

    def __call__(self, image, **settings):
        self.calls += 1
        self.use_cls = settings["use_cls"]
        upright = image.size == (600, 800) and image.getpixel((0, 0)) == (255, 0, 0)
        # A recogniser can read sideways words: geometry must still reject that orientation.
        return reading(horizontal=upright)


@pytest.mark.parametrize("angle", [0, 90, 180, 270])
def test_recognisable_sideways_words_require_upright_line_geometry(angle):
    image = picture().rotate(-angle, expand=True)
    engine = Engine()
    result, selected, confirmed = orientation.select_orientation(image, engine)
    assert confirmed and selected == angle
    assert result.txts[1] == "Current assets 1,286 Current liabilities 903"
    assert result.boxes[0].tolist() == reading().boxes[0].tolist()
    assert engine.use_cls is True
    assert engine.calls <= 4


def test_mixed_orientations_and_header_crop_keep_original_upright_coordinates(tmp_path):
    state = orientation.PageOrientation(tmp_path, "a" * 64)
    engine = Engine()
    sideways = Page(picture().rotate(-90, expand=True))
    first, angle = state.read(sideways, 1, engine, 1, title_height=155)
    assert angle == 90 and first.txts == [TEXT]
    assert first.boxes[0][0][1] == 250  # Header is below a large white margin, not y=0.
    second, angle = state.read(Page(picture()), 2, engine, 1)
    assert angle == 0 and len(second.txts) == 2
    assert state.rotations == {1: 90, 2: 0}
    # Refinement sees the same upright image and cannot crop numbers from another location.
    upright = state.image(sideways, 1, 1)
    assert upright.size == (600, 800) and upright.getpixel((0, 0)) == (255, 0, 0)
    restored = orientation.PageOrientation(tmp_path, "a" * 64)
    assert restored.rotations == state.rotations
    assert not restored.compatible({"ocr_orientation_version": 1})
    assert restored.compatible({"ocr_orientation_version": orientation.VERSION})
    assert not orientation.PageOrientation(tmp_path, "b" * 64).rotations


def test_ambiguous_or_blank_readings_do_not_rotate_or_replace_text():
    def engine(image, **kwargs):
        return reading()  # Equal evidence at every orientation: no arbitrary winner.

    result, angle, confirmed = orientation.select_orientation(picture(), engine, 90)
    # Strong initial evidence preserves the caller's already established orientation.
    assert angle == 90 and confirmed
    weak = SimpleNamespace(
        txts=["Small"], scores=[0.99], boxes=np.array([[[0, 0], [100, 0], [100, 10], [0, 10]]])
    )
    result, angle, confirmed = orientation.select_orientation(picture(), lambda *a, **k: weak)
    assert angle == 0 and not confirmed and result is weak


def test_orientation_stops_between_attempts_and_restores_engine_settings(monkeypatch):
    engine = Engine()

    def stop():
        raise FilingStopped()

    monkeypatch.setattr(orientation, "check_filing", stop)
    with pytest.raises(FilingStopped):
        orientation.select_orientation(picture(), engine)
    assert engine.calls == 0 and engine.use_cls is True


def test_real_ms_wrapped_contents_reach_scope_matched_statements():
    import gzip
    import json
    from pathlib import Path

    from agent_ui.document_discovery import contents_entries, heading_matches, page_headings

    with gzip.open(
        Path(__file__).parent / "fixtures/ms_parent_orientation.json.gz", "rt", encoding="utf-8"
    ) as stream:
        document = json.load(stream)
    entries = contents_entries(document)
    assert any(
        e["title"] == "Consolidated Financial Statements"
        and e["printed_page"] == 112
        and e["kind"] == "financial_section"
        for e in entries
    )
    assert any(
        e["title"] == "Company Financial Statements" and e["printed_page"] == 174 for e in entries
    )
    headings = page_headings(document["pages"][-1]["boxes"])
    assert any(heading_matches("Company Financial Statements", h["title"]) for h in headings)
    assert not any(
        heading_matches("Consolidated Financial Statements", h["title"]) for h in headings
    )
    assert not heading_matches(
        "Company Financial Statements", "Consolidated statement of financial position"
    )
    assert not heading_matches(
        "Company Financial Statements", "Notes to the company financial statements"
    )


def test_sideways_geometry_does_not_make_readable_words_an_upright_page():
    assert orientation.reading_score(reading(horizontal=False)) == 0
    assert orientation.reading_score(reading()) >= 100


def test_failed_cache_replace_preserves_in_memory_orientation(tmp_path, monkeypatch):
    from pathlib import Path

    state = orientation.PageOrientation(tmp_path, "c" * 64)

    def denied(*args):
        raise PermissionError("busy file")

    monkeypatch.setattr(Path, "replace", denied)
    state.save(1, 90)
    assert state.rotations == {1: 90}
    assert not list(tmp_path.iterdir())
