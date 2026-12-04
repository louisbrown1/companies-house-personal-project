"""Offline calibration of a frozen Vega head; no live promotion or action execution."""

import argparse
import hashlib
import json
import math
import time
from pathlib import Path

from .decision_calibration import audit_separation, load_calibration
from .decision_evaluation import CRITERIA, options, validate_probabilities
from .decision_training import load_records
from .decision_vega import VegaDecisionModel, summarize
from .decision_vega_training import validate_head


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def verify_frozen_head(original, saved):
    import numpy as np

    with (
        np.load(original, allow_pickle=False) as before,
        np.load(saved, allow_pickle=False) as after,
    ):
        if set(before.files) != set(after.files):
            raise ValueError("Head arrays changed during calibration")
        for key in before.files:
            if key == "meta":
                if json.loads(str(before[key]))["heads"] != json.loads(str(after[key]))["heads"]:
                    raise ValueError("Head metadata changed during calibration")
            elif not np.array_equal(before[key], after[key]):
                raise ValueError("Head weights changed during calibration")
    return {"unchanged": True, "original_sha256": sha(original), "saved_sha256": sha(saved)}


def development_records(fixtures):
    records = []
    for name, split in (
        ("decision_training/train.json", "train"),
        ("decision_training/validation.json", "validation"),
        ("decision_training/test.json", "test"),
        ("decision_robust_test.json", "test"),
        ("decision_training/expanded_train.json", "train"),
    ):
        records.extend(load_records(fixtures / name, split))
    # Expanded training retains old rows. Deduplicate only identical records.
    unique = {}
    for r in records:
        key = r.case.case_id
        if key in unique and unique[key].case != r.case:
            raise ValueError("Conflicting development case IDs")
        unique[key] = r
    return list(unique.values())


def prepare_protocol(fixtures, reviewed, evaluation):
    rows = load_calibration(reviewed)
    tests = load_records(evaluation, "test")
    prior = development_records(fixtures)
    audit_separation(rows, prior + tests)
    # Reuse the existing overlap validator to audit new tests against development.
    from .decision_training import check_separation

    check_separation([r.model_copy(update={"split": "train"}) for r in prior] + tests)
    if any(len(r.case.expected_actions) != 1 or len(options(r.case)) < 2 for r in rows):
        raise ValueError("Calibration requires one reviewed target and a genuine choice")
    if any(r.case.expected_actions[0] not in options(r.case) for r in rows):
        raise ValueError("Calibration target is unavailable")
    return rows, tests


def calibrated_advice(raw, question, band, allowed, calibrated_menus):
    """Apply temperature only to offered actions; fail closed on unsupported routing."""
    probs = validate_probabilities(raw["probabilities"], allowed)
    temperature = question["temperature"]
    qhat = question["qhat"]
    if not math.isfinite(temperature) or temperature <= 0 or not 0 <= qhat <= 1:
        raise ValueError("Invalid calibration parameters")
    if not set(allowed) <= set(question["labels"]):
        raise ValueError("Action outside calibrated label vocabulary")
    logits = {k: math.log(min(max(p, 1e-6), 1 - 1e-6)) / temperature for k, p in probs.items()}
    peak = max(logits.values())
    weights = {k: math.exp(v - peak) for k, v in logits.items()}
    total = sum(weights.values())
    scaled = {k: v / total for k, v in weights.items()}
    choice = raw["choice"]
    if choice not in allowed or probs[choice] != max(probs.values()):
        raise ValueError("Invalid raw choice")
    prediction_set = [k for k, p in scaled.items() if 1 - p <= qhat]
    threshold = band.get("threshold") if band else None
    supported_menu = sorted(allowed) in calibrated_menus
    certified = (
        bool(band)
        and band.get("reachable") is True
        and isinstance(threshold, (int, float))
        and math.isfinite(threshold)
        and 0 <= threshold <= 1
    )
    accepted = (
        supported_menu and certified and scaled[choice] >= threshold and prediction_set == [choice]
    )
    reason = (
        "menu absent from calibration"
        if not supported_menu
        else "precision target not established"
        if not certified
        else "threshold and singleton satisfied"
        if accepted
        else "below threshold or ambiguous prediction set"
    )
    return {
        "choice": choice,
        "probabilities": scaled,
        "prediction_set": prediction_set,
        "route": "auto" if accepted else "review",
        "route_reason": reason,
        "calibrated_menu": supported_menu,
        "raw_confidence": max(probs.values()),
        "raw_route": raw["route"],
    }


