"""Offline control-record versus company-profile retrieval benchmark."""

import argparse
import hashlib
import json
import os
from pathlib import Path
from statistics import mean, median
from time import perf_counter
from urllib.parse import urlsplit

from .company_network_benchmark import fit_head, gemma_predict, read_split, vega_predict, write_json
from .decision_vega import VegaDecisionModel


def resolve(case, action, source):
    """Project requested facts only from the selected registry resource."""
    target = case["target"]
    projection = target["projection"]
    if action == "verify_entity":
        profile = source["profile"]
        if profile["company_number"] != case["company_number"]:
            raise ValueError("Profile returned a different legal entity")
        if projection == "former_name":
            expected = target["former_name"]
            former = next(
                (name for name in profile["previous_company_names"] if name["name"] == expected),
                None,
            )
            return (
                {
                    "company_number": profile["company_number"],
                    "current": profile["company_name"],
                    "former": former,
                }
                if former
                else None
            )
        fields = {
            "name_type": ("company_name", "type"),
            "created": ("date_of_creation",),
            "status_name": ("company_name", "company_status"),
        }.get(projection)
        return {key: profile[key] for key in fields} if fields else None

    if action == "control_record":
        control = source["control"]
        if control["total_results"] != len(control["items"]):
            raise ValueError("Incomplete control collection")
        controllers = sorted(
            (r for r in control["items"] if not r.get("ceased_on") and r.get("name")),
            key=lambda r: r["name"],
        )
        if projection == "controllers":
            return [r["name"] for r in controllers]
        if projection == "notification":
            return {r["name"]: r["notified_on"] for r in controllers}
        if projection == "board_rights":
            return {
                r["name"]: "right-to-appoint-and-remove-directors" in r["natures_of_control"]
                for r in controllers
            }
        prefix = {"voting": "voting-rights-", "shares": "ownership-of-shares-"}.get(projection)
        if prefix:
            return {
                r["name"]: sorted(v for v in r["natures_of_control"] if v.startswith(prefix))
                for r in controllers
            }
    return None


def evaluate(predict, cases, sources, warmup, output):
    predict(warmup)
    rows = []
    for case in cases:
        target = case["target"]
        source = sources[case["company_number"]]
        expected = resolve(case, target["action"], source)
        if not expected:
            raise ValueError(f"Reference action cannot resolve {case['case_id']}")
        started = perf_counter()
        error = None
        try:
            choice = predict(case["input"])
        except Exception as exc:
            choice = None
            error = f"{type(exc).__name__}: {exc}"
        seconds = perf_counter() - started
        answer = resolve(case, choice, source)
        row = {
            "case_id": case["case_id"],
            "company_number": case["company_number"],
            "expected_action": target["action"],
            "choice": choice,
            "correct": choice == target["action"],
            "expected_answer": expected,
            "resolved": answer == expected,
            "answer": answer,
            "source": source.get(
                {"control_record": "control_url", "verify_entity": "profile_url"}.get(choice)
            ),
            "seconds": seconds,
            "error": error,
        }
        rows.append(row)
        print(json.dumps(row), flush=True)
        write_json(output, {"rows": rows})
    times = [r["seconds"] for r in rows]
    write_json(
        output,
        {
            "rows": rows,
            "summary": {
                "cases": len(rows),
                "correct": sum(r["correct"] for r in rows),
                "resolved": sum(r["resolved"] for r in rows),
                "median_seconds": median(times),
                "mean_seconds": mean(times),
                "errors": sum(r["error"] is not None for r in rows),
            },
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("vega", "gemma"))
    parser.add_argument("output", type=Path)
    parser.add_argument("--original-head", type=Path, required=True)
    args = parser.parse_args()
    root = Path("tests/fixtures/company_network_control_decisions")
    original = Path("tests/fixtures/company_network_decisions")
    synthetic = read_split(original, "train")
    training = read_split(root, "train")
    warmup = synthetic[0]["input"]
    source_bytes = (root / "sources.json").read_bytes()
    manifest = json.loads((root / "manifest.json").read_bytes())
    if hashlib.sha256(source_bytes).hexdigest() != manifest["sources_sha256"]:
        raise ValueError("Source snapshot failed its integrity check")
    sources = json.loads(source_bytes)
    if len(synthetic) != 50 or len(training) != 16:
        raise ValueError("Expected the frozen synthetic and real training splits")
    if args.mode == "vega":
        args.output.mkdir(parents=True, exist_ok=False)
        model = VegaDecisionModel("tmp/vega-engine", "tmp/Qwen3.5-0.8B")
        fit_head(model, synthetic + training, args.output)
        # Score only after freezing the expanded head. Neither arm fits on these cases.
        test = read_split(root, "test")
        for label, head in (
            ("expanded_vega", args.output / "head"),
            ("original_vega", args.original_head),
        ):
            loaded = model.agent.load_calibration(str(head))
            if loaded["calibrated"] or loaded["verified"].get("engine") != "matches":
                raise ValueError("Unexpected head or engine verification result")
            evaluate(
                lambda data: vega_predict(model, data),
                test,
                sources,
                warmup,
                args.output / f"{label}.json",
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
        raise ValueError("Use a loopback Gemma endpoint")
    gemma = os.getenv("GEMMA_MODEL", "gemma4-e2b,gpu,8192")
    test = read_split(root, "test")
    with httpx.Client(base_url=f"http://{base.netloc}", timeout=180, trust_env=False) as client:
        evaluate(
            lambda data: gemma_predict(client, gemma, data),
            test,
            sources,
            warmup,
            args.output / "gemma.json",
        )


if __name__ == "__main__":
    main()
