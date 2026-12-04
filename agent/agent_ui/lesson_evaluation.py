"""Offline source-fixture replay of note selection, with isolated model caches.

Run from the repository: uv run python -m agent.agent_ui.lesson_evaluation
--cases tests/fixtures/lesson_cases.json.gz --lessons docs/lesson-proposals.json
--output output/lesson-evaluation --repeats 1
Only the configured local Gemma endpoint is called; filings are not downloaded.
"""

import argparse
import asyncio
import gzip
import hashlib
import json
import os
from pathlib import Path
from time import monotonic
from typing import Literal
from urllib.parse import urlsplit

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import page_selection as ps
from .account_fields import fields_for
from .accounts_notes import extract_notes
from .banking_notes import extract_banking_notes
from .business_profiles import Sector
from .lessons import LessonRecord, candidate_context


class ExpectedDisclosure(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_id: str
    field_id: str
    page: int = Field(ge=1)
    quotation: str = Field(min_length=10)
    scope: Literal["company", "group"] | None = None
    metric: str | None = None
    value: str | None = None


class EvaluationCase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_id: str = Field(pattern=r"^[a-z0-9_-]+$")
    sector: Sector
    period: str
    prior_period: str
    source_reference: str
    document: dict
    index: dict
    expected: list[ExpectedDisclosure] = Field(min_length=1)

    @model_validator(mode="after")
    def check_source(self):
        identity = self.document.get("identity", {})
        if not identity.get("verified") or not identity.get("company_name"):
            raise ValueError("Case requires verified filing identity")
        if identity.get("period") != self.period:
            raise ValueError("Case period differs from verified filing")
        if self.document.get("sha256") != self.index.get("pdf_sha256"):
            raise ValueError("Document and index identities differ")
        pages = {p["page"]: p for p in self.document["pages"]}
        if len(pages) != len(self.document["pages"]):
            raise ValueError("Duplicate source pages")
        locations = {}
        for section in self.index["sections"]:
            location = (section["start_page"], section["end_page"], section.get("scope_hint"))
            previous = locations.setdefault(section["section_id"], location)
            if previous != location:
                raise ValueError("Conflicting locations for a section ID")
            if not 1 <= section["start_page"] <= section["end_page"] <= self.index["page_count"]:
                raise ValueError("Invalid section range")
        allowed = {f.field_id for f in fields_for(self.sector)}
        if len({e.target_id for e in self.expected}) != len(self.expected):
            raise ValueError("Duplicate target IDs")
        for expected in self.expected:
            if expected.field_id not in allowed or expected.page not in pages:
                raise ValueError("Unknown field or missing source page")
            # Quotes are matched against extracted prose below, not supplied to Gemma.
            if (expected.metric is None) != (expected.value is None):
                raise ValueError("Metric targets require a value")
        return self


def records(case, selected_pages):
    doc = {
        **case.document,
        "pages": [p for p in case.document["pages"] if p["page"] in selected_pages],
    }
    name = doc["identity"]["company_name"]
    if case.sector == "bank":
        result = extract_banking_notes(doc, case.period, name)
        return result["metrics"] + result["disclosures"]
    return extract_notes(doc, case.period, case.prior_period, name)["excerpts"]


def score(case, selected_pages):
    extracted = records(case, selected_pages)
    checks = []
    for target in case.expected:
        matching = [
            r
            for r in extracted
            if r["page"] == target.page
            and " ".join(target.quotation.split()) in " ".join(r["excerpt"].split())
            and (target.metric is None or r.get("metric") == target.metric)
        ]
        correct = [
            r
            for r in matching
            if (target.scope is None or r.get("scope") == target.scope)
            and (target.value is None or str(r.get("value")) == target.value)
            and (target.metric is None or r.get("period") == case.period)
        ]
        checks.append(
            {
                "target_id": target.target_id,
                "page_selected": target.page in selected_pages,
                "result": "incorrect"
                if len(correct) < len(matching)
                else "correct"
                if correct
                else "missing",
            }
        )
    return {
        "checks": checks,
        **{
            key: sum(c["result"] == key for c in checks)
            for key in ("correct", "incorrect", "missing")
        },
    }


def load_json(path):
    path = Path(path)
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as stream:
        return json.load(stream)


async def evaluate(cases, lessons, output, *, repeats=1):
    """Compare frozen source inputs. Results cannot promote lessons or mutate live context."""
    output = Path(output).resolve()
    protected = Path(__file__).parent / "knowledge"
    if output.is_relative_to(protected.resolve()):
        raise ValueError("Evaluation output cannot be inside live knowledge")
    if not 1 <= repeats <= 5:
        raise ValueError("Repeats must be between 1 and 5")
    if len({c.case_id for c in cases}) != len(cases) or not cases:
        raise ValueError("Cases require unique IDs")
    prepared = []
    for case in cases:
        if score(case, {p["page"] for p in case.document["pages"]})["correct"] != len(
            case.expected
        ):
            raise ValueError(f"{case.case_id}: source expectations fail existing validators")
        baseline = ps.load_context(case.sector, root=ps.RUNBOOKS)
        if not baseline["text"] or baseline["manifest"]["excluded"]:
            raise ValueError("Baseline runbook missing, stale or invalid")
        wanted = {e.field_id for e in case.expected}
        prepared.append(
            (
                case,
                [f for f in fields_for(case.sector) if f.field_id in wanted],
                baseline,
                candidate_context(baseline, lessons, case.sector, wanted),
            )
        )
    output.mkdir(parents=True, exist_ok=False)
    result = {
        "status": "running",
        "evaluation": "single_round_note_selection",
        "limitations": "Frozen source excerpts; not full-report precision, cold discovery or unseen-company generalisation.",
        "model": os.getenv("GEMMA_MODEL", "gemma4-12b"),
        "selector_version": ps.VERSION,
        "limits": {
            "page_budget": ps.MAX_RETRIEVAL_PAGES,
            "section_pages": ps.MAX_SECTION_PAGES,
            "attempts_per_batch": ps.MAX_BATCH_ATTEMPTS,
            "batch_seconds": ps.BATCH_TOTAL_SECONDS,
        },
        "lessons": [lesson.model_dump() for lesson in lessons],
        "runs": [],
    }

    def save():
        (output / "results.json").write_text(json.dumps(result, indent=2), encoding="utf-8")

    save()
    try:
        for case, fields, baseline, candidate in prepared:
            for repeat in range(repeats):
                # Alternate order to reduce systematic warmup bias across repeats.
                arms = [("baseline", baseline), ("candidate", candidate)]
                for arm, context in arms if repeat % 2 == 0 else reversed(arms):
                    cache = output / case.case_id / str(repeat + 1) / arm
                    cache.mkdir(parents=True)
                    started = monotonic()
                    plan, audit = await ps.propose_plan(
                        case.index, fields, context, cache_dir=cache
                    )
                    pages, decisions = ps.allocate_pages(plan, case.index)
                    pages, companions = ps.companion_pages(case.index, fields, pages)
                    # Production keeps opening pages and statements before note selection.
                    retained = {
                        p["page"]
                        for p in case.document["pages"]
                        if p["page"] <= 6 or p["page"] in case.index.get("statement_pages", [])
                    }
                    attempts = [a for b in audit["batches"] for a in b["attempts"]]
                    run = {
                        "case": case.case_id,
                        "repeat": repeat + 1,
                        "arm": arm,
                        "case_sha256": hashlib.sha256(case.model_dump_json().encode()).hexdigest(),
                        "runbook": context["manifest"],
                        "seconds": round(monotonic() - started, 3),
                        "selected_pages": pages,
                        "retained_pages": sorted(retained),
                        "plan": plan.model_dump(),
                        "audit": audit,
                        "retrieval": decisions + companions,
                        **score(case, set(pages) | retained),
                        "model_calls": len(attempts),
                        "tokens": {
                            key: sum(a.get("usage", {}).get(key) or 0 for a in attempts)
                            for key in ("prompt_token_count", "candidates_token_count")
                        },
                        "token_usage_complete": bool(attempts)
                        and all(
                            all(
                                a.get("usage", {}).get(k) is not None
                                for k in ("prompt_token_count", "candidates_token_count")
                            )
                            for a in attempts
                        ),
                        "unprovided_selected_pages": sorted(
                            set(pages) - {p["page"] for p in case.document["pages"]}
                        ),
                    }
                    result["runs"].append(run)
                    save()
                    print(
                        f"{case.case_id} {arm}: {run['correct']}/{len(case.expected)} targets; "
                        f"{run['incorrect']} incorrect; {run['seconds']}s",
                        flush=True,
                    )
        result["status"] = "completed"
        result["comparison"] = []
        for case in cases:
            totals = {
                arm: {
                    key: sum(
                        run[key]
                        for run in result["runs"]
                        if run["case"] == case.case_id and run["arm"] == arm
                    )
                    for key in ("correct", "incorrect", "missing", "seconds", "model_calls")
                }
                for arm in ("baseline", "candidate")
            }
            result["comparison"].append(
                {
                    "case": case.case_id,
                    "targets_per_repeat": len(case.expected),
                    "repeats": repeats,
                    **totals,
                    "correct_delta": totals["candidate"]["correct"] - totals["baseline"]["correct"],
                    "incorrect_delta": totals["candidate"]["incorrect"]
                    - totals["baseline"]["incorrect"],
                }
            )
        result["promotion"] = "none; review results and regression evidence manually"
    except BaseException as exc:
        result.update(status="interrupted", error_type=type(exc).__name__)
        raise
    finally:
        save()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--lessons", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args()
    load_dotenv()
    os.environ["MODEL_PROVIDER"] = "gemma"
    base = urlsplit(os.getenv("GEMMA_API_BASE", "http://127.0.0.1:9379/v1"))
    if base.hostname not in {"localhost", "127.0.0.1", "::1"}:
        parser.error("Offline evaluation requires a loopback Gemma endpoint")
    cases = [EvaluationCase.model_validate(c) for c in load_json(args.cases)]
    lessons = [LessonRecord.model_validate(lesson) for lesson in load_json(args.lessons)]
    result = asyncio.run(evaluate(cases, lessons, args.output, repeats=args.repeats))
    if any(r["audit"]["status"] not in {"completed", "cached"} for r in result["runs"]):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
