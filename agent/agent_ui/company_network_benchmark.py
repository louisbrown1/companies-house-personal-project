"""Train and benchmark an offline Companies House network decision head."""

import argparse
import hashlib
import json
import os
from pathlib import Path
from statistics import mean, median
from time import perf_counter
from urllib.parse import urlsplit

from .decision_vega import VegaDecisionModel
from .decision_vega_training import validate_head


def read_split(root, split):
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    inventory = manifest["splits"][split]["sha256"]
    files = sorted((root / split).glob("*.json"))
    if {path.name for path in files} != set(inventory):
        raise ValueError(f"{split} differs from the dataset manifest")
    records = []
    for path in files:
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != inventory[path.name]:
            raise ValueError(f"Dataset content changed: {path.name}")
        record = json.loads(raw)
        if record["split"] != split or record["case_id"] != path.stem:
            raise ValueError(f"Unexpected split or case ID: {path.name}")
        records.append(record)
    return records


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def fit_head(model, training, output):
    prompts = [r["input"] for r in training]
    criteria = {}
    for data in prompts:
        for action, description in data["questions"]["action"]["criteria"].items():
            if criteria.setdefault(action, description) != description:
                raise ValueError(f"Inconsistent criteria for {action}")
    question = {"action": dict(prompts[0]["questions"]["action"], criteria=criteria)}
    examples = [
        (r["input"]["state"], {"action": r["target"]["action"]}, r["input"]["questions"])
        for r in training
    ]
    started = perf_counter()
    heads = model.agent.vega.fit(
        examples,
        question,
        folds=3,
        progress=lambda stage, _, done, total: print(stage, done, total, flush=True),
    )
    summary = {"heads": heads, "training_cases": len(training), "seconds": perf_counter() - started}
    write_json(output / "fit.json", summary)
    if not heads["action"]["fitted"]:
        raise RuntimeError("Training-only cross-validation did not retain the head")
    saved = model.agent.save_calibration(str(output / "head"))
    if saved["heads"] != ["action"] or saved["calibrated"]:
        raise RuntimeError("Expected a separate, uncalibrated network action head")


def vega_predict(model, data):
    from vegaml._common import TEMPLATES, build_prompt, option_texts, serialize_state

    engine = model.agent.vega.engine
    tokenizer, cfg = engine.perc.tok, engine.cfg
    question = engine._internal(data["questions"]["action"])
    state = serialize_state(data["state"])
    ids, spans = build_prompt(
        tokenizer,
        state,
        question,
        cfg["max_len"],
        opt_max_tokens=cfg["opt_max_tokens"],
        query_first_max_state=cfg.get("query_first_max_state", 0),
    )
    if spans["state"][1] - spans["state"][0] != len(
        tokenizer(state, add_special_tokens=False)["input_ids"]
    ):
        raise ValueError("Vega truncated the evidence state")
    if any(
        len(tokenizer(TEMPLATES[0]["opt"].format(o=option), add_special_tokens=False)["input_ids"])
        > cfg["opt_max_tokens"]
        for option in option_texts(question)
    ):
        raise ValueError("Vega truncated an action")
    raw = model.agent.predict(data["state"], data["questions"], mode="ttt", views=1)
    return validate_head(raw, list(data["questions"]["action"]["criteria"]), len(ids))["choice"]


def gemma_predict(client, model, data):
    allowed = list(data["questions"]["action"]["criteria"])
    schema = {
        "type": "object",
        "properties": {"action": {"type": "string", "enum": allowed}},
        "required": ["action"],
        "additionalProperties": False,
    }
    response = client.post(
        "/v1/chat/completions",
        json={
            "model": model,
            "messages": [
                {
                    "role": "user",
                    "content": json.dumps(data, ensure_ascii=False)
                    + '\nReturn only a JSON object with the single selected action in "action".',
                }
            ],
            "temperature": 0,
            "max_tokens": 96,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "NetworkAction", "schema": schema},
            },
        },
    )
    response.raise_for_status()
    choice = json.loads(response.json()["choices"][0]["message"]["content"])
    if set(choice) != {"action"} or choice["action"] not in allowed:
        raise ValueError("Gemma returned an invalid action")
    return choice["action"]


def evaluate(model_name, predict, dataset, training, output):
    warmup_started = perf_counter()
    predict(training[0]["input"])
    result = {"model": model_name, "warmup_seconds": perf_counter() - warmup_started, "rows": []}
    # Read the test split only after the head is frozen and warm-up is complete.
    for case in read_split(dataset, "test"):
        started = perf_counter()
        row = {"case_id": case["case_id"], "expected": case["target"]["action"]}
        try:
            row["action"] = predict(case["input"])
        except Exception as exc:
            row["action"] = None
            row["error"] = f"{type(exc).__name__}: {exc}"
        row["seconds"] = perf_counter() - started
        row["correct"] = row["action"] == row["expected"]
        result["rows"].append(row)
        print(json.dumps(row), flush=True)
        write_json(output, result)
    times = [r["seconds"] for r in result["rows"]]
    result["summary"] = {
        "cases": len(times),
        "correct": sum(r["correct"] for r in result["rows"]),
        "errors": sum(r["action"] is None for r in result["rows"]),
        "median_seconds": median(times),
        "mean_seconds": mean(times),
        "total_seconds": sum(times),
    }
    write_json(output, result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("vega", "gemma"))
    parser.add_argument("dataset", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--engine", type=Path, default=Path("tmp/vega-engine"))
    parser.add_argument("--reader", type=Path, default=Path("tmp/Qwen3.5-0.8B"))
    args = parser.parse_args()
    training = read_split(args.dataset, "train")
    if len(training) != 50:
        raise ValueError("Expected the 50-case network training split")
    if args.mode == "vega":
        args.output.mkdir(parents=True, exist_ok=False)
        model = VegaDecisionModel(args.engine, args.reader)
        fit_head(model, training, args.output)
        loaded = model.agent.load_calibration(str(args.output / "head"))
        if loaded["calibrated"] or loaded["verified"].get("engine") != "matches":
            raise RuntimeError("Saved head did not reload against the expected engine")
        evaluate(
            "Vega network head",
            lambda data: vega_predict(model, data),
            args.dataset,
            training,
            args.output / "vega.json",
        )
        return

    import httpx
    from dotenv import load_dotenv

    load_dotenv()
    base = urlsplit(os.getenv("GEMMA_API_BASE", "http://127.0.0.1:9379/v1"))
    if (
        base.scheme != "http"
        or base.hostname not in {"localhost", "127.0.0.1", "::1"}
        or base.username
        or base.password
        or base.path.rstrip("/") != "/v1"
        or base.query
        or base.fragment
    ):
        raise ValueError("Network benchmark requires a local Gemma endpoint")
    model_name = os.getenv("GEMMA_MODEL", "gemma4-e2b,gpu,8192")
    with httpx.Client(base_url=f"http://{base.netloc}", timeout=180, trust_env=False) as client:
        evaluate(
            model_name,
            lambda data: gemma_predict(client, model_name, data),
            args.dataset,
            training,
            args.output / "gemma.json",
        )


if __name__ == "__main__":
    main()
