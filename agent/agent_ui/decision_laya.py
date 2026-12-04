"""Pinned, local-only Laya diagnostic. No live planner or online learning integration."""

import argparse
import hashlib
import importlib.metadata
import json
import os
import statistics
import time
from pathlib import Path

from .decision_evaluation import options, request, validate_probabilities
from .decision_robustness import aggregate, balanced_orders
from .decision_training import load_records

SOURCE_REVISION = "5b32bd39bd775d28dfb0138c62687f5084e91824"
MODEL_REVISION = "57d0994ab292b9dc1737f64ce31addae25a3c127"
MODEL_ID = "convaiinnovations/laya-typed-decisions"


def payload(case, order):
    if len(order) != len(set(order)) or set(order) != set(options(case)):
        raise ValueError("Order must contain exactly the eligible actions")
    result = request(case)
    criteria = result["questions"]["action"]["criteria"]
    result["questions"]["action"]["criteria"] = {a: criteria[a] for a in order}
    return result


def check_fit(tok, data, max_len, head_max_len):
    """Reject loss of instructions, criteria or state before invoking the model."""
    q = data["questions"]["action"]

    def count(text):
        return len(tok(text, add_special_tokens=False)["input_ids"])

    texts = [q["instructions"], json.dumps(data["state"], ensure_ascii=False)]
    texts += [f" {a}: {description}" for a, description in q["criteria"].items()]
    if any(tok.mask_token in text for text in texts):
        raise ValueError("Reserved mask token would alter model input")
    instruction_tokens = count("choice question: " + texts[0])
    option_lengths = [count(text) for text in texts[2:]]
    option_tokens = sum(n + 1 for n in option_lengths)
    if max(option_lengths) > 48 or option_tokens > head_max_len - 16:
        raise ValueError("Option descriptions would be truncated")
    if instruction_tokens + option_tokens > head_max_len:
        raise ValueError("Instructions would be truncated")
    total = instruction_tokens + option_tokens + count(texts[1]) + 4
    if total > max_len:
        raise ValueError("Evidence state exceeds checkpoint context")
    return total


def decode(result, allowed):
    usage = result["usage"]
    if usage["truncated"] or usage["state_tokens_dropped"] or usage.get("options"):
        raise ValueError("Incomplete model input")
    answer = result["answers"]["action"]
    probabilities = validate_probabilities(answer["probabilities"], allowed)
    if answer["choice"] not in allowed or probabilities[answer["choice"]] != max(
        probabilities.values()
    ):
        raise ValueError("Inconsistent model choice")
    return probabilities


class LayaDecisionModel:
    def __init__(self, path):
        if not Path(path).is_dir():
            raise ValueError("A downloaded local checkpoint directory is required")
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        import torch
        from laya import Agent

        torch.set_num_threads(4)
        self.agent = Agent(str(Path(path).resolve()), device="cpu", vegaml=False, backend="eager")

    def score(self, case, order):
        data = payload(case, order)
        if len(order) == 1:
            return {order[0]: 1.0}, {"gated": True}
        cfg = self.agent.cfg
        check_fit(self.agent.tok, data, cfg["max_len"], cfg["head_max_len"])
        result = self.agent.predict(data["state"], data["questions"])
        return decode(result, order), result["usage"]


def benchmark(cases, decider):
    rows = []
    for case in cases:
        started = time.perf_counter()
        row = {"case_id": case.case_id, "expected_actions": case.expected_actions}
        allowed = options(case)
        row["gated"] = len(allowed) == 1
        if row["gated"]:
            row.update(action="stop", correct="stop" in case.expected_actions, seconds=0)
            rows.append(row)
            continue
        try:
            scored = []
            # All stop positions included. Canonical rotations are diagnostic, not confidence.
            orders = [allowed, list(reversed(allowed)), *balanced_orders(allowed)]
            for order in orders:
                tick = time.perf_counter()
                probs, usage = decider.score(case, order)
                scored.append(
                    {
                        "order": order,
                        "probabilities": probs,
                        "action": max(probs, key=probs.get),
                        "usage": usage,
                        "seconds": round(time.perf_counter() - tick, 4),
                    }
                )
            stable = aggregate(allowed, [r["probabilities"] for r in scored[2:]])
            row.update(
                runs=scored,
                stability=stable.model_dump(),
                correct=stable.action in case.expected_actions,
                order_changed=scored[0]["action"] != scored[1]["action"],
            )
        except Exception as exc:
            row.update(error=type(exc).__name__, detail=str(exc), correct=False)
        row["seconds"] = round(time.perf_counter() - started, 4)
        rows.append(row)
        print(
            json.dumps(
                {"case": case.case_id, "seconds": row["seconds"], "error": row.get("error")}
            ),
            flush=True,
        )
    choices = [r for r in rows if not r["gated"]]
    successful = [r for r in choices if "runs" in r]
    return {
        "rows": rows,
        "summary": {
            "choice_cases": len(choices),
            "gated_cases": len(rows) - len(choices),
            "errors": len(choices) - len(successful),
            "original_correct": sum(
                r["runs"][0]["action"] in r["expected_actions"] for r in successful
            ),
            "reversed_correct": sum(
                r["runs"][1]["action"] in r["expected_actions"] for r in successful
            ),
            "balanced_correct": sum(r["correct"] for r in choices),
            "order_changed": sum(r["order_changed"] for r in successful),
            "median_single_seconds": statistics.median(r["runs"][0]["seconds"] for r in successful)
            if successful
            else None,
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("model", type=Path)
    parser.add_argument("--split", choices=["validation", "test"], default="test")
    args = parser.parse_args()
    if args.output.exists():
        raise ValueError("Use a fresh output path")
    cases = [r.case for r in load_records(args.cases, args.split)]
    if len({c.case_id for c in cases}) != len(cases):
        raise ValueError("Duplicate case IDs")
    started = time.perf_counter()
    decider = LayaDecisionModel(args.model)
    startup = time.perf_counter() - started
    result = benchmark(cases, decider)
    with (args.model / "model.safetensors").open("rb") as weights:
        model_hash = hashlib.file_digest(weights, "sha256").hexdigest()
    result.update(
        model_id=MODEL_ID,
        intended_model_revision=MODEL_REVISION,
        intended_source_revision=SOURCE_REVISION,
        model_sha256=model_hash,
        packages={
            name: importlib.metadata.version(name) for name in ("laya", "torch", "transformers")
        },
        checkpoint_config=decider.agent.cfg,
        cases_sha256=hashlib.sha256(args.cases.read_bytes()).hexdigest(),
        startup_seconds=round(startup, 3),
        split=args.split,
        limitation="Diagnostic authored cases; no independently reviewed holdout or evidence recovery. No deployment or calibration.",
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result["summary"]))


if __name__ == "__main__":
    main()
