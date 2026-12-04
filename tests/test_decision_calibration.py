import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest

from agent_ui.decision_calibration import (
    CalibrationExample,
    audit_separation,
    case_hash,
    load_calibration,
)
from agent_ui.decision_training import load_records

FIXTURES = Path(__file__).parent / "fixtures"
PACK = FIXTURES / "decision_calibration/drafts.json"


def test_calibration_pack_is_frozen_draft_only_and_separate_from_prior_experiments():
    rows = load_calibration(PACK, require_reviewed=False)
    manifest = json.loads((PACK.parent / "manifest.json").read_text())
    assert len(rows) == 70 and all(r.review_status == "draft" for r in rows)
    assert set(Counter(r.case.expected_actions[0] for r in rows).values()) == {10}
    assert len({r.sector for r in rows}) == 10
    assert hashlib.sha256(PACK.read_bytes()).hexdigest() == manifest["sha256"]
    development = [
        r
        for split in ("train", "validation", "test")
        for r in load_records(FIXTURES / "decision_training" / f"{split}.json", split)
    ]
    development += load_records(FIXTURES / "decision_robust_test.json", "test")
    audit_separation(rows, development)
    with pytest.raises(ValueError, match="Draft"):
        load_calibration(PACK)
    with pytest.raises(ValueError, match="split|validation error"):
        load_records(PACK, "train")


def test_review_requires_attribution_and_current_case_hash(tmp_path):
    row = load_calibration(PACK, require_reviewed=False)[0].model_dump()
    row["review_status"] = "reviewed"
    with pytest.raises(ValueError, match="reviewer"):
        CalibrationExample.model_validate(row)
    row.update(
        reviewer="test reviewer",
        review_note="Test fixture judgement",
        reviewed_case_sha256=case_hash(
            CalibrationExample.model_validate(row | {"review_status": "draft"}).case
        ),
    )
    reviewed = CalibrationExample.model_validate(row)
    path = tmp_path / "reviewed.json"
    path.write_text(json.dumps([reviewed.model_dump()]), encoding="utf-8")
    assert load_calibration(path)[0].review_status == "reviewed"
    row["case"]["expected_actions"] = ["stop"]
    with pytest.raises(ValueError, match="current case"):
        CalibrationExample.model_validate(row)


def test_calibration_rejects_duplicate_ids_and_cross_split_entities(tmp_path):
    rows = load_calibration(PACK, require_reviewed=False)
    path = tmp_path / "duplicate.json"
    path.write_text(json.dumps([rows[0].model_dump()] * 2), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        load_calibration(path, require_reviewed=False)
    prior = load_records(FIXTURES / "decision_training/train.json", "train")
    rows[0].entities = prior[0].entities
    with pytest.raises(ValueError, match="overlap"):
        audit_separation(rows, prior)
