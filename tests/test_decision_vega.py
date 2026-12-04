import copy

import pytest

from agent_ui.decision_vega import summarize, validate_answer


def response():
    return {
        "usage": {"input_tokens": 120},
        "answers": {
            "action": {
                "probabilities": {"stop": 0.8, "retry_notes": 0.2},
                "choice": "stop",
                "route": "auto",
                "prediction_set": ["stop"],
                "abstain": False,
            }
        },
    }


def test_vega_requires_complete_input_and_consistent_uncertainty_before_auto():
    valid = response()
    assert validate_answer(valid, ["stop", "retry_notes"], 120)["route"] == "auto"
    for change in ("tokens", "set", "abstain", "route", "choice", "labels"):
        bad = copy.deepcopy(valid)
        a = bad["answers"]["action"]
        if change == "tokens":
            bad["usage"]["input_tokens"] -= 1
        elif change == "set":
            a["prediction_set"] = ["stop", "retry_notes"]
        elif change == "abstain":
            a["abstain"] = True
        elif change == "route":
            del a["route"]
        elif change == "choice":
            a["choice"] = "retry_notes"
        else:
            a["probabilities"] = {"stop": 1}
        with pytest.raises(ValueError):
            validate_answer(bad, ["stop", "retry_notes"], 120)
    valid["answers"]["action"].update(route="review", abstain=True)
    assert validate_answer(valid, ["stop", "retry_notes"], 120)["route"] == "review"


def test_summary_separates_wrong_auto_from_deferrals_errors_and_gates():
    variants = ("original", "reversed", "paraphrased")
    rows = [{"gated": True, "runs": {}}]
    for run in (
        {"route": "auto", "choice": "stop", "correct": False, "seconds": 1},
        {"route": "review", "choice": "stop", "correct": True, "seconds": 1},
        {"error": "ValueError", "correct": False, "seconds": 1},
    ):
        rows.append({"gated": False, "runs": {v: run.copy() for v in variants}})
    rows[1]["runs"]["reversed"]["choice"] = "retry_notes"
    summary = summarize(rows)
    assert summary["choice_cases"] == 3 and summary["gated_cases"] == 1
    assert summary["original"]["auto"] == summary["original"]["wrong_auto"] == 1
    assert summary["original"]["review_or_error"] == 2
    assert summary["reversed"]["valid_pairs"] == 2
    assert summary["reversed"]["changed_choices"] == 1
