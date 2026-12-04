import copy
import hashlib
import json
from pathlib import Path

import pytest

from agent_ui.decision_calibration import audit_separation, load_calibration
from agent_ui.decision_evaluation import CRITERIA, options
from agent_ui.decision_laya import payload
from agent_ui.decision_training import check_separation, load_records
from agent_ui.decision_vega_training import fit_rows, prepare_records, validate_head

FIXTURES = Path(__file__).parent / "fixtures/decision_training"


def test_expansion_preserves_previous_rows_and_reserved_calibration():
    old, validation, _ = prepare_records(FIXTURES / "train.json", FIXTURES / "validation.json")
    expanded, _, counts = prepare_records(
        FIXTURES / "expanded_train.json", FIXTURES / "validation.json"
    )
    assert len(expanded) == 64 and min(counts.values()) == 9
    by_id = {r.case.case_id: r for r in expanded}
    assert all(by_id[r.case.case_id] == r for r in old)
    new = [r for r in expanded if r.case.case_id not in {v.case.case_id for v in old}]
    assert len(new) == 42
    development = [
        r
        for split in ("train", "validation", "test")
        for r in load_records(FIXTURES / f"{split}.json", split)
    ]
    development += load_records(FIXTURES.parent / "decision_robust_test.json", "test")
    check_separation(
        [r.model_copy(update={"split": "train"}) for r in development]
        + [r.model_copy(update={"split": "test"}) for r in new]
    )
    reserved = FIXTURES.parent / "decision_calibration/drafts.json"
    rows = load_calibration(reserved, require_reviewed=False)
    audit_separation(rows, expanded + validation)
    assert len(rows) == 70 and all(r.review_status == "draft" for r in rows)
    manifest = json.loads((FIXTURES / "expanded_manifest.json").read_text())
    assert (
        hashlib.sha256(reserved.read_bytes()).hexdigest() == manifest["reserved_calibration_sha256"]
    )
    assert (
        hashlib.sha256((FIXTURES / "expanded_train.json").read_bytes()).hexdigest()
        == manifest["train_sha256"]
    )


def test_vega_fit_excludes_related_rows_and_requires_per_action_fold_support():
    train, validation, counts = prepare_records(
        FIXTURES / "train.json", FIXTURES / "validation.json"
    )
    assert len(train) == 22 and len(validation) == 8
    assert min(counts.values()) == 3
    assert len({r.source_family for r in train}) == 22
    assert all(r.source_family != "prior-pilot-family" for r in train)
    with pytest.raises(ValueError, match="Too few"):
        prepare_records(FIXTURES / "train.json", FIXTURES / "validation.json", folds=4)
    with pytest.raises(ValueError, match="split"):
        prepare_records(FIXTURES / "train.json", FIXTURES / "test.json")


def test_uncalibrated_head_cannot_auto_route_or_name_unavailable_actions():
    raw = {
        "usage": {"input_tokens": 50},
        "answers": {
            "action": {
                "choice": "stop",
                "probabilities": {"stop": 0.9, "retry_notes": 0.1},
                "route": "review",
            }
        },
    }
    result = validate_head(raw, ["stop", "retry_notes"], 50)
    assert result["route"] == "review" and not result["calibrated"]
    for field, value in (
        ("route", "auto"),
        ("choice", "retry_figures"),
        ("probabilities", {"stop": 1}),
    ):
        bad = copy.deepcopy(raw)
        bad["answers"]["action"][field] = value
        with pytest.raises(ValueError):
            validate_head(bad, ["stop", "retry_notes"], 50)
    with pytest.raises(ValueError, match="input"):
        validate_head(raw, ["stop", "retry_notes"], 51)


def test_fit_uses_union_labels_without_replacing_each_cases_eligible_menu():
    training, _, _ = prepare_records(FIXTURES / "train.json", FIXTURES / "validation.json")
    rows = [
        payload(r.case, options(r.case)) | {"expected": {"action": r.case.expected_actions[0]}}
        for r in training
    ]
    before = copy.deepcopy(rows)

    class Fitter:
        def fit(self, examples, questions, folds, progress):
            assert set(questions["action"]["criteria"]) == set(CRITERIA)
            assert folds == 3
            for original, (state, label, menu) in zip(rows, examples):
                assert state == original["state"] and label == original["expected"]
                assert menu == original["questions"]
                assert label["action"] in menu["action"]["criteria"]
            return {"action": {"fitted": True, "used_by_auto": False}}

    report = fit_rows(Fitter(), rows)
    assert report["kept"] == ["action"] and report["serving"] == []
    assert rows == before