def evaluate(model, tests, calibration, menus, destination):
    # Raw predictions always come from the same frozen head. Do not let the
    # wrapper's unreachable-band fallback promote a conformal singleton.
    model.agent.calibration = None
    rows = []
    for record in tests:
        case = record.case
        allowed = options(case)
        row = {"case_id": case.case_id, "gated": len(allowed) == 1, "runs": {}}
        if not row["gated"]:
            for variant in ("original", "reversed", "paraphrased"):
                started = time.perf_counter()
                try:
                    order = list(reversed(allowed)) if variant == "reversed" else allowed
                    data, tokens = model.prepare(case, order, variant == "paraphrased")
                    result = model.agent.predict(
                        data["state"], data["questions"], mode="ttt", views=1
                    )
                    raw = validate_head(result, order, tokens)
                    advice = calibrated_advice(
                        raw,
                        calibration.questions["action"],
                        calibration.band.questions.get("action"),
                        order,
                        menus,
                    )
                    advice["correct"] = advice["choice"] in case.expected_actions
                except Exception as exc:
                    advice = {"error": type(exc).__name__, "detail": str(exc), "correct": False}
                advice["seconds"] = round(time.perf_counter() - started, 4)
                row["runs"][variant] = advice
        rows.append(row)
        write(destination, {"rows": rows})
        print(json.dumps({"evaluated": case.case_id}), flush=True)
    summary = summarize(rows)
    for variant in ("original", "reversed", "paraphrased"):
        stat = summary[variant]
        stat["deferral_rate"] = stat["review_or_error"] / max(1, summary["choice_cases"])
        stat["accepted_error_rate"] = stat["wrong_auto"] / stat["auto"] if stat["auto"] else None
    write(destination, {"rows": rows, "summary": summary})
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("engine", "reader", "policy", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--fixtures", type=Path, default=Path("tests/fixtures"))
    args = parser.parse_args()
    pack = args.fixtures / "decision_calibration"
    reviewed, test_path = pack / "reviewed.json", pack / "evaluation.json"
    rows, tests = prepare_protocol(args.fixtures, reviewed, test_path)
    if args.output.exists():
        raise ValueError("Use a fresh output directory")
    args.output.mkdir(parents=True)
    original_hash = sha(args.policy / "heads.npz")
    menus = sorted({tuple(sorted(options(r.case))) for r in rows})
    protocol = {
        "head_sha256": original_hash,
        "calibration_sha256": sha(reviewed),
        "test_sha256": sha(test_path),
        "drafts_sha256": sha(pack / "drafts.json"),
        "target_precision": 0.95,
        "band_confidence": 0.95,
        "alpha": 0.1,
        "readout": "ttt",
        "views": 1,
        "calibrated_menus": menus,
        "calibration_rows": len(rows),
        "test_rows": len(tests),
        "live_promotion": False,
        "limitation": "Assistant-reviewed hypothetical cases; clustered templates and balanced sampling. New tests unused for fitting, not independently authored or representative live traffic. Real audit cases excluded for prior development overlap.",
    }
    write(args.output / "protocol.json", protocol)
    model = VegaDecisionModel(args.engine, args.reader)
    loaded = model.agent.load_calibration(str(args.policy))
    if (
        loaded.get("calibrated")
        or "action" not in loaded.get("heads", [])
        or loaded.get("verified", {}).get("engine") != "matches"
    ):
        raise ValueError("An integrity-checked, uncalibrated frozen head is required")
    examples = []
    for row in rows:
        data, _ = model.prepare(row.case, options(row.case))
        examples.append(
            (data["state"], {"action": row.case.expected_actions[0]}, data["questions"])
        )
    questions = {"action": dict(examples[0][2]["action"], criteria=CRITERIA)}
    from vegaml.calibrate import calibrate

    started = time.perf_counter()
    # Explicit ttt is essential: auto can silently choose the engine on reordered
    # menus, calibrating a different predictor from the fitted head we evaluate.
    calibration = calibrate(
        model.agent.vega,
        examples,
        questions,
        readout="ttt",
        views=1,
        target_precision=0.95,
        band_confidence=0.95,
        alpha=0.1,
    )
    if "action" not in calibration.questions:
        raise ValueError("Calibration did not fit action parameters")
    model.agent.calibration = calibration
    model.agent.save_calibration(str(args.output / "policy"))
    write(
        args.output / "frozen-head.json",
        verify_frozen_head(args.policy / "heads.npz", args.output / "policy/heads.npz"),
    )
    write(
        args.output / "calibration-report.json",
        {
            "report": calibration.report,
            "seconds": time.perf_counter() - started,
        },
    )
    print(json.dumps({"calibrated": len(rows), "report": calibration.report}), flush=True)
    reload_info = model.agent.load_calibration(str(args.output / "policy"))
    write(args.output / "reload.json", reload_info)
    summary = evaluate(
        model,
        tests,
        model.agent.calibration,
        [list(m) for m in menus],
        args.output / "evaluation.json",
    )
    if original_hash != sha(args.policy / "heads.npz") or protocol["test_sha256"] != sha(test_path):
        raise ValueError("Frozen artifact changed")
    print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
