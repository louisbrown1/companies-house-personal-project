import copy
import hashlib
import json
from pathlib import Path

import pytest

from agent_ui.decision_calibration import load_calibration
from agent_ui.decision_vega_calibration import (
    calibrated_advice,
    prepare_protocol,
    verify_frozen_head,
)

FIXTURES = Path(__file__).parent / "fixtures"
PACK = FIXTURES / "decision_calibration"


def test_pilot_manifest_locks_review_and_unseen_test_inputs():
    manifest = json.loads((PACK / "pilot-manifest.json").read_text())
    for name, digest in manifest["files"].items():
        assert hashlib.sha256((PACK / name).read_bytes()).hexdigest() == digest


def test_frozen_head_check_detects_weight_and_label_mutations(tmp_path):
    import numpy as np

    original, saved = tmp_path / "original.npz", tmp_path / "saved.npz"
    arrays = {
        "weights": np.array([1.0, 2.0]),
        "meta": np.array(json.dumps({"heads": {"action": ["stop"]}})),
    }
    np.savez(original, **arrays)
    np.savez(saved, **arrays)
    assert verify_frozen_head(original, saved)["unchanged"]
    np.savez(saved, **(arrays | {"weights": np.array([1.0, 3.0])}))
    with pytest.raises(ValueError, match="weights"):
        verify_frozen_head(original, saved)
    np.savez(
        saved, **(arrays | {"meta": np.array(json.dumps({"heads": {"action": ["retry_notes"]}}))})
    )
    with pytest.raises(ValueError, match="metadata"):
        verify_frozen_head(original, saved)


def test_reviewed_pilot_preserves_drafts_and_excludes_action_contract_mismatches():
    drafts = load_calibration(PACK / "drafts.json", require_reviewed=False)
    reviewed, tests = prepare_protocol(FIXTURES, PACK / "reviewed.json", PACK / "evaluation.json")
    manifest = json.loads((PACK / "manifest.json").read_text())
    assert hashlib.sha256((PACK / "drafts.json").read_bytes()).hexdigest() == manifest["sha256"]
    assert len(drafts) == 70 and all(r.review_status == "draft" for r in drafts)
    assert len(reviewed) == 66 and len(tests) == 21
    ledger = json.loads((PACK / "review-ledger.json").read_text())
    excluded = {r["case_id"] for r in ledger["rows"] if r["decision"] == "excluded"}
    assert excluded == {f"calibration_draft_{i:03}" for i in (44, 45, 47, 49)}
    assert {r.case.case_id for r in reviewed} == {r.case.case_id for r in drafts} - excluded
    assert all("not independent human" in r.reviewer for r in reviewed)
    assert len({r.review_note for r in reviewed}) == 66
    assert all(
        r.case == next(d.case for d in drafts if d.case.case_id == r.case.case_id) for r in reviewed
    )


def test_new_test_data_cannot_reuse_calibration_or_development_entities(tmp_path):
    data = json.loads((PACK / "evaluation.json").read_text())
    for entity in ("B&M", "hypothetical-calibration-borrower-001"):
        bad = copy.deepcopy(data)
        bad[0]["entities"] = [entity]
        path = tmp_path / "evaluation.json"
        path.write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(ValueError, match="overlap"):
            prepare_protocol(FIXTURES, PACK / "reviewed.json", path)


def test_real_audit_labels_are_post_action_and_excluded_from_calibration():
    rows = json.loads((PACK / "audit-review.json").read_text())
    assert len(rows) == 2
    assert all(r["use"] == "development replay only" for r in rows)
    assert all(r["observed_status"] == "no_gain" for r in rows)
    assert all(r["reviewed_post_action_choice"] == "stop" for r in rows)
    assert all("prior development" in r["exclusion"] for r in rows)
    reviewed = load_calibration(PACK / "reviewed.json")
    assert not {e for r in reviewed for e in r.entities} & {e for r in rows for e in r["entities"]}


def advice(*, band=None, menus=None, qhat=0.2, raw=None, temperature=1):
    allowed = ["retry_notes", "stop"]
    return calibrated_advice(
        raw
        or {
            "choice": "retry_notes",
            "probabilities": {"retry_notes": 0.99, "stop": 0.01},
            "route": "review",
        },
        {"temperature": temperature, "qhat": qhat, "labels": allowed},
        band if band is not None else {"reachable": True, "threshold": 0.9},
        allowed,
        menus if menus is not None else [sorted(allowed)],
    )


@pytest.mark.parametrize(
    "band",
    [
        {},
        {"reachable": False, "threshold": 0},
        {"threshold": 0},
        {"reachable": True, "threshold": float("nan")},
        {"reachable": True, "threshold": 1.1},
    ],
)
def test_unreachable_or_invalid_band_never_promotes_a_confident_singleton(band):
    result = advice(band=band)
    assert result["prediction_set"] == ["retry_notes"]
    assert result["route"] == "review"
    assert result["route_reason"] == "precision target not established"


def test_uncalibrated_menu_and_ambiguous_or_empty_sets_defer():
    assert advice(menus=[["retry_notes", "retry_figures", "stop"]])["route"] == "review"
    assert advice(qhat=1)["route"] == "review"
    assert advice(qhat=0)["route"] == "review"
    assert advice(band={"reachable": True, "threshold": 1})["route"] == "review"
    assert advice()["route"] == "auto"


@pytest.mark.parametrize("temperature", [0, -1, float("nan"), float("inf")])
def test_invalid_calibration_parameters_rejected(temperature):
    with pytest.raises(ValueError, match="parameters"):
        advice(temperature=temperature)


def test_temperature_preserves_choice_and_does_not_add_unavailable_actions():
    result = advice(temperature=2)
    assert result["choice"] == "retry_notes"
    assert set(result["probabilities"]) == {"retry_notes", "stop"}
    assert result["probabilities"]["retry_notes"] < 0.99
    assert sum(result["probabilities"].values()) == pytest.approx(1)
    with pytest.raises(ValueError, match="eligible"):
        advice(
            raw={"choice": "retry_figures", "probabilities": {"retry_figures": 1}, "route": "auto"}
        )
