"""One-shot held-out comparison; never changes adapters or selects checkpoints."""

import argparse
import asyncio
import hashlib
import json
import time
from pathlib import Path

from .decision_evaluation import SmallDecisionModel, evaluate, production_gemma, rules
from .decision_training import load_records


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("test", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--arm", choices=["rules", "gemma", "untuned", "adapted"], required=True)
    p.add_argument("--base", type=Path)
    p.add_argument("--adapter", type=Path)
    args = p.parse_args()
    if args.output.exists():
        raise ValueError("Preserve existing held-out results; use a fresh path")
    records = load_records(args.test, "test")
    cases = [r.case for r in records]
    started = time.monotonic()
    with asyncio.Runner() as runner:
        if args.arm in {"untuned", "adapted"}:
            decider = SmallDecisionModel(args.base)
            if args.arm == "adapted":
                from peft import PeftModel

                decider.model = PeftModel.from_pretrained(
                    decider.model, args.adapter, local_files_only=True, is_trainable=False
                ).eval()
        elif args.arm == "gemma":
            from dotenv import load_dotenv

            load_dotenv()

            def decider(case):
                return production_gemma(case, runner=runner)
        else:
            decider = rules
        startup = time.monotonic() - started
        result = evaluate(cases, decider)
    result.update(
        arm=args.arm,
        startup_seconds=round(startup, 3),
        test_sha256=hashlib.sha256(args.test.read_bytes()).hexdigest(),
        limitation="Held out from this fine-tune; authored policy labels, not independently labelled live recovery outcomes. No research actions executed.",
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result["summary"]))


if __name__ == "__main__":
    main()
