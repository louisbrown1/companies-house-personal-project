"""Experimental guidance never becomes financial evidence or changes live runbooks."""

import asyncio
import copy
from pathlib import Path

import pytest
from pydantic import ValidationError

from agent_ui import lesson_evaluation as ev
from agent_ui import page_selection as ps
from agent_ui.lessons import LessonRecord, candidate_context

ROOT = Path(__file__).resolve().parents[1]


def cases():
    return [
        ev.EvaluationCase.model_validate(c)
        for c in ev.load_json(ROOT / "tests/fixtures/lesson_cases.json.gz")
    ]


def lessons():
    return [
        LessonRecord.model_validate(lesson)
        for lesson in ev.load_json(ROOT / "docs/lesson-proposals.json")
    ]


def test_real_source_targets_pass_existing_scope_and_value_validators():
    for case in cases():
        result = ev.score(case, [p["page"] for p in case.document["pages"]])
        assert result["correct"] == len(case.expected)
        assert result["incorrect"] == result["missing"] == 0
        assert ev.score(case, [])["missing"] == len(case.expected)


def test_proposals_are_typed_and_verified_status_requires_test_reference():
    data = lessons()[0].model_dump()
    with pytest.raises(ValidationError):
        LessonRecord.model_validate({**data, "status": "automatically_promoted"})
    with pytest.raises(ValidationError):
        LessonRecord.model_validate({**data, "status": "verified", "regression_tests": []})
    with pytest.raises(ValidationError):
        LessonRecord.model_validate({**data, "sectors": ["bank", "bank"]})
    with pytest.raises(ValidationError):
        LessonRecord.model_validate({**data, "execute": "something"})


def test_overlay_is_scoped_bounded_and_does_not_mutate_baseline():
    baseline = ps.load_context("bank", root=ps.RUNBOOKS)
    original = copy.deepcopy(baseline)
    overlay = candidate_context(baseline, lessons(), "bank", ["cet1"])
    assert baseline == original
    assert overlay["manifest"]["sha256"] != baseline["manifest"]["sha256"]
    assert len(overlay["manifest"]["experimental_lessons"]) == 1
    assert "retail-explanations" not in overlay["text"]
    with pytest.raises(ValueError, match="No applicable"):
        candidate_context(baseline, lessons(), "bank", ["leases"])
    rejected = lessons()[0].model_copy(update={"status": "rejected"})
    with pytest.raises(ValueError, match="No applicable"):
        candidate_context(baseline, [rejected], "bank", ["cet1"])
    with pytest.raises(ValueError, match="one version"):
        candidate_context(baseline, [lessons()[0]] * 2, "bank", ["cet1"])


def test_wrong_scope_is_incorrect_not_success(monkeypatch):
    case = cases()[0]
    target = case.expected[0]
    monkeypatch.setattr(
        ev,
        "records",
        lambda *args: [
            {
                "page": target.page,
                "excerpt": target.quotation,
                "metric": target.metric,
                "value": target.value,
                "scope": "company",
                "period": case.period,
            }
        ],
    )
    result = ev.score(case, [target.page])
    assert result["incorrect"] == 1 and result["correct"] == 0


def test_source_identity_and_expectations_fail_closed(tmp_path):
    data = cases()[0].model_dump()
    data["index"]["pdf_sha256"] = "different"
    with pytest.raises(ValidationError, match="identities differ"):
        ev.EvaluationCase.model_validate(data)
    case = cases()[0]
    case.expected[0].value = "99.9"
    with pytest.raises(ValueError, match="source expectations"):
        asyncio.run(ev.evaluate([case], lessons(), tmp_path / "bad"))
    assert not (tmp_path / "bad").exists()


def test_offline_replay_isolates_caches_and_keeps_runbooks_unchanged(monkeypatch, tmp_path):
    snapshots = {p: p.read_bytes() for p in ps.RUNBOOKS.glob("*.md")}
    calls = []

    async def planner(index, fields, context, *, cache_dir):
        assert not list(cache_dir.iterdir())
        assert all("quotation" not in f.model_dump() for f in fields)
        calls.append((cache_dir, context["manifest"]["sha256"]))
        return ps.SelectionPlan(selections=[], unresolved=[f.field_id for f in fields]), {
            "status": "completed",
            "batches": [{"attempts": []}],
        }

    monkeypatch.setattr(ps, "propose_plan", planner)
    result = asyncio.run(ev.evaluate(cases(), lessons(), tmp_path / "result", repeats=2))
    assert result["status"] == "completed" and len(result["runs"]) == 8
    assert len({path for path, _ in calls}) == 8
    assert [r["arm"] for r in result["runs"][:4]] == [
        "baseline",
        "candidate",
        "candidate",
        "baseline",
    ]
    assert all(not r["token_usage_complete"] for r in result["runs"])
    assert all(p.read_bytes() == data for p, data in snapshots.items())
    assert all(lesson.status == "proposed" for lesson in lessons())
    bm = [run for run in result["runs"] if run["case"] == "bm"]
    assert all(run["retained_pages"] == [6] for run in bm)
    assert all(run["checks"][0]["result"] == "correct" for run in bm)
    assert result["comparison"][1]["correct_delta"] == 0
    assert calls[0][1] != calls[1][1]
    with pytest.raises(FileExistsError):
        asyncio.run(ev.evaluate(cases(), lessons(), tmp_path / "result"))


