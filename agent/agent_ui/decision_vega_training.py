"""Fit an experimental Vega head without calibration or live promotion."""

import argparse
import hashlib
import json
import time
from collections import Counter
from pathlib import Path

from .decision_calibration import audit_separation, load_calibration
from .decision_evaluation import CRITERIA, options, validate_probabilities
from .decision_training import check_separation, load_records
from .decision_vega import VegaDecisionModel, summarize


def prepare_records(train_path, validation_path, folds=3):
    training = load_records(train_path, "train")
    validation = load_records(validation_path, "validation")
    check_separation(training + validation)
    training = [r for r in training if len(options(r.case)) > 1]
    family_counts = Counter(r.source_family for r in training)
    entity_counts = Counter(e.casefold() for r in training for e in set(r.entities))
    training = [
        r
        for r in training
        if family_counts[r.source_family] == 1
        and all(entity_counts[e.casefold()] == 1 for e in r.entities)
    ]
    if any(len(r.case.expected_actions) != 1 for r in training):
        raise ValueError("Head fitting needs one reviewed target per case")
    counts = Counter(r.case.expected_actions[0] for r in training)
    if set(counts) != set(CRITERIA) or min(counts.values()) < folds:
        raise ValueError("Too few independent examples per action for the requested folds")
    # The library stratifies rows, not entities: reject correlated training rows here.
    families, entities, states = set(), set(), set()
    for r in training:
        names = {e.casefold() for e in r.entities}
        state = " ".join(r.case.state.casefold().split())
        if r.source_family in families or names & entities or state in states:
            raise ValueError("Correlated training rows require grouped cross-validation")
        families.add(r.source_family)
        entities.update(names)
        states.add(state)
    return training, validation, dict(counts)


def validate_head(result, allowed, tokens):
    if result["usage"]["input_tokens"] != tokens:
        raise ValueError("Incomplete head input")
    answer = result["answers"]["action"]
    probs = validate_probabilities(answer["probabilities"], allowed)
    if answer["choice"] not in allowed or probs[answer["choice"]] != max(probs.values()):
        raise ValueError("Invalid fitted-head choice")
    if answer.get("route") != "review":
        raise ValueError("Uncalibrated head must remain review-only")
    return {
        "choice": answer["choice"],
        "probabilities": probs,
        "route": "review",
        "route_reason": answer.get("route_reason"),
        "calibrated": False,
    }


def fit_rows(vega, rows):
    questions = {"action": dict(rows[0]["questions"]["action"], criteria=CRITERIA)}
    examples = [(r["state"], r["expected"], r["questions"]) for r in rows]
    # Wrapper fit collapses the global sheet to the last per-row menu. The public
    # lower-level API accepts the union sheet separately from per-example menus.
    heads = vega.fit(
        examples,
        questions,
        folds=3,
        progress=lambda stage, qid, done, total: print(
            json.dumps({"stage": stage, "completed": done, "total": total}), flush=True
        ),
    )
    return {
        "heads": heads,
        "n_rows": len(rows),
        "n_fit": len(rows),
        "n_calibrate": 0,
        "kept": sorted(k for k, v in heads.items() if v.get("fitted")),
        "serving": sorted(k for k, v in heads.items() if v.get("used_by_auto")),
    }


def evaluate(model, records, output):
    rows = []
    for record in records:
        case = record.case
        allowed = options(case)
        row = {
            "case_id": case.case_id,
            "expected_actions": case.expected_actions,
            "gated": len(allowed) == 1,
            "runs": {},
        }
        if not row["gated"]:
            for variant in ("original", "reversed", "paraphrased"):
                start = time.perf_counter()
                try:
                    order = list(reversed(allowed)) if variant == "reversed" else allowed
                    data, tokens = model.prepare(case, order, variant == "paraphrased")
                    raw = model.agent.predict(data["state"], data["questions"], mode="ttt", views=1)
                    result = validate_head(raw, order, tokens)
                    result["correct"] = result["choice"] in case.expected_actions
                except Exception as exc:
                    result = {"error": type(exc).__name__, "detail": str(exc), "correct": False}
                result["seconds"] = round(time.perf_counter() - start, 4)
                row["runs"][variant] = result
        rows.append(row)
        output.write_text(json.dumps({"rows": rows}, indent=2), encoding="utf-8")
        print(json.dumps({"evaluated": case.case_id}), flush=True)
    result = {"rows": rows, "summary": summarize(rows)}
    output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("train", "validation", "engine", "reader", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--reserved-calibration", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        raise ValueError("Use a new output directory")
    training, validation, counts = prepare_records(args.train, args.validation)
    if args.reserved_calibration:
        audit_separation(
            load_calibration(args.reserved_calibration, require_reviewed=False),
            training + validation,
        )
    args.output.mkdir(parents=True)
    protocol = {
        "folds": 3,
        "training_case_ids": [r.case.case_id for r in training],
        "excluded_shared_groups": "All training rows sharing a source family or entity were excluded before fitting.",
        "counts": counts,
        "calibration": False,
        "reserved_calibration_sha256": (
            hashlib.sha256(args.reserved_calibration.read_bytes()).hexdigest()
            if args.reserved_calibration
            else None
        ),
        "reason": "Only eight separate validation cases; below ten-case calibration floor.",
        "train_sha256": hashlib.sha256(args.train.read_bytes()).hexdigest(),
        "validation_sha256": hashlib.sha256(args.validation.read_bytes()).hexdigest(),
        "limitation": "Mostly authored cases; no rotations counted as independent examples; no deployment.",
    }
    (args.output / "protocol.json").write_text(json.dumps(protocol, indent=2), encoding="utf-8")
    model = VegaDecisionModel(args.engine, args.reader)
    rows = []
    for record in training:
        case = record.case
        data, _ = model.prepare(case, options(case))
        rows.append(data | {"expected": {"action": case.expected_actions[0]}})
    started = time.perf_counter()
    report = fit_rows(model.agent.vega, rows)
    report["seconds"] = time.perf_counter() - started
    (args.output / "fit.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report), flush=True)
    model.agent.save_calibration(str(args.output / "policy"))
    if "action" in report["kept"]:
        evaluate(model, validation, args.output / "validation.json")
    else:
        print("Head rejected by cross-validation; no head predictions scored", flush=True)


if __name__ == "__main__":
    main()
