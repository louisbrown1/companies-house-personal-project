"""Offline stability scoring; validation calibrates policy before fresh test scoring."""

import argparse
import hashlib
import json
import time
from pathlib import Path

from .decision_evaluation import SmallDecisionModel, options
from .decision_robustness import accepts, choose_policy, score_orders
from .decision_training import load_records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("base", type=Path)
    parser.add_argument("adapter", type=Path)
    parser.add_argument("--split", choices=["validation", "test"], required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise ValueError("Preserve earlier scoring outputs")
    from peft import PeftModel

    cases = [r.case for r in load_records(args.cases, args.split)]
    decider = SmallDecisionModel(args.base)
    decider.model = PeftModel.from_pretrained(
        decider.model, args.adapter, local_files_only=True, is_trainable=False
    ).eval()
    rows, validation = [], []
    for case in cases:
        if len(options(case)) == 1:
            rows.append({"case_id": case.case_id, "gated": True, "action": "stop", "seconds": 0})
            continue
        started = time.perf_counter()
        # Comparison only. Single-order inference is never used by the stable selector.
        single = decider(case)
        single_seconds = time.perf_counter() - started
        started = time.perf_counter()
        result = score_orders(decider, case)
        seconds = time.perf_counter() - started
        validation.append((result, case.expected_actions))
        rows.append(
            {
                "case_id": case.case_id,
                "gated": False,
                "single_action": max(single, key=single.get),
                "single_seconds": round(single_seconds, 4),
                "stability": result.model_dump(),
                "seconds": round(seconds, 4),
                "expected_actions": case.expected_actions,
                "correct": result.action in case.expected_actions,
            }
        )
        print(json.dumps({"case": case.case_id, "seconds": round(seconds, 3)}), flush=True)
    output = {
        "split": args.split,
        "cases_sha256": hashlib.sha256(args.cases.read_bytes()).hexdigest(),
        "adapter_sha256": hashlib.sha256(
            (args.adapter / "adapter_model.safetensors").read_bytes()
        ).hexdigest(),
        "rows": rows,
    }
    if args.split == "validation":
        policy = choose_policy(validation)
        output["policy"] = policy.model_dump()
        output["accepted_validation"] = sum(accepts(r, policy) for r, _ in validation)
        output["selection_warning"] = (
            "Zero wrong accepts on eight authored validation cases is not a calibrated guarantee. No test labels used."
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