def test_interrupted_evaluation_keeps_completed_arm(monkeypatch, tmp_path):
    calls = 0

    async def planner(index, fields, context, *, cache_dir):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise asyncio.CancelledError()
        return ps.SelectionPlan(selections=[], unresolved=[f.field_id for f in fields]), {
            "status": "completed",
            "batches": [{"attempts": []}],
        }

    monkeypatch.setattr(ps, "propose_plan", planner)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(ev.evaluate(cases()[:1], lessons(), tmp_path / "result"))
    result = ev.load_json(tmp_path / "result/results.json")
    assert result["status"] == "interrupted" and len(result["runs"]) == 1
    assert result["runs"][0]["arm"] == "baseline"


def test_cannot_write_evaluation_into_live_runbooks():
    with pytest.raises(ValueError, match="live knowledge"):
        asyncio.run(ev.evaluate(cases(), lessons(), ps.RUNBOOKS / "experiment"))


def test_explicit_selector_cache_does_not_write_live_cache(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from fixture_documents import NAVIGATION_INDEX as INDEX

    from agent_ui.account_fields import fields_for

    class Model:
        async def generate_content_async(self, request, stream=False):
            yield SimpleNamespace(
                error_code=None,
                finish_reason=None,
                content=SimpleNamespace(parts=[SimpleNamespace(text='{"cet1":["s001"]}')]),
            )

    live = tmp_path / "live"
    isolated = tmp_path / "isolated"
    live.mkdir()
    isolated.mkdir()
    monkeypatch.setattr(ps.filing_reader, "CACHE", live)
    monkeypatch.setattr(ps, "agent_model", Model)
    fields = [f for f in fields_for("bank") if f.field_id == "cet1"]
    context = ps.load_context("bank", root=ps.RUNBOOKS)
    plan, _ = asyncio.run(ps.propose_plan(INDEX, fields, context, cache_dir=isolated))
    assert plan.selections and list(isolated.glob("*selection-plan.json"))
    assert not list(live.iterdir())


def test_context_budget_and_conflicting_section_locations_are_rejected():
    baseline = ps.load_context("bank", root=ps.RUNBOOKS)
    expanded = [
        lessons()[0].model_copy(
            update={
                "lesson_id": f"example-{number}",
                "guidance": "Source guidance. " * 70,
            }
        )
        for number in range(3)
    ]
    with pytest.raises(ValueError, match="budget"):
        candidate_context(baseline, expanded, "bank", ["cet1"])
    data = cases()[0].model_dump()
    duplicate = {**data["index"]["sections"][0], "end_page": 288}
    data["index"]["sections"].append(duplicate)
    with pytest.raises(ValidationError, match="Conflicting locations"):
        ev.EvaluationCase.model_validate(data)


def test_pilot_composes_only_improved_proposals_and_replays_with_fresh_caches(
    monkeypatch, tmp_path
):
    proposals = [
        LessonRecord.model_validate(lesson)
        for lesson in ev.load_json(ROOT / "docs/lesson-pilot-proposals.json")
    ]
    caches = set()

    async def planner(index, fields, context, *, cache_dir):
        assert cache_dir not in caches
        caches.add(cache_dir)
        edits = context["manifest"].get("experimental_lessons", [])
        calls = 1 if edits and edits[0]["id"] == proposals[1].lesson_id else 2
        return ps.SelectionPlan(selections=[], unresolved=[f.field_id for f in fields]), {
            "status": "completed",
            "batches": [{"attempts": [{}] * calls}],
        }

    monkeypatch.setattr(ps, "propose_plan", planner)
    output = tmp_path / "pilot"
    probe, replay = asyncio.run(ev.run_pilot(cases(), proposals, output, repeats=2))
    summary = ev.load_json(output / "pilot.json")
    assert summary["probe_decisions"] == {"barclays": "no_gain", "bm": "improved"}
    assert [lesson["lesson_id"] for lesson in summary["composed_lessons"]] == [
        proposals[1].lesson_id
    ]
    assert summary["compose_replay"] == {"bm": "improved"}
    assert len(probe["runs"]) == 8 and len(replay["runs"]) == 4 and len(caches) == 12


def test_pilot_rejects_a_lost_target_even_when_total_coverage_and_cost_improve():
    baseline = {
        "case": "bm",
        "arm": "baseline",
        "repeat": 1,
        "audit": {"status": "completed"},
        "checks": [{"result": "correct"}, {"result": "missing"}],
        "correct": 1,
        "incorrect": 0,
        "model_calls": 2,
    }
    candidate = {
        **baseline,
        "arm": "candidate",
        "checks": [{"result": "missing"}, {"result": "correct"}],
        "model_calls": 1,
    }
    assert ev.compare_pilot_case({"runs": [baseline, candidate]}, "bm") == "evidence_regression"


def test_bank_companion_experiment_adds_bounded_ranges_after_unchanged_model_selection(
    monkeypatch, tmp_path
):
    case = cases()[0]
    # Source index shapes seen in the Allica policy note and Chetwood risk chapter.
    case.index["sections"] = [
        {
            "section_id": "policy",
            "title": "2 Material accounting policies",
            "start_page": 94,
            "end_page": 95,
            "source": "observed_pdf_heading",
        },
        {
            "section_id": "risk",
            "title": "36 Risk Management",
            "start_page": 68,
            "end_page": 77,
            "source": "observed_pdf_heading",
        },
    ]
    model_inputs = []

    async def planner(index, fields, context, *, cache_dir):
        model_inputs.append((fields, context))
        return ps.SelectionPlan(selections=[], unresolved=[f.field_id for f in fields]), {
            "status": "completed",
            "batches": [{"attempts": [{}]}],
        }

    monkeypatch.setattr(ps, "propose_plan", planner)
    result = asyncio.run(ev.evaluate([case], [], tmp_path / "bank", bank_companions=True))
    baseline, candidate = result["runs"]
    assert model_inputs[0] == model_inputs[1]
    assert baseline["model_calls"] == candidate["model_calls"] == 1
    assert baseline["selected_pages"] == []
    assert candidate["selected_pages"] == [*range(68, 76), 94, 95]
    assert {r["section_id"]: r["range_truncated"] for r in candidate["retrieval"]} == {
        "risk": True,
        "policy": False,
    }


@pytest.mark.parametrize(
    "policy_title,start,next_note,expected",
    [
        ("4. Material accounting policies", 149, (5, 159), range(149, 159)),
        ("1. Accounting policies", 127, (2, 134), range(127, 134)),
    ],
)
def test_policy_continuation_preserves_companions_and_follows_note_sequence(
    monkeypatch, tmp_path, policy_title, start, next_note, expected
):
    case = cases()[0]
    next_number, next_page = next_note
    case.index["sections"] = [
        dict(
            section_id=sid,
            title=title,
            start_page=first,
            end_page=last,
            source="observed_pdf_heading",
        )
        for sid, title, first, last in (
            ("policy", policy_title, start, start + 1),
            ("list", "39. Intervening numbered paragraph", start + 2, next_page - 1),
            ("next", f"{next_number}. Next note", next_page, next_page),
            ("assets", "16 Other assets", 178, 178),
            ("liabilities", "22 Other liabilities", 182, 182),
        )
    ]
    model_inputs = []

    async def planner(index, fields, context, *, cache_dir):
        model_inputs.append((fields, context))
        return ps.SelectionPlan(selections=[], unresolved=[f.field_id for f in fields]), {
            "status": "completed",
            "batches": [{"attempts": [{}]}],
        }

    monkeypatch.setattr(ps, "propose_plan", planner)
    result = asyncio.run(
        ev.evaluate([case], [], tmp_path / "policy", bank_policy_continuation=True)
    )
    baseline, candidate = result["runs"]
    assert model_inputs[0] == model_inputs[1]
    assert baseline["selected_pages"] == [178, 182]
    assert candidate["selected_pages"] == [*expected, 178, 182]
    assert candidate["retrieval"][:-1] == baseline["retrieval"]
    assert candidate["model_calls"] == baseline["model_calls"] == 1
    assert candidate["retrieval"][-1]["next_numbered_note_page"] == next_page


def test_policy_continuation_only_spends_remaining_page_budget():
    case = cases()[0]
    case.index["sections"] = [
        {
            "section_id": "policy",
            "title": "4. Material accounting policies",
            "start_page": 149,
            "end_page": 170,
            "source": "observed_pdf_heading",
        }
    ]
    from agent_ui.account_fields import fields_for

    page_limit = ps.MAX_RETRIEVAL_PAGES
    existing = list(range(1, page_limit))
    pages, audit = ev.append_bank_policy_pages(case.index, fields_for("bank"), existing)
    assert pages == [*existing, 149]
    assert audit[0]["range_truncated"] and audit[0]["budget_skipped"]
